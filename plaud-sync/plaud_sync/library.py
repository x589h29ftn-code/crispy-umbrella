"""De opnames op schijf. Mapjes zijn gewone Windows-mappen; er is geen aparte database.

Naast elke opname (.ogg) staan bestanden met dezelfde naam:
  .txt   het transcript, regels als "[00:01:14] Spreker 1: tekst"
  .md    de gekozen samenvatting
  .json  labels, sprekers, alle samenvattingen, acties, mindmap en vragen
Met een wachtwoord is de inhoud van die bestanden versleuteld (zie vault.py); namen blijven leesbaar.
Wat je in Verkenner verplaatst of hernoemt, klopt dus vanzelf ook in het programma.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from pathlib import Path

from .protocol import MAX_OGG_PAGE, PlaudError, ogg_duration, tail_duration, valid_ogg_length
from .storage import write_atomic
from .vault import HEAD, Locked, Vault, is_sealed, sealed_duration

INBOX = "Nieuw"
COMPANIONS = (".txt", ".md", ".json")  # verhuizen altijd mee met de opname
_LINE = re.compile(r"^\[(\d+:\d\d:\d\d)\] ?(.*)$")
_OWN = re.compile(r"^(.+) - eigen versie \d+$")
_RESERVED = re.compile(r"(con|prn|aux|nul|com[0-9]|lpt[0-9])(\..*)?", re.IGNORECASE)


def clean_name(name: str) -> str:
    name = re.sub(r"\s+", " ", re.sub(r'[<>:"/\\|?*\x00-\x1f]', " ", str(name))).strip(" .")[:100].strip(" .")
    if not name or _RESERVED.fullmatch(name):
        raise PlaudError("Kies een andere naam.")
    return name


def clean_speaker(name: str) -> str:
    name = " ".join(str(name).replace(":", " ").split())[:60]
    if not name:
        raise PlaudError("Geef de spreker een naam.")
    return name


def replace_words(text: str, corrections: dict[str, str]) -> str:
    """Vervangt hele woorden; "Jan" raakt "Jansen" dus niet."""
    for wrong, right in corrections.items():

        def better(match: re.Match, right: str = right) -> str:
            # "Prognose" aan het begin van een zin houdt zijn hoofdletter.
            start = match[0][0].isupper() and not match[0][:2].isupper() and right.islower()
            return right[0].upper() + right[1:] if start else right

        text = re.sub(rf"(?<!\w){re.escape(wrong)}(?!\w)", better, text, flags=re.I)
    return text


def _busy(action: str) -> PlaudError:
    return PlaudError(f"{action} lukt niet: het bestand of de map is in gebruik door een ander programma.")


class Library:
    def __init__(self, root: Path):
        self.lock = threading.RLock()
        self._durations: dict[tuple, float | None] = {}
        self._details: dict[Path, tuple] = {}
        self.open(root)

    def open(self, root: Path) -> None:
        with self.lock:
            try:
                (root / INBOX).mkdir(parents=True, exist_ok=True)
            except OSError as e:
                raise PlaudError(f"De map {root} is niet bruikbaar.") from e
            self.root = root.resolve()
            self.vault = Vault(self.root)
            self._details.clear()
            # Waar nu aan gewerkt wordt; blijft kloppen als je de opname intussen verplaatst.
            self.transcribing: Path | None = None
            self.thinking: Path | None = None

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

    # --- bestanden, versleuteld of niet ------------------------------------------------------

    def read(self, path: Path) -> bytes:
        return self.vault.open(path.read_bytes())

    def _read_text(self, path: Path) -> str:
        return self.read(path).decode("utf-8-sig", errors="replace")

    def _write(self, path: Path, data: bytes, duration: float | None = None) -> None:
        write_atomic(path, self.vault.seal(data, duration))

    @staticmethod
    def _duration(path: Path) -> float | None:
        try:
            with open(path, "rb") as f:
                head = f.read(HEAD)
        except OSError:
            return None
        return sealed_duration(head) if is_sealed(head) and len(head) == HEAD else ogg_duration(path)

    def _belongings(self) -> list[Path]:
        """Alles wat bij een opname hoort. Andere bestanden in de map laten we met rust."""
        found = []
        for folder, files in self._walk():
            stems = {Path(name).stem for name in files if name.lower().endswith(".ogg")}
            for name in files:
                path = folder / name
                own = _OWN.match(path.stem) if path.suffix == ".md" else None
                if path.suffix.lower() in (".ogg", *COMPANIONS) and (path.stem in stems or own and own[1] in stems):
                    found.append(path)
        return found

    def _sealed_files(self) -> list[Path]:
        """Ook losse versleutelde bestanden, bijvoorbeeld een transcript waarvan de opname al weg is."""
        found = []
        for folder, _, files in os.walk(self.root):
            for path in (Path(folder, name) for name in files):
                try:
                    with open(path, "rb") as f:
                        if is_sealed(f.read(HEAD)):
                            found.append(path)
                except FileNotFoundError:
                    pass
                except OSError as e:  # niet stil overslaan: zonder sleutel is het straks onleesbaar
                    raise _busy("Lezen") from e
        return found

    def renew(self, progress) -> None:
        """Zet alles over naar de nieuwe sleutel. Gaat na een onderbreking verder waar het was."""

        def one_pass(report) -> None:
            files = self._sealed_files()
            for number, path in enumerate(files, 1):
                with self.lock:
                    try:
                        stat, data = path.stat(), path.read_bytes()
                        if not self.vault.is_current(data):
                            try:
                                plain = self.vault.open(data)
                            except PlaudError:  # past op geen van beide sleutels: was al beschadigd
                                continue
                            write_atomic(path, self.vault.seal(plain, sealed_duration(data[:HEAD])))
                            os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
                    except FileNotFoundError:
                        pass
                    except OSError as e:
                        raise _busy("Opnieuw versleutelen") from e
                report(number / len(files))

        one_pass(progress)
        with self.lock:  # wat intussen is verplaatst, en dan pas de oude sleutel weg
            one_pass(lambda done: None)
            self.vault.finish_renewal()

    def convert(self, seal: bool, progress) -> int:
        """Versleutelt alles wat nog leesbaar is, of maakt alles weer leesbaar. Mag onderbroken worden."""
        changed, damaged = 0, []
        files = self._belongings() if seal else self._sealed_files()
        for number, path in enumerate(files, 1):
            with self.lock:
                try:
                    with open(path, "rb") as f:
                        sealed = is_sealed(f.read(HEAD))
                    if sealed != seal:
                        stat, data = path.stat(), self.read(path)
                        if seal:
                            duration = tail_duration(data[-2 * MAX_OGG_PAGE :]) if path.suffix.lower() == ".ogg" else None
                            data = self.vault.seal(data, duration)
                        write_atomic(path, data)
                        os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))  # de datum van het gesprek
                        changed += 1
                except FileNotFoundError:
                    pass  # intussen verplaatst; volgende keer
                except Locked:
                    raise
                except PlaudError:  # één kapot bestand houdt de rest niet tegen
                    damaged.append(path.name)
                except OSError as e:
                    raise _busy("Versleutelen" if seal else "Ontsleutelen") from e
            progress(number / len(files))
        if damaged:
            raise PlaudError(f"{len(damaged)} bestand(en) zijn beschadigd, zoals “{damaged[0]}”. De rest is gelukt.")
        return changed

    def all_readable(self) -> bool:
        return not self._sealed_files()

    def all_sealed(self) -> bool:
        return not set(self._belongings()) - set(self._sealed_files())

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
                        self._durations[key] = self._duration(path)
                    details, revision = self._details_of(path)
                    recordings.append(
                        {
                            "id": self.relative(path),
                            "name": path.stem,
                            "folder": self.relative(folder),
                            "time": stat.st_mtime,
                            "duration": self._durations[key],
                            "transcribed": path.with_suffix(".txt").exists(),
                            "tags": details["tags"],
                            "sensitive": details["sensitive"],
                            "allowed": details["allowed"],
                            "actions": details["actions"],
                            "summarized": bool(details["summaries"]),
                            "revision": revision,
                        }
                    )
        folders.sort(key=lambda f: (f.split("/")[0] != INBOX, [part.lower() for part in f.split("/")]))
        recordings.sort(key=lambda r: r["time"], reverse=True)
        return {"folders": folders, "recordings": recordings}

    # --- gegevens bij een opname ---------------------------------------------------------

    def _details_of(self, path: Path) -> tuple[dict, str]:
        """Inhoud van de .json, plus een kenmerk dat verandert zodra transcript of gegevens wijzigen."""
        stamps = []
        for suffix in (".txt", ".json"):
            try:
                stat = path.with_suffix(suffix).stat()
                stamps.append((stat.st_mtime_ns, stat.st_size))
            except OSError:
                stamps.append(None)
        cached = self._details.get(path)
        if cached is None or cached[0] != stamps[1]:
            stored, problem = {}, None
            if stamps[1]:
                try:
                    stored = json.loads(self.read(path.with_suffix(".json")))
                except PlaudError as e:
                    problem = e  # wel tonen, maar nooit overschrijven
                except (OSError, ValueError):
                    pass
            details = {"tags": [], "speakers": [], "sensitive": False, "allowed": False,
                       "summaries": [], "chosen": None, "mindmap": None, "chat": [], "actions": [], "count": None}  # fmt: skip
            if isinstance(stored, dict):
                for name, default in details.items():
                    value = stored.get(name)
                    if default is None or isinstance(value, type(default)):
                        details[name] = value
            self._details[path] = cached = (stamps[1], details, problem)
        return cached[1], repr(stamps)

    def details(self, relative: str) -> dict:
        with self.lock:
            path = self._recording(relative)
            details = self._details_of(path)[0]
            if problem := self._details[path][2]:
                raise PlaudError(str(problem))
            return json.loads(json.dumps(details))

    def change(self, relative: str, edit) -> None:
        """Past de gegevens bij een opname aan en houdt de .md gelijk met de gekozen samenvatting."""
        with self.lock:
            path, details = self._recording(relative), self.details(relative)
            before = self._chosen_text(details)
            edit(details)
            self._write(path.with_suffix(".json"), json.dumps(details, ensure_ascii=False, indent=1).encode())
            after = self._chosen_text(details)
            if after != before:
                self._write_summary(path.with_suffix(".md"), before, after)

    def _write_summary(self, file: Path, before: str | None, after: str | None) -> None:
        if file.exists() and self._read_text(file) != before:
            # Zelf aangepast, bijvoorbeeld in Word of Kladblok: dat werk overschrijven we niet.
            number = 1
            while (kept := file.with_name(f"{file.stem} - eigen versie {number}.md")).exists():
                number += 1
            file.rename(kept)
        if after:
            self._write(file, after.encode("utf-8-sig"))
        else:
            file.unlink(missing_ok=True)

    @staticmethod
    def _chosen_text(details: dict) -> str | None:
        return next((s["text"] for s in details["summaries"] if s["id"] == details["chosen"]), None)

    def all_tags(self) -> list[str]:
        with self.lock:
            return sorted({t for r in self.snapshot()["recordings"] for t in r["tags"]}, key=str.lower)

    # --- transcript ----------------------------------------------------------------------

    def transcript(self, relative: str) -> str | None:
        try:
            return self._read_text(self._recording(relative).with_suffix(".txt"))
        except FileNotFoundError:
            return None

    def lines(self, relative: str) -> list[dict] | None:
        """Het transcript in blokken: [{at, speaker, text}, ...]."""
        text = self.transcript(relative)
        if text is None:
            return None
        speakers = self.details(relative)["speakers"]
        lines = []
        for raw in filter(None, text.splitlines()):
            match = _LINE.match(raw)
            at, rest = match.groups() if match else (None, raw)
            speaker = next((name for name in speakers if rest.startswith(name + ": ")), None)
            lines.append({"at": at, "speaker": speaker, "text": rest[len(speaker) + 2 :] if speaker else rest})
        return lines

    def _write_lines(self, path: Path, lines: list[dict]) -> None:
        text = "".join(
            (f"[{line['at']}] " if line["at"] else "")
            + (f"{line['speaker']}: " if line["speaker"] else "")
            + " ".join(line["text"].split())
            + "\n"
            for line in lines
        )
        # Met BOM, zodat ook Word en oudere Windows-programma's de tekens goed lezen.
        self._write(path.with_suffix(".txt"), text.encode("utf-8-sig"))

    def _save_lines(self, relative: str, lines: list[dict]) -> None:
        names = list(dict.fromkeys(line["speaker"] for line in lines if line["speaker"]))
        # Eerst de namen, dan de tekst: zo is een spreker nooit onbekend bij het lezen.
        self.change(relative, lambda d: d.update(speakers=list(dict.fromkeys(names + d["speakers"]))))
        self._write_lines(self._recording(relative), lines)
        self.change(relative, lambda d: d.update(speakers=names))

    def edit_line(self, relative: str, index: int, before: str, text: str, speaker: str | None) -> None:
        with self.lock:
            lines = self.lines(relative) or []
            if not 0 <= index < len(lines) or lines[index]["text"] != before:
                raise PlaudError("Het transcript is intussen gewijzigd. Probeer het opnieuw.")
            if not text.strip():
                raise PlaudError("De tekst mag niet leeg zijn.")
            lines[index].update(text=text, speaker=clean_speaker(speaker) if speaker else None)
            self._save_lines(relative, lines)

    def rename_speaker(self, relative: str, old: str, new: str) -> None:
        with self.lock:
            lines, new = self.lines(relative) or [], clean_speaker(new)
            for line in lines:
                if line["speaker"] == old:
                    line["speaker"] = new
            self._save_lines(relative, lines)

    def replace_word(self, relative: str, wrong: str, right: str) -> None:
        with self.lock:
            lines = self.lines(relative) or []
            for line in lines:
                line["text"] = replace_words(line["text"], {wrong: right})
            self._save_lines(relative, lines)

    def drop_transcript(self, relative: str) -> None:
        """Zet het transcript in de Prullenbak, zodat de opname opnieuw wordt getranscribeerd."""
        from send2trash import send2trash

        with self.lock:
            text = self._recording(relative).with_suffix(".txt")
            try:
                if text.exists():
                    send2trash(text)
            except OSError as e:
                raise _busy("Opnieuw transcriberen") from e

    def audio(self, relative: str) -> bytes:
        return self.read(self._recording(relative))

    def search(self, query: str) -> list[str]:
        """Opnames met alle zoekwoorden in naam, labels, transcript of samenvattingen."""
        words = query.lower().split()
        hits = []
        for folder, files in self._walk():
            for name in files:
                path = folder / name
                if path.suffix.lower() != ".ogg":
                    continue
                relative = self.relative(path)
                details = self._details_of(path)[0]
                try:
                    transcript = self.transcript(relative) or ""
                except PlaudError:
                    transcript = ""
                parts = [relative, transcript, *details["tags"]]
                parts += [s["text"] for s in details["summaries"]] + [a["text"] for a in details["actions"]]
                text = "\n".join(parts).lower()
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
        """Een pad waar nog niets met die naam staat: "naam", "naam (2)", ..."""
        number = 1
        while True:
            path = folder / f"{stem}{f' ({number})' if number > 1 else ''}.ogg"
            if not any(path.with_suffix(suffix).exists() for suffix in (".ogg", *COMPANIONS)):
                return path
            number += 1

    def add(self, audio: bytes, started: float, name: str | None = None, where: str = INBOX) -> Path:
        with self.lock:
            folder = self.path(where)
            if not folder.is_dir():  # intussen hernoemd of verwijderd
                folder = self.root / INBOX
                folder.mkdir(parents=True, exist_ok=True)
            path = self._free(folder, name or time.strftime("%Y-%m-%d %H.%M", time.localtime(started)))
            self._write(path, audio, tail_duration(audio[-2 * MAX_OGG_PAGE :]))
            os.utime(path, (started, started))
            return path

    def copies(self, started: int, recordings: list[dict] | None = None) -> list[Path]:
        """Opnames op deze pc die op dat moment begonnen; de tijd blijft gelijk bij hernoemen en verplaatsen."""
        with self.lock:
            if recordings is None:
                recordings = self.snapshot()["recordings"]
            return [self.path(r["id"]) for r in recordings if abs(r["time"] - started) <= 2]

    def is_complete(self, path: Path, remote_size: int) -> bool:
        """Leest het hele bestand: elk stukje geluid klopt en er ontbreekt niets vergeleken met de recorder."""
        try:
            with self.lock:
                audio = self.read(path)
        except OSError:
            return False
        # Op de recorder zit er een kop van 512 bytes voor, en soms een half geschreven laatste pagina achter.
        return (
            0 < len(audio) == valid_ogg_length(audio)
            and 0 <= remote_size - len(audio) <= 512 + MAX_OGG_PAGE
        )

    def _relocate(self, source: Path, target: Path) -> Path:
        done: list[tuple[Path, Path]] = []
        try:
            for suffix in (".ogg", *COMPANIONS):
                old, new = source.with_suffix(suffix), target.with_suffix(suffix)
                if old.exists():
                    os.rename(old, new)
                    done.append((old, new))
        except OSError as e:
            for old, new in reversed(done):  # de opname en wat erbij hoort blijven altijd samen
                os.rename(new, old)
            raise _busy("Verplaatsen") from e
        self._follow(lambda path: target if path == source else path)
        return target

    def _follow(self, moved) -> None:
        self.transcribing = self.transcribing and moved(self.transcribing)
        self.thinking = self.thinking and moved(self.thinking)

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
                    for file in (path, *(path.with_suffix(suffix) for suffix in COMPANIONS)):
                        if file.exists():
                            send2trash(file)
                except OSError as e:
                    raise _busy("Verwijderen") from e
                self._follow(lambda active, gone=path: None if active == gone else active)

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
            self._follow(lambda p: target / p.relative_to(source) if source in p.parents else p)
            return self.relative(target)

    def move_folder(self, relative: str, parent: str) -> str:
        """Zet een map met alles erin in een andere map; "" is het hoogste niveau."""
        with self.lock:
            source, into = self._own_folder(relative), self._folder(parent)
            if into == source or source in into.parents:
                raise PlaudError("Een map kan niet in zichzelf.")
            inbox = self.root / INBOX
            if into == inbox or inbox in into.parents:
                raise PlaudError(f"“{INBOX}” is alleen voor nieuwe opnames. Kies een andere map.")
            if source.parent == into:
                return relative
            target = into / source.name
            if target.exists():
                raise PlaudError(f"Daar staat al een map “{source.name}”. Geef een van de twee eerst een andere naam.")
            try:
                os.rename(source, target)
            except OSError as e:
                raise _busy("Verplaatsen") from e
            self._follow(lambda p: target / p.relative_to(source) if source in p.parents else p)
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

    def finish_transcript(self, lines: list[dict]) -> None:
        """Schrijf het transcript naast de opname, ook als die tijdens het werk verplaatst is."""
        with self.lock:
            path, self.transcribing = self.transcribing, None
            if path and path.exists():
                self._save_lines(self.relative(path), lines)
