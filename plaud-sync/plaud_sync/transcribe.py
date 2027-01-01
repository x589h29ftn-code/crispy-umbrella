"""Zet spraak om in tekst met Whisper, volledig op deze pc."""

from __future__ import annotations

import logging
import os
from collections.abc import Callable
from pathlib import Path

from . import speakers
from .protocol import PlaudError
from .storage import app_dir

log = logging.getLogger(__name__)

MODELS = {"best": "large-v3-turbo", "fast": "small"}
NO_SPEECH = "(geen spraak herkend)"


def timestamp(seconds: float) -> str:
    s = int(seconds)
    return f"{s // 3600:02d}:{s // 60 % 60:02d}:{s % 60:02d}"


class Transcriber:
    def __init__(self) -> None:
        self._loaded: tuple[str, object] | None = None

    def _model(self, name: str, status: Callable[[str, float | None], None]):
        if self._loaded and self._loaded[0] == name:
            return self._loaded[1]
        os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
        from faster_whisper import WhisperModel, download_model

        folder = app_dir() / "models" / name
        ready = folder / "compleet"
        if not ready.exists():
            size = "1,6 GB" if name == "large-v3-turbo" else "0,5 GB"
            status(f"Spraakmodel downloaden, eenmalig {size}…", None)
            try:
                download_model(name, output_dir=str(folder))
            except Exception as e:
                raise PlaudError(
                    "Het spraakmodel kon niet worden gedownload. Controleer je internetverbinding "
                    "(eenmalig nodig voor huggingface.co)."
                ) from e
            ready.touch()
        status("Spraakmodel laden…", None)
        self._loaded = None  # oude model eerst vrijgeven
        # De helft van de processor, zodat je tijdens het transcriberen kunt doorwerken.
        threads = max(4, (os.cpu_count() or 4) // 2)
        model = WhisperModel(str(folder), device="cpu", compute_type="int8", cpu_threads=threads)
        self._loaded = (name, model)
        return model

    def transcribe(
        self,
        audio: Path,
        language: str,
        quality: str,
        status: Callable[[str, float | None], None],
        words: list[str] = (),
        count: int | None = None,
    ) -> list[dict]:
        """Blokken tekst met tijd en spreker: [{at, speaker, text}, ...]; count is het aantal sprekers."""
        from faster_whisper.audio import decode_audio

        model = self._model(MODELS[quality], status)
        status("Transcriberen…", 0)
        samples = decode_audio(str(audio))
        found, info = model.transcribe(
            samples,
            language=None if language == "auto" else language,
            vad_filter=True,
            condition_on_previous_text=False,
            word_timestamps=True,
            hotwords=", ".join(words)[:400] or None,
        )
        segments = []
        for s in found:
            segments.append(
                {
                    "start": s.start,
                    "end": s.end,
                    "text": s.text,
                    "words": [(w.start, w.end, w.word) for w in s.words or []],
                }
            )
            status("Transcriberen…", min(1, s.end / info.duration) if info.duration else None)
        if not segments:
            return [{"at": timestamp(0), "speaker": None, "text": NO_SPEECH}]
        status("Sprekers herkennen…", None)
        try:
            turns = speakers.find_turns(samples, count)
        except Exception:  # een transcript zonder sprekers is beter dan geen transcript
            log.exception("sprekers herkennen mislukt")
            turns = []
        cards = speakers.to_cards(speakers.assign(segments, turns))
        return [{"at": timestamp(c["start"]), "speaker": c["speaker"], "text": c["text"]} for c in cards]
