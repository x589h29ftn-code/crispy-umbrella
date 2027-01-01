"""Bestanden erin en eruit: geluid toevoegen, een Word-document maken en een back-up."""

from __future__ import annotations

import io
import json
import os
import re
import shutil
import time
from collections.abc import Callable
from pathlib import Path

from . import vault
from .protocol import PlaudError

SOUND = ("mp3", "m4a", "wav", "ogg", "opus", "flac", "aac", "wma", "amr", "mp4", "mov", "webm", "mkv")
BACKUP_NAME = "Plaud opnames back-up"


def to_ogg(source: Path, target: Path | io.BytesIO, progress: Callable[[float | None], None]) -> None:
    """Zet elk gangbaar geluids- of videobestand om naar hetzelfde formaat als de recorder. Het origineel blijft staan."""
    import av

    try:
        with av.open(str(source)) as incoming, av.open(str(target) if isinstance(target, Path) else target, "w", format="ogg") as outgoing:
            if not incoming.streams.audio:
                raise PlaudError(f"In “{source.name}” zit geen geluid.")
            total = incoming.duration / av.time_base if incoming.duration else None
            stream = outgoing.add_stream("libopus", rate=48000, layout="mono")
            stream.bit_rate = 48000
            resampler = av.AudioResampler(format="s16", layout="mono", rate=48000)
            made = 0
            for frame in incoming.decode(audio=0):
                frame.pts = None
                for part in resampler.resample(frame):
                    outgoing.mux(stream.encode(part))
                    made += part.samples
                progress(min(1, made / 48000 / total) if total else None)
            for part in resampler.resample(None):
                outgoing.mux(stream.encode(part))
                made += part.samples
            outgoing.mux(stream.encode(None))
    except (av.error.FFmpegError, OSError) as e:
        raise PlaudError(f"“{source.name}” kan niet worden gelezen. Is het een geluidsbestand?") from e
    if not made:
        raise PlaudError(f"In “{source.name}” zit geen geluid.")


def vault_id(folder: Path) -> str | None:
    """Kenmerk van de sleutel waarmee een map is versleuteld; None zonder wachtwoord."""
    try:
        return json.loads((folder / vault.NAME).read_text("utf-8")).get("id", "eerste")
    except FileNotFoundError:
        return None
    except (ValueError, AttributeError):
        return "onbekend"


def backup(root: Path, chosen: Path, progress: Callable[[float], None]) -> tuple[Path, int, Path | None]:
    """Kopieert wat nieuw of gewijzigd is. In de back-up wordt nooit iets verwijderd."""
    root, target = root.resolve(), (chosen if chosen.name == BACKUP_NAME else chosen / BACKUP_NAME).resolve()
    if target == root or root in target.parents or target in root.parents:
        raise PlaudError("Kies een plek buiten je opnamemap, bijvoorbeeld een USB-schijf.")
    files = [p for p in root.rglob("*") if p.is_file() and p.suffix != ".tmp"]
    copied, aside = 0, None
    try:
        if target.exists() and vault_id(target) != vault_id(root):
            # Andere sleutel: door elkaar zou een deel van de oude back-up onleesbaar worden.
            aside = target.with_name(f"{BACKUP_NAME} - oud {time.strftime('%Y-%m-%d %H.%M.%S')}")
            os.rename(target, aside)
        for number, source in enumerate(files, 1):
            goal = target / source.relative_to(root)
            try:
                now = source.stat()
                old = goal.stat() if goal.exists() else None
                # USB-schijven bewaren tijden op 2 seconden nauwkeurig.
                if not old or old.st_size != now.st_size or abs(old.st_mtime - now.st_mtime) > 2:
                    goal.parent.mkdir(parents=True, exist_ok=True)
                    temp = goal.with_name(goal.name + ".tmp")
                    shutil.copy2(source, temp)
                    os.replace(temp, goal)
                    copied += 1
            except FileNotFoundError:
                if source.exists():
                    raise  # de schijf is weg, niet de opname
            progress(number / len(files))
    except OSError as e:
        raise PlaudError("De back-up is niet gelukt. Is er genoeg ruimte en zit de schijf er nog in?") from e
    return target, copied, aside


# --- Word ----------------------------------------------------------------------------------


def _clean(text: str) -> str:
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", text)


def _inline(paragraph, text: str) -> None:
    for part in re.split(r"(\*\*[^*]+\*\*|\*[^*\s][^*]*\*)", _clean(text)):
        if part.startswith("**") and len(part) > 4:
            paragraph.add_run(part[2:-2]).bold = True
        elif part.startswith("*") and len(part) > 2 and part.endswith("*"):
            paragraph.add_run(part[1:-1]).italic = True
        elif part:
            paragraph.add_run(part)


def _markdown(document, text: str) -> None:
    for raw in text.splitlines():
        if not raw.strip() or re.fullmatch(r"\s*([-*_])\1{2,}\s*", raw):
            continue
        if head := re.match(r"(#{1,6})\s+(.*)", raw):
            _inline(document.add_heading(level=min(len(head[1]) + 1, 4)), head[2])
        elif item := re.match(r"(\s*)([-*+]|\d+[.)])\s+(.*)", raw):
            level = min(len(item[1].expandtabs(4)) // 2, 2)
            if item[2][0].isdigit():  # het nummer zelf uitschrijven: Word telt anders door over lijsten heen
                _inline(document.add_paragraph(style="List Continue"), f"{item[2]} {item[3]}")
            else:
                _inline(document.add_paragraph(style="List Bullet" + (f" {level + 1}" if level else "")), item[3])
        else:
            _inline(document.add_paragraph(), raw.lstrip("> ").strip())


def word(target: Path, title: str, facts: str, summary: str | None, actions: list[dict], lines: list[dict]) -> None:
    from docx import Document
    from docx.shared import Pt, RGBColor

    document = Document()
    document.styles["Normal"].font.name = "Calibri"
    document.styles["Normal"].font.size = Pt(11)
    document.core_properties.title = _clean(title)
    document.core_properties.author = ""
    document.add_heading(_clean(title), 1)
    document.add_paragraph().add_run(_clean(facts)).font.color.rgb = RGBColor(0x66, 0x66, 0x66)
    if summary:
        _markdown(document, summary)
    if actions:
        document.add_heading("Acties", 2)
        table = document.add_table(rows=1, cols=4, style="Light Grid Accent 1")
        for cell, text in zip(table.rows[0].cells, ("Actie", "Wie", "Wanneer", "Klaar")):
            cell.text = text
        for action in actions:
            due = "-".join(reversed(action["due"].split("-"))) if action["due"] else ""
            for cell, text in zip(
                table.add_row().cells, (action["text"], action["who"], due, "ja" if action["done"] else "")
            ):
                cell.text = _clean(text)
    if lines:
        document.add_heading("Transcript", 2)
        for line in lines:
            paragraph = document.add_paragraph()
            if line["at"]:
                paragraph.add_run(line["at"] + "  ").font.color.rgb = RGBColor(0x88, 0x88, 0x88)
            if line["speaker"]:
                paragraph.add_run(_clean(line["speaker"]) + ": ").bold = True
            paragraph.add_run(_clean(line["text"]))
    try:
        document.save(str(target))
    except OSError as e:
        raise PlaudError("Opslaan lukt niet. Staat dit document nog open in Word?") from e


def facts(recording: dict) -> str:
    parts = [time.strftime("%d-%m-%Y %H:%M", time.localtime(recording["time"]))]
    if recording["duration"]:
        parts.append(f"{max(1, round(recording['duration'] / 60))} min")
    return " · ".join([*parts, *filter(None, [recording["folder"].replace("/", " › ")]), *recording["tags"]])
