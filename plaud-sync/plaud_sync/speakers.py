"""Herkent op deze pc wie er wanneer spreekt. De stemmen zelf worden nergens bewaard."""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path

log = logging.getLogger(__name__)

RATE = 16000
SEGMENTATION, VOICES = "sprekers-segmentatie.onnx", "sprekers-stemmen.onnx"
SPLIT_AFTER = 1.0  # zoveel seconden moet een tweede spreker praten om een zin te splitsen
CARD_LENGTH = 60  # langere stukken van één spreker krijgen een nieuw blok

Turn = tuple[float, float, int]


def model_folder() -> Path:
    """Naast het programma (meegeleverd door de installer) of, bij ontwikkelen, in de bronmap."""
    return Path(getattr(sys, "_MEIPASS", Path(__file__).parent.parent)) / "modellen"


def find_turns(audio, count: int | None = None, threshold: float = 0.8) -> list[Turn]:
    """(begin, eind, spreker) per beurt; leeg als het model ontbreekt of niets herkent.

    count is het aantal sprekers als de gebruiker dat heeft opgegeven.
    """
    folder = model_folder()
    if not (folder / SEGMENTATION).exists() or not (folder / VOICES).exists():
        log.warning("sprekermodel ontbreekt in %s", folder)
        return []
    import sherpa_onnx as so

    threads = max(2, (os.cpu_count() or 4) // 2)
    pyannote = so.OfflineSpeakerSegmentationPyannoteModelConfig(model=str(folder / SEGMENTATION))
    config = so.OfflineSpeakerDiarizationConfig(
        segmentation=so.OfflineSpeakerSegmentationModelConfig(pyannote=pyannote, num_threads=threads),
        embedding=so.SpeakerEmbeddingExtractorConfig(model=str(folder / VOICES), num_threads=threads),
        clustering=so.FastClusteringConfig(num_clusters=count or -1, threshold=threshold),
        min_duration_on=0.3,
        min_duration_off=0.5,
    )
    result = so.OfflineSpeakerDiarization(config).process(audio)
    return [(t.start, t.end, t.speaker) for t in result.sort_by_start_time()]


def _talk_time(start: float, end: float, turns: list[Turn]) -> dict[int, float]:
    time: dict[int, float] = {}
    for a, b, who in turns:
        overlap = min(end, b) - max(start, a)
        if overlap > 0:
            time[who] = time.get(who, 0) + overlap
    return time


def _nearest(start: float, end: float, turns: list[Turn]) -> int:
    return min(turns, key=lambda t: max(t[0] - end, start - t[1], 0))[2]


def assign(segments: list[dict], turns: list[Turn]) -> list[dict]:
    """Geeft elk stuk tekst een spreker; splitst op woordniveau waar twee mensen in één zin praten.

    segments: [{start, end, text, words: [(start, end, woord), ...]}, ...]
    """
    pieces = []
    for segment in segments:
        time = _talk_time(segment["start"], segment["end"], turns)
        if not turns:
            pieces.append({**segment, "who": None})
        elif len([t for t in time.values() if t >= SPLIT_AFTER]) < 2 or not segment["words"]:
            who = max(time, key=time.get) if time else _nearest(segment["start"], segment["end"], turns)
            pieces.append({**segment, "who": who})
        else:
            serious = {who for who, t in time.items() if t >= SPLIT_AFTER}
            usable = [t for t in turns if t[2] in serious]
            runs: list[dict] = []
            for start, end, word in segment["words"]:
                mine = _talk_time(start, end, usable)
                who = max(mine, key=mine.get) if mine else _nearest(start, end, usable)
                if runs and runs[-1]["who"] == who:
                    runs[-1]["text"] += word
                    runs[-1]["end"] = end
                else:
                    runs.append({"start": start, "end": end, "text": word, "who": who})
            pieces += runs
    return pieces


def to_cards(pieces: list[dict]) -> list[dict]:
    """Voegt opeenvolgende zinnen van dezelfde spreker samen en nummert sprekers op volgorde van spreken."""
    order: dict[int, int] = {}
    cards: list[dict] = []
    for piece in pieces:
        text = piece["text"].strip()
        if not text:
            continue
        who = piece["who"]
        if who is not None:
            order.setdefault(who, len(order) + 1)
        last = cards[-1] if cards else None
        if last and last["who"] == who and piece["start"] - last["start"] < CARD_LENGTH:
            last["text"] += " " + text
        else:
            cards.append({"start": piece["start"], "who": who, "text": text})
    for card in cards:
        card["speaker"] = f"Spreker {order[card['who']]}" if card["who"] is not None else None
    return cards
