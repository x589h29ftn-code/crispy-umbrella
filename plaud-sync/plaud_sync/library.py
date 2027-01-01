"""De opnames op schijf. Mapjes zijn gewone Windows-mappen; er is geen aparte database.

Een opname is een .ogg-bestand, met het transcript ernaast in een .txt met dezelfde naam.
Wat je in Verkenner verplaatst of hernoemt, klopt dus vanzelf ook in het programma.
"""

from __future__ import annotations

import os
import re
import threading
import time
from pathlib import Path

from .protocol import PlaudError, ogg_duration
from .storage import write_atomic

INBOX = "Nieuw"
_RESERVED = re.compile(r"(con|prn|aux|nul|com[0-9]|lpt[0-9])(\..*)?", re.IGNORECASE)


def clean_name(name: str) -> str:
    name = re.sub(r"\s+", " ", re.sub(r'[<>:"/\\|?*\x00-\x1f]', " ", str(name))).strip(" .")[:100].strip(" .")
    if not name or _RESERVED.fullmatch(name):
        raise PlaudError("Kies een andere naam.")
    return name


def _busy(action: str) -> PlaudError:
    return PlaudError(f"{action} lukt niet: het bestand of de map is in gebruik door een ander programma.")


class Library:
    def __init__(self, root: Path):
        self.lock = threading.RLock()
        self._durations: dict[tuple, float | None] = {}
        self.open(root)

    def open(self, root: Path) -> None:
        with self.lock:
            try:
                (root / INBOX).mkdir(parents=True, exist_ok=True)
            except OSError as e:
                raise PlaudError(f"De map {root} is niet bruikbaar.") from e
            self.root = root.resolve()
            self.transcribing: Path | None = None  # blijft kloppen als je hem intussen verplaatst

    def path(self, relative: str) -> Path:
        """Pad binnen de hoofdmap; alles daarbuiten wordt geweigerd."""
        path = (self.root / relative).resolve()
        if path != self.root and self.root not in path.parents:
            raise PlaudError("Dat pad ligt buiten de opnamemap.")
        return path

    def relative(self, path: Path) -> str:
        return "" if path == self.root else path.relative_to(self.root).as_posix()

    def _recording(self, relative: str) -> Path:
        path = self.path(relative)
        if path.suffix.lower() != ".ogg" or not path.is_file():
            raise PlaudError("Deze opname bestaat niet meer. Is hij verplaatst?")
        return path

    def _folder(self, relative: str) -> Path:
        path = self.path(relative)
        if not path.is_dir():
            raise PlaudError("Deze map bestaat niet meer.")
        return path

    # --- lezen ---------------------------------------------------------------------------

    def _walk(self):
        for folder, names, files in os.walk(self.root):
            names[:] = sorted((n for n in names if not n.startswith(".")), key=str.lower)
            yield Path(folder), files

    def snapshot(self) -> dict:
        folders, recordings = [], []
        with self.lock:
            for folder, files in self._walk():
                if folder != self.root:
                    folders.append(self.relative(folder))
                for name in files:
                    path = folder / name
                    if path.suffix.lower() != ".ogg":
                        continue
                    try:
                        stat = path.stat()
                    except OSError:
                        continue
                    key = (path, stat.st_size, stat.st_mtime_ns)
                    if key not in self._durations:
                        self._durations[key] = ogg_duration(path)
                    recordings.append(
                        {
                            "id": self.relative(path),
                            "name": path.stem,
                            "folder": self.relative(folder),
                            "time": stat.st_mtime,
                            "duration": self._durations[key],
                            "transcribed": path.with_suffix(".txt").exists(),
                        }
                    )
        folders.sort(key=lambda f: (f.split("/")[0] != INBOX, [part.lower() for part in f.split("/")]))
        recordings.sort(key=lambda r: r["time"], reverse=True)
        return {"folders": folders, "recordings": recordings}

    def transcript(self, relative: str) -> str | None:
        try:
            return self._recording(relative).with_suffix(".txt").read_text("utf-8-sig", errors="replace")
        except FileNotFoundError:
            return None

    def audio(self, relative: str) -> bytes:
        return self._recording(relative).read_bytes()

    def search(self, query: str) -> list[str]:
        """Opnames waarvan de naam of het transcript alle zoekwoorden bevat."""
        words = query.lower().split()
        hits = []
        for folder, files in self._walk():
            for name in files:
                path = folder / name
                if path.suffix.lower() != ".ogg":
                    continue
                relative = self.relative(path)
                text = f"{relative}\n{self.transcript(relative) or ''}".lower()
                if all(word in text for word in words):
                    hits.append(relative)
        return hits

    def pending(self, skip: set[Path]) -> Path | None:
        """Nieuwste opname zonder transcript."""
        waiting = [
            path
            for folder, files in self._walk()
            for path in (folder / name for name in files)
            if path.suffix.lower() == ".ogg" and not path.with_suffix(".txt").exists() and path not in skip
        ]
        return max(waiting, key=lambda p: p.stat().st_mtime, default=None)

    # --- schrijven -----------------------------------------------------------------------

    def _free(self, folder: Path, stem: str) -> Path:
        """Een pad zonder bestaande opname of transcript: "naam", "naam (2)", ..."""
        number = 1
        while True:
            path = folder / f"{stem}{f' ({number})' if number > 1 else ''}.ogg"
            if not path.exists() and not path.with_suffix(".txt").exists():
                return path
            number += 1

    def add(self, audio: bytes, started: int) -> Path:
        with self.lock:
            folder = self.root / INBOX
            folder.mkdir(parents=True, exist_ok=True)
            path = self._free(folder, time.strftime("%Y-%m-%d %H.%M", time.localtime(started)))
            write_atomic(path, audio)
            os.utime(path, (started, started))
            return path

    def _relocate(self, source: Path, target: Path) -> Path:
        source_text, target_text = source.with_suffix(".txt"), target.with_suffix(".txt")
        try:
            os.rename(source, target)
            if source_text.exists():
                try:
                    os.rename(source_text, target_text)
                except OSError:
                    os.rename(target, source)  # opname en transcript blijven altijd bij elkaar
                    raise
        except OSError as e:
            raise _busy("Verplaatsen") from e
        if self.transcribing == source:
            self.transcribing = target
        return target

    def move(self, relatives: list[str], folder: str) -> list[str]:
        with self.lock:
            target = self._folder(folder)
            moved = []
            for source in [self._recording(r) for r in relatives]:
                if source.parent != target:
                    source = self._relocate(source, self._free(target, source.stem))
                moved.append(self.relative(source))
            return moved

    def rename(self, relative: str, name: str) -> str:
        with self.lock:
            source, name = self._recording(relative), clean_name(name)
            if name == source.stem:
                return relative
            if name.lower() == source.stem.lower():  # alleen hoofdletters anders
                target = source.with_name(f"{name}.ogg")
            else:
                target = self._free(source.parent, name)
            return self.relative(self._relocate(source, target))

    def trash(self, relatives: list[str]) -> None:
        from send2trash import send2trash

        with self.lock:
            for path in [self._recording(r) for r in relatives]:
                try:
                    for file in (path, path.with_suffix(".txt")):
                        if file.exists():
                            send2trash(file)
                except OSError as e:
                    raise _busy("Verwijderen") from e
                if self.transcribing == path:
                    self.transcribing = None

    def create_folder(self, parent: str, name: str) -> str:
        with self.lock:
            path = self._folder(parent) / clean_name(name)
            try:
                path.mkdir()
            except FileExistsError as e:
                raise PlaudError("Er is al een map met die naam.") from e
            return self.relative(path)

    def rename_folder(self, relative: str, name: str) -> str:
        with self.lock:
            source = self._own_folder(relative)
            target = source.with_name(clean_name(name))
            if target.exists() and target.name.lower() != source.name.lower():
                raise PlaudError("Er is al een map met die naam.")
            try:
                os.rename(source, target)
            except OSError as e:
                raise _busy("Hernoemen") from e
            if self.transcribing and source in self.transcribing.parents:
                self.transcribing = target / self.transcribing.relative_to(source)
            return self.relative(target)

    def delete_folder(self, relative: str) -> None:
        with self.lock:
            try:
                self._own_folder(relative).rmdir()
            except OSError as e:
                raise PlaudError("Alleen een lege map kan weg. Verplaats eerst de opnames eruit.") from e

    def _own_folder(self, relative: str) -> Path:
        path = self._folder(relative)
        if path in (self.root, self.root / INBOX):
            raise PlaudError(f"De map “{path.name}” hoort bij het programma en blijft staan.")
        return path

    def finish_transcript(self, text: str) -> None:
        """Schrijf het transcript naast de opname, ook als die tijdens het werk verplaatst is."""
        with self.lock:
            path, self.transcribing = self.transcribing, None
            if path and path.exists():
                # Met BOM, zodat ook Word en oudere Windows-programma's de tekens goed lezen.
                write_atomic(path.with_suffix(".txt"), text.encode("utf-8-sig"))
