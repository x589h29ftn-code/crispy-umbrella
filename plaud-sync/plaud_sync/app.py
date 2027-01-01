"""Verbindt de onderdelen en beantwoordt de vragen van de interface."""

from __future__ import annotations

import asyncio
import base64
import io
import logging
import os
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

from . import claude, files, storage, vaktermen, vault
from .account import LOGIN_COOKIE, LOGIN_URL, Account
from .library import INBOX, Library, clean_name, replace_words
from .protocol import SETTING_ERASE, SETTING_UPLOAD, PlaudError, decrypt_recording, load_private_key
from .recorder import NeedsKeyError
from .transcribe import Transcriber, downloaded

log = logging.getLogger(__name__)

MAX_TEXT = 500_000  # tekens per vraag aan Claude; genoeg voor ongeveer tien uur gesprek
SEARCHING = "Recorder zoeken… druk op de knop van de Note Pro"
CALL = "Telefoongesprek"  # label
LAYOUT = {"side": 276, "tabs": 158, "side_closed": False, "tabs_closed": False}
CLOUD_FOLDERS = ("onedrive", "dropbox", "google drive", "googledrive", "icloud")


class App:
    ACTIONS = {
        "state", "sync", "link", "link_with_code", "unlink", "detail", "audio", "search",
        "move", "rename", "trash", "create_folder", "rename_folder", "move_folder", "delete_folder",
        "reveal", "choose_root", "set_option", "retry_transcription", "transcribe_again",
        "set_tags", "set_sensitive", "edit_line", "rename_speaker", "remember", "set_words",
        "check_claude", "install_claude", "login_claude", "stop_claude",
        "summarize", "choose_summary", "delete_summary", "mindmap", "ask", "clear_chat",
        "write_summary", "save_style", "delete_style", "find_actions", "save_action", "delete_action",
        "add_files", "make_backup", "export_word",
        "lock", "unlock", "recover", "prepare_password", "protect", "unprotect", "change_password", "prepare_renewal", "set_layout", "set_order",
        "look_at_recorder", "stop_upload", "learn_calls", "forget_calls", "clean_recorder", "save_key_copy", "choose_key_copy", "open_key_copy",
    }
    WHILE_LOCKED = {"state", "lock", "unlock", "recover", "choose_root"}  # fmt: skip

    def __init__(self) -> None:
        self.window = None
        self.settings = storage.Settings()
        if not self.settings.get("starter"):  # eenmalig; daarna is de lijst van de gebruiker
            self.settings.set("words", {**vaktermen.starter(), **self.settings.get("words")})
            self.settings.set("starter", True)
        try:
            self.library = Library(self.settings.root)
        except PlaudError:  # bijvoorbeeld een losgekoppelde schijf
            self.settings.set("root", None)
            self.library = Library(self.settings.root)
        self.locked = self.library.vault.active
        self._new_password: tuple[str, str, bool] | None = None
        self._wrong, self._wait_until = 0, 0.0
        self._guess_lock = threading.Lock()
        self.keys = storage.load_keys()
        self.transcriber = Transcriber()
        self._sync_lock = threading.Lock()
        self._link_lock = threading.Lock()
        self._wake = threading.Event()
        self._failed: set[Path] = set()
        self._sync = {"busy": False, "message": "", "progress": None, "error": None, "needs_key": False}
        self._text = {"busy": False, "message": "", "progress": None, "error": None, "id": None}
        self._job = {"busy": False, "message": "", "progress": None, "error": None}  # toevoegen of back-up
        self._job_lock = threading.Lock()
        self._battery: int | None = None
        self._remote: dict | None = None  # wat er volgens de recorder zelf op staat
        self._key_copy: bytes | None = None
        self.claude = claude.Claude()
        self._claude = {"checked": False, "installed": False, "linked": False, "plan": None}
        self._ai_lock = threading.Lock()
        self._ai = {"busy": False, "kind": None, "folder": None, "text": "", "error": None}
        self._folder_chats: dict[str, list[dict]] = {}  # alleen zolang het programma open is

    def start(self) -> None:
        threading.Thread(target=self._transcribe_forever, daemon=True).start()
        threading.Thread(target=self.check_claude, daemon=True).start()
        self._wake.set()

    def call(self, action: str, args: list | None = None) -> dict:
        """Enige ingang voor de interface; geeft fouten als leesbare tekst terug."""
        try:
            if action not in self.ACTIONS:
                raise PlaudError("Onbekende actie.")
            if self.locked and action not in self.WHILE_LOCKED:
                raise vault.Locked("Naslag is vergrendeld.")
            return {"value": getattr(self, action)(*(args or []))}
        except PlaudError as e:
            return {"error": str(e)}
        except Exception:
            log.exception("actie %s mislukt", action)
            return {"error": "Er ging iets mis. Zie het logboek in de programmamap."}

    # --- toestand en instellingen ----------------------------------------------------------

    def state(self) -> dict:
        with self.library.lock:
            if self.locked:
                return {"locked": True, "theme": self.settings.get("theme"), "root": str(self.library.root)}
            active = self.library.transcribing
            current = self.library.relative(active) if active else None
            thinking = self.library.thinking
            snapshot = self.library.snapshot()
            for recording in snapshot["recordings"]:
                recording["scene"] = self._scene(recording["time"])
            return {
                **snapshot,
                "recorder": self.settings.get("recorder"),
                "call_scene": self.settings.get("call_scene"),
                "locked": False,
                "protected": self.library.vault.active,
                "layout": {**LAYOUT, **self.settings.get("layout")},
                "sort_folders": self.settings.get("sort_folders"),
                "sort_recordings": self.settings.get("sort_recordings"),
                "order": self.settings.get("order"),
                "autolock": self.settings.get("autolock"),
                "linked": bool(self.keys),
                "root": str(self.library.root),
                "cloud": any(c in str(self.library.root).lower() for c in CLOUD_FOLDERS),
                "sync": dict(self._sync),
                "text": {**self._text, "id": current},
                "job": dict(self._job),
                "failed": [
                    self.library.relative(p) for p in self._failed if self.library.root in p.parents
                ],
                "battery": self._battery,
                "remote": self._remote and dict(self._remote),
                "cleaned": self.settings.get("cleaned"),
                "claude": dict(self._claude),
                "ai": {**self._ai, "id": self.library.relative(thinking) if thinking else None},
                "chats": {folder: list(chat) for folder, chat in self._folder_chats.items()},
                "styles": {
                    **{name: label for name, (label, _) in claude.STYLES.items()},
                    **{f"eigen:{name}": name for name in self.settings.get("styles")},
                },
                "own_styles": self.settings.get("styles"),
                "backup": self.settings.get("backup"),
                "speed": self.settings.get("speed"),
                "words": self.settings.get("words"),
                "language": self.settings.get("language"),
                "quality": self.settings.get("quality"),
                "theme": self.settings.get("theme"),
                "models": downloaded(),
            }

    def set_option(self, name: str, value: str) -> None:
        allowed = {"language": ("nl", "en", "de", "fr", "auto"), "quality": ("max", "best", "fast"),
                   "theme": ("dark", "light", "system"), "speed": ("1", "1.25", "1.5", "2"),
                   "sort_folders": ("az", "za", "new", "old", "own"), "sort_recordings": ("new", "old", "az", "za"),
                   "autolock": ("5", "15", "60", "0")}  # fmt: skip
        if value not in allowed.get(name, ()):
            raise PlaudError("Onbekende instelling.")
        self.settings.set(name, value)

    def set_layout(self, layout: dict) -> None:
        """Breedte van de kolommen en welke zijn ingeklapt."""
        clean = {}
        for name, default in LAYOUT.items():
            value = layout.get(name, default)
            clean[name] = bool(value) if isinstance(default, bool) else max(100, min(700, int(value)))
        self.settings.set("layout", clean)

    def set_order(self, folders: list[str]) -> None:
        """Eigen volgorde van de mappen, na slepen."""
        known = set(self.library.snapshot()["folders"])
        self.settings.set("order", [folder for folder in dict.fromkeys(folders) if folder in known])
        self.settings.set("sort_folders", "own")

    def choose_root(self) -> bool:
        import webview

        if self._job["busy"]:
            raise PlaudError("Wacht tot de huidige taak klaar is.")
        chosen = self.window.create_file_dialog(
            webview.FileDialog.FOLDER, directory=str(self.library.root)
        )
        if not chosen:
            return False
        with self.library.lock:
            self.library.open(Path(chosen[0]))
            self.locked = self.library.vault.active  # bijvoorbeeld een teruggezette back-up
        self.settings.set("root", str(self.library.root))
        self._wake.set()
        return True

    # --- wachtwoord ----------------------------------------------------------------------------

    def prepare_password(self, password: str) -> str:
        """Geeft de herstelcode. Er verandert pas iets als de gebruiker laat zien dat hij die heeft."""
        if self.library.vault.active:
            raise PlaudError("Er is al een wachtwoord.")
        vault.check_new(password)
        self._new_password = (password, vault.new_code(), False)
        return self._new_password[1]

    def prepare_renewal(self, old: str, password: str) -> str:
        """Voor als het wachtwoord gelekt kan zijn: nieuwe sleutel, nieuw wachtwoord en nieuwe herstelcode."""
        vault.check_new(password)
        if old == password:
            raise PlaudError("Kies een ander wachtwoord dan je nu hebt.")
        self._guess(old)
        self._new_password = (password, vault.new_code(), True)
        return self._new_password[1]

    def protect(self, last_part: str) -> None:
        if not self._new_password:
            raise PlaudError("Kies eerst een wachtwoord.")
        password, code, renew = self._new_password
        if vault._code(last_part) != vault._code(code)[-4:]:
            raise PlaudError("Dat zijn niet de laatste vier tekens van de herstelcode. Er is nog niets veranderd.")

        def work() -> str:
            with self.library.lock:
                (self.library.vault.renew if renew else self.library.vault.create)(password, code)
            self._new_password = None
            if renew:
                return self._finish_renewal()
            self.library.convert(True, lambda done: self._job.update(progress=done))
            return "Alles is versleuteld"

        self._start_job("Opnames versleutelen…", work)

    def _guess(self, secret: str, recovery: bool = False) -> bytes:
        """Controleert een wachtwoord; na vijf missers moet je steeds even wachten."""
        with self._guess_lock:
            left = self._wait_until - time.monotonic()
            if left > 0:
                raise PlaudError(f"Te vaak geprobeerd. Wacht nog {int(left) + 1} seconden.")
            master = self.library.vault.check(secret, recovery)
            if not master:
                self._wrong += 1
                if self._wrong >= 5:
                    self._wait_until = time.monotonic() + 30
                raise PlaudError("De herstelcode klopt niet." if recovery else "Het wachtwoord klopt niet.")
            self._wrong = 0
            return master

    def unlock(self, password: str) -> None:
        self._open_vault(password, False)

    def recover(self, code: str, password: str) -> None:
        """Wachtwoord vergeten: met de herstelcode een nieuw wachtwoord kiezen."""
        vault.check_new(password)
        self._open_vault(code, True)
        self.library.vault.set_password(password)

    def _open_vault(self, secret: str, recovery: bool) -> None:
        if not self.library.vault.active:
            return
        master = self._guess(secret, recovery)
        with self.library.lock:
            self.library.vault.use(master)
            self.library._details.clear()
            self.locked = False
        self._wake.set()
        if self.library.vault.renewing and not self._job["busy"]:
            self._start_job("Verder met opnieuw versleutelen…", self._finish_renewal)
            return
        # Wat in Verkenner is toegevoegd, of door een onderbreking nog leesbaar was, alsnog versleutelen.
        if not self._job["busy"] and not self.library.all_sealed():
            self._start_job("Opnames versleutelen…", self._seal_rest)

    def _finish_renewal(self) -> str:
        self.library.renew(lambda done: self._job.update(progress=done))
        return "Alles is opnieuw versleuteld"

    def _seal_rest(self) -> str:
        self.library.convert(True, lambda done: self._job.update(progress=done))
        return "Alles is versleuteld"

    def lock(self) -> None:
        """Het scherm gaat meteen dicht; de sleutel verdwijnt zodra lopend werk is opgeslagen."""
        if not self.library.vault.active or self.locked:
            return
        self.locked = True
        threading.Thread(target=self._forget_key, daemon=True).start()

    def _forget_key(self) -> None:
        while self.locked:
            with self.library.lock:
                if not any(job["busy"] for job in (self._sync, self._text, self._job, self._ai)):
                    if self.locked:
                        self.library.vault.close()
                        self.library._details.clear()
                        self._folder_chats.clear()
                    return
            time.sleep(0.5)

    def change_password(self, old: str, new: str) -> None:
        vault.check_new(new)
        self._guess(old)
        self.library.vault.set_password(new)

    def unprotect(self, password: str) -> None:
        self._guess(password)

        def work() -> str:
            self.library.convert(False, lambda done: self._job.update(progress=done))
            with self.library.lock:  # wat intussen is bijgekomen, en dan pas de sleutel weg
                self.library.convert(False, lambda done: None)
                if not self.library.all_readable():
                    raise PlaudError("Nog niet alles is leesbaar. Probeer het opnieuw.")
                self.library.vault.remove()
            return "Het wachtwoord is uitgezet"

        self._start_job("Opnames weer leesbaar maken…", work)

    def reveal(self, relative: str = "") -> None:
        path = self.library.path(relative)
        if not path.exists():
            raise PlaudError("Dit bestaat niet meer.")
        if sys.platform == "win32":
            # Een pad kan geen aanhalingsteken bevatten, dus dit is veilig samen te stellen.
            subprocess.Popen(f'explorer "{path}"' if path.is_dir() else f'explorer /select,"{path}"')
        else:
            subprocess.Popen(["xdg-open", str(path if path.is_dir() else path.parent)])

    # --- bibliotheek -----------------------------------------------------------------------

    def detail(self, relative):
        with self.library.lock:
            return {**self.library.details(relative), "lines": self.library.lines(relative)}

    def audio(self, relative):
        return base64.b64encode(self.library.audio(relative)).decode()

    def search(self, query):
        return self.library.search(query)

    def move(self, relatives, folder):
        return self.library.move(relatives, folder)

    def rename(self, relative, name):
        return self.library.rename(relative, name)

    def trash(self, relatives):
        self.library.trash(relatives)

    def create_folder(self, parent, name):
        return self.library.create_folder(parent, name)

    def rename_folder(self, relative, name):
        return self._keep_order(relative, self.library.rename_folder(relative, name))

    def move_folder(self, relative, parent):
        return self._keep_order(relative, self.library.move_folder(relative, parent))

    def _keep_order(self, old: str, new: str) -> str:
        order = [
            new + folder[len(old) :] if folder == old or folder.startswith(old + "/") else folder
            for folder in self.settings.get("order")
        ]
        self.settings.set("order", order)
        return new

    def delete_folder(self, relative):
        self.library.delete_folder(relative)

    def set_tags(self, relative, tags):
        names = [" ".join(str(tag).replace(",", " ").split())[:40] for tag in tags]
        self.library.change(relative, lambda d: d.update(tags=list(dict.fromkeys(filter(None, names)))))

    def set_sensitive(self, relative, sensitive):
        self.library.change(relative, lambda d: d.update(sensitive=bool(sensitive)))

    def edit_line(self, relative, index, before, text, speaker=None):
        self.library.edit_line(relative, index, before, text, speaker)

    def rename_speaker(self, relative, old, new):
        self.library.rename_speaker(relative, old, new)

    def transcribe_again(self, relative, speakers=None):
        """speakers: hoeveel mensen er praten, of None om dat zelf te laten bepalen."""
        if speakers is not None and speakers not in range(1, 11):
            raise PlaudError("Kies 1 tot 10 sprekers.")
        self.library.change(relative, lambda d: d.update(count=speakers))
        self.library.drop_transcript(relative)
        self.retry_transcription(relative)

    # --- woordenlijst ------------------------------------------------------------------------

    def remember(self, relative: str, wrong: str, right: str) -> None:
        """Verbetert een woord in dit transcript en in alle volgende."""
        wrong, right = " ".join(wrong.split()), " ".join(right.split())
        if not wrong or not right:
            raise PlaudError("Vul beide woorden in.")
        self.settings.set("words", {**self.settings.get("words"), wrong: right})
        self.library.replace_word(relative, wrong, right)

    def set_words(self, text: str) -> None:
        """Eén per regel: "fout = goed", of alleen een naam die goed herkend moet worden."""
        words = {}
        for line in text.splitlines():
            wrong, _, right = (" ".join(part.split()) for part in line.partition("="))
            if wrong:
                words[wrong] = right or wrong
        self.settings.set("words", words)

    # --- Claude ------------------------------------------------------------------------------

    def check_claude(self) -> dict:
        self._claude = {"checked": True, **self.claude.status()}
        return self._claude

    def install_claude(self) -> None:
        self.claude.install()

    def login_claude(self) -> None:
        self.claude.login()

    def stop_claude(self) -> None:
        self.claude.cancel()

    def _readable(self, relative: str) -> tuple[str, str]:
        text = self.library.transcript(relative)
        if text is None:
            raise PlaudError("Er is nog geen transcript.")
        return relative.removesuffix(".ogg"), text

    def _check_allowed(self, relative: str, allow: bool) -> None:
        """Zonder uitdrukkelijke toestemming voor deze opname gaat er niets naar Claude."""
        details = self.library.details(relative)
        if details["sensitive"]:
            raise PlaudError("Deze opname staat op gevoelig en gaat daarom nooit naar Claude.")
        if not details["allowed"]:
            if not allow:
                raise PlaudError("Geef eerst toestemming om dit transcript naar Claude te sturen.")
            self.library.change(relative, lambda d: d.update(allowed=True))

    def _think(self, kind: str, prompt: str, done, relative: str | None = None, folder: str | None = None) -> None:
        if not self._claude["linked"] and not self.check_claude()["linked"]:
            raise PlaudError("Claude is nog niet gekoppeld. Doe dit bij Instellingen.")
        if not self._ai_lock.acquire(blocking=False):
            raise PlaudError("Claude is nog bezig met de vorige opdracht.")
        self._ai = {"busy": True, "kind": kind, "folder": folder, "text": "", "error": None}
        self.library.thinking = self.library.path(relative) if relative else None

        def work() -> None:
            error = None
            try:
                answer = self.claude.ask(prompt, lambda text: self._ai.update(text=text))
                with self.library.lock:
                    target = self.library.thinking  # kan intussen verplaatst zijn
                    if relative is None:
                        done(None, answer)
                    elif target is not None:
                        done(self.library.relative(target), answer)
            except PlaudError as e:
                error = str(e)
            except Exception:
                log.exception("opdracht aan Claude mislukt")
                error = "De opdracht aan Claude is mislukt. Zie het logboek."
            finally:
                with self.library.lock:
                    self.library.thinking = None
                    self._ai = {"busy": False, "kind": kind, "folder": folder, "text": "", "error": error}
                self._ai_lock.release()

        threading.Thread(target=work, daemon=True).start()

    def summarize(self, relative: str, style: str, own: str = "", allow: bool = False) -> None:
        mine = style.removeprefix("eigen:")
        if style.startswith("eigen:"):
            style, own = "eigen", self.settings.get("styles").get(mine, "")
        if style not in claude.STYLES and style != "eigen" or style == "eigen" and not own.strip():
            raise PlaudError("Kies een soort samenvatting of beschrijf wat je wilt.")
        transcript = self._readable(relative)
        self._check_allowed(relative, allow)
        label = ("Eigen wens" if mine == "eigen" else mine) if style == "eigen" else claude.STYLES[style][0]

        def done(where: str, answer: str) -> None:
            entry = {"id": uuid.uuid4().hex[:8], "style": label, "text": answer, "time": int(time.time())}
            self.library.change(
                where, lambda d: d.update(summaries=[*d["summaries"], entry], chosen=entry["id"])
            )

        prompt = claude.build_prompt([transcript], claude.summary_request(style, own.strip()))
        self._think("summary", prompt, done, relative)

    def write_summary(self, relative: str, summary: str | None, text: str) -> None:
        """Zelf schrijven of verbeteren. Wat Claude schreef blijft als aparte versie bewaard."""
        text = text.strip()
        if not text:
            raise PlaudError("Schrijf eerst iets op.")

        def edit(details: dict) -> None:
            old = next((s for s in details["summaries"] if s["id"] == summary), None)
            if old and old.get("own"):
                old.update(text=text, time=int(time.time()))
                return
            label = f"{old['style']}, aangepast" if old else "Zelf geschreven"
            entry = {"id": uuid.uuid4().hex[:8], "style": label, "text": text, "time": int(time.time()), "own": True}
            details.update(summaries=[*details["summaries"], entry], chosen=entry["id"])

        self.library.change(relative, edit)

    def save_style(self, name: str, request: str) -> str:
        name, request = " ".join(name.split())[:40], request.strip()
        if not name or not request:
            raise PlaudError("Geef de stijl een naam en beschrijf wat je wilt.")
        self.settings.set("styles", {**self.settings.get("styles"), name: request})
        return f"eigen:{name}"

    def delete_style(self, name: str) -> None:
        self.settings.set("styles", {k: v for k, v in self.settings.get("styles").items() if k != name})

    # --- acties ------------------------------------------------------------------------------

    def find_actions(self, relative: str, allow: bool = False) -> None:
        transcript = self._readable(relative)
        recorded = self.library.path(relative).stat().st_mtime
        self._check_allowed(relative, allow)

        def done(where: str, answer: str) -> None:
            def edit(details: dict) -> None:
                known = {a["text"].lower() for a in details["actions"]}
                for action in claude.read_actions(answer):
                    if action["text"].lower() not in known:
                        details["actions"].append({"id": uuid.uuid4().hex[:8], "done": False, **action})

            self.library.change(where, edit)

        self._think("actions", claude.build_prompt([transcript], claude.actions_request(recorded)), done, relative)

    def save_action(self, relative: str, action: dict) -> None:
        """Nieuwe actie, of een bestaande met hetzelfde id wijzigen."""
        new = {name: " ".join(str(action.get(name) or "").split())[:300] for name in ("text", "who", "due")}
        if not new["text"]:
            raise PlaudError("Beschrijf eerst de actie.")
        new["done"] = bool(action.get("done"))

        def edit(details: dict) -> None:
            old = next((a for a in details["actions"] if a["id"] == action.get("id")), None)
            if old:
                old.update(new)
            else:
                details["actions"].append({"id": uuid.uuid4().hex[:8], **new})

        self.library.change(relative, edit)

    def delete_action(self, relative: str, action: str) -> None:
        self.library.change(
            relative, lambda d: d.update(actions=[a for a in d["actions"] if a["id"] != action])
        )

    # --- toevoegen, back-up en Word ------------------------------------------------------------

    def _start_job(self, message: str, work) -> None:
        if not self._job_lock.acquire(blocking=False):
            raise PlaudError("Er loopt nog een andere taak. Wacht tot die klaar is.")
        self._job = {"busy": True, "message": message, "progress": None, "error": None}

        def run() -> None:
            result, error = "", None
            try:
                result = work()
            except PlaudError as e:
                error = str(e)
            except Exception:
                log.exception("taak mislukt: %s", message)
                error = "Dat is niet gelukt. Zie het logboek."
            self._job = {"busy": False, "message": result, "progress": None, "error": error}
            self._job_lock.release()

        threading.Thread(target=run, daemon=True).start()

    def add_files(self, folder: str = "") -> bool:
        import webview

        kinds = ";".join(f"*.{kind}" for kind in files.SOUND)
        chosen = self.window.create_file_dialog(
            webview.FileDialog.OPEN, allow_multiple=True,
            file_types=(f"Geluid en video ({kinds})", "Alle bestanden (*.*)"),
        )  # fmt: skip
        if not chosen:
            return False
        sources = [Path(name) for name in chosen]

        def work() -> str:
            problems = []
            for number, source in enumerate(sources, 1):
                self._job["message"] = f"Bestand {number} van {len(sources)} toevoegen…"
                try:
                    recorded = source.stat().st_mtime
                    made = io.BytesIO()  # niet via de schijf: daar zou het leesbaar achterblijven
                    files.to_ogg(source, made, lambda done: self._job.update(progress=done))
                    self.library.add(made.getvalue(), recorded, clean_name(source.stem), folder or INBOX)
                except (PlaudError, OSError) as e:
                    log.warning("toevoegen mislukt: %r", e)
                    problems.append(str(e) if isinstance(e, PlaudError) else f"“{source.name}” is niet leesbaar.")
                self._wake.set()
            if problems:
                raise PlaudError(f"{len(problems)} van {len(sources)} niet toegevoegd: {problems[0]}")
            return "1 bestand toegevoegd" if len(sources) == 1 else f"{len(sources)} bestanden toegevoegd"

        self._start_job("Bestand toevoegen…", work)
        return True

    def make_backup(self) -> bool:
        import webview

        last = self.settings.get("backup") or {}
        start = last.get("path", "")
        chosen = self.window.create_file_dialog(
            webview.FileDialog.FOLDER, directory=start if start and Path(start).is_dir() else ""
        )
        if not chosen:
            return False

        def work() -> str:
            target, copied, aside = files.backup(
                self.library.root, Path(chosen[0]), lambda done: self._job.update(progress=done)
            )
            self.settings.set("backup", {"path": str(target.parent), "time": int(time.time())})
            if aside:
                return f"Nieuwe back-up klaar. De vorige heet nu “{aside.name}”; wis die als de nieuwe goed is"
            return f"Back-up klaar: {copied} bestanden bijgewerkt" if copied else "Back-up was al helemaal bij"

        self._start_job("Back-up maken…", work)
        return True

    def export_word(self, relative: str, parts: list[str]) -> bool:
        import webview

        recording = next((r for r in self.library.snapshot()["recordings"] if r["id"] == relative), None)
        if recording is None:
            raise PlaudError("Deze opname bestaat niet meer. Is hij verplaatst?")
        details = self.detail(relative)
        summary = next((s["text"] for s in details["summaries"] if s["id"] == details["chosen"]), None)
        content = {
            "summary": summary if "summary" in parts else None,
            "actions": details["actions"] if "actions" in parts else [],
            "lines": (details["lines"] or []) if "transcript" in parts else [],
        }
        if not any(content.values()):
            raise PlaudError("Er is niets om op te slaan. Kies minstens één onderdeel.")
        chosen = self.window.create_file_dialog(
            webview.FileDialog.SAVE, save_filename=f"{recording['name']}.docx", file_types=("Word-document (*.docx)",)
        )
        if not chosen:
            return False
        target = Path(chosen if isinstance(chosen, str) else chosen[0])
        if target.suffix.lower() != ".docx":
            target = target.with_name(target.name + ".docx")
        files.word(target, recording["name"], files.facts(recording), **content)
        if sys.platform == "win32":
            os.startfile(target)  # noqa: S606 - opent het zojuist gemaakte document in Word
        return True

    def choose_summary(self, relative: str, summary: str) -> None:
        if summary not in [s["id"] for s in self.library.details(relative)["summaries"]]:
            raise PlaudError("Deze samenvatting bestaat niet meer.")
        self.library.change(relative, lambda d: d.update(chosen=summary))

    def delete_summary(self, relative: str, summary: str) -> None:
        def edit(details: dict) -> None:
            details["summaries"] = [s for s in details["summaries"] if s["id"] != summary]
            if details["chosen"] == summary:
                details["chosen"] = details["summaries"][-1]["id"] if details["summaries"] else None

        self.library.change(relative, edit)

    def mindmap(self, relative: str, allow: bool = False) -> None:
        transcript = self._readable(relative)
        self._check_allowed(relative, allow)
        self._think(
            "mindmap", claude.build_prompt([transcript], claude.MINDMAP),
            lambda where, answer: self.library.change(where, lambda d: d.update(mindmap=answer)), relative,
        )  # fmt: skip

    def ask(self, relative: str | None, folder: str | None, question: str, allow: bool = False) -> None:
        """Een vraag over één opname, of over alle opnames in een map ("" is alles)."""
        question = question.strip()
        if not question:
            raise PlaudError("Typ eerst een vraag.")

        def turn(answer: str) -> dict:
            return {"question": question, "answer": answer, "time": int(time.time())}

        if relative is not None:
            transcript = self._readable(relative)
            self._check_allowed(relative, allow)
            chat = self.library.details(relative)["chat"]
            self._think(
                "ask", claude.build_prompt([transcript], question, chat),
                lambda where, answer: self.library.change(where, lambda d: d["chat"].append(turn(answer))), relative,
            )  # fmt: skip
            return

        chosen, used, left = [], 0, 0
        for r in self.library.snapshot()["recordings"]:
            if folder and r["folder"] != folder and not r["folder"].startswith(folder + "/"):
                continue
            if not r["transcribed"] or r["sensitive"] or not (r["allowed"] or allow):
                left += 1
                continue
            name, text = self._readable(r["id"])
            if used + len(text) > MAX_TEXT:
                left += 1
                continue
            used += len(text)
            when = time.strftime("%d-%m-%Y %H:%M", time.localtime(r["time"]))
            chosen.append((r["id"], f"{name} ({when})", text))
        if not chosen:
            raise PlaudError("Er zijn hier geen transcripten die naar Claude mogen.")
        for recording, _, _ in chosen:
            self._check_allowed(recording, allow)
        request = f"{question}\n\nNoem bij elk punt uit welk transcript het komt."
        chat = self._folder_chats.setdefault(folder or "", [])
        prompt = claude.build_prompt([(name, text) for _, name, text in chosen], request, chat)

        def done(_, answer: str) -> None:
            note = f"{len(chosen)} gebruikt" + (f", {left} niet meegenomen" if left else "")
            chat.append({**turn(answer), "note": note})

        self._think("ask", prompt, done, folder=folder or "")

    def clear_chat(self, relative: str | None, folder: str | None = None) -> None:
        if relative is not None:
            self.library.change(relative, lambda d: d.update(chat=[]))
        else:
            self._folder_chats.pop(folder or "", None)

    # --- koppelen --------------------------------------------------------------------------

    def link(self) -> None:
        """Opent de inlogpagina van Plaud en wacht tot de gebruiker is ingelogd."""
        import webview

        if not self._link_lock.acquire(blocking=False):
            raise PlaudError("Het inlogvenster staat al open.")
        try:
            allow_popups()
            window = webview.create_window("Inloggen bij Plaud", LOGIN_URL, width=960, height=760)
            closed = threading.Event()
            window.events.closed += closed.set
            token = None
            while not token and not closed.wait(1.5):
                token = login_cookie(window)
            if not token:
                return
            window.clear_cookies()
            window.destroy()
            self.link_with_code(token)
        finally:
            self._link_lock.release()

    def link_with_code(self, code: str) -> None:
        account = Account(code)
        serials = account.serials()
        if not serials:
            from . import bluetooth

            serials = [asyncio.run(bluetooth.find(None))[1]]
        keys = account.keys_for(serials)
        storage.save_keys(keys)
        self.keys = keys
        self.sync()

    def save_key_copy(self, password: str) -> bool:
        """Bewaart de sleutels van de recorder in een bestand, zodat opnieuw koppelen kan zonder Plaud."""
        import webview

        if not self.keys:
            raise PlaudError("Koppel eerst je recorder.")
        data = storage.pack_keys(self.keys, self.settings.get("fetched"), password)
        chosen = self.window.create_file_dialog(
            webview.FileDialog.SAVE, save_filename="naslag-sleutels.json", file_types=("Sleutelbestand (*.json)",)
        )
        if not chosen:
            return False
        target = Path(chosen if isinstance(chosen, str) else chosen[0])
        try:
            storage.write_atomic(target, data)
        except OSError as e:
            raise PlaudError("Opslaan lukt niet. Zit de USB-stick er nog in?") from e
        return True

    def choose_key_copy(self) -> bool:
        import webview

        chosen = self.window.create_file_dialog(
            webview.FileDialog.OPEN, file_types=("Sleutelbestand (*.json)", "Alle bestanden (*.*)")
        )
        if not chosen:
            return False
        try:
            with open(chosen[0], "rb") as file:
                self._key_copy = file.read(1_000_000)
        except OSError as e:
            raise PlaudError("Dit bestand is niet te lezen.") from e
        return True

    def open_key_copy(self, password: str) -> None:
        if self.keys:
            raise PlaudError("Er is al een recorder gekoppeld.")
        if not self._key_copy:
            raise PlaudError("Kies eerst het sleutelbestand.")
        keys, fetched = storage.unpack_keys(self._key_copy, password)
        self.settings.merge_fetched(fetched)
        storage.save_keys(keys)
        self.keys, self._key_copy = keys, None

    def unlink(self) -> None:
        (storage.app_dir() / "keys.bin").unlink(missing_ok=True)
        self.keys = self._remote = None

    # --- ophalen ---------------------------------------------------------------------------

    def sync(self, allow_new_key: bool = False) -> None:
        async def work() -> str:
            count = await self._fetch_with_retries(allow_new_key)
            what = {0: "Geen nieuwe opnames", 1: "1 nieuwe opname"}.get(count, f"{count} nieuwe opnames")
            stamp = time.strftime("%H:%M")
            return f"{what} opgehaald om {stamp}" if count else f"{what} ({stamp})"

        self._remote = None  # de lijst van de recorder is daarna niet meer actueel
        self._talk(work)

    def _talk(self, work, message: str = SEARCHING) -> None:
        """Eén gesprek tegelijk met de recorder, op de achtergrond."""
        if not self.keys:
            raise PlaudError("Koppel eerst je recorder.")
        if self._sync_lock.acquire(blocking=False):
            self._sync.update(busy=True, message=message, progress=None, error=None, needs_key=False)
            threading.Thread(target=self._talk_thread, args=(work,), daemon=True).start()

    def _talk_thread(self, work) -> None:
        try:
            self._sync["message"] = asyncio.run(work())
        except NeedsKeyError:
            self._sync.update(message="", needs_key=True)
        except PlaudError as e:
            self._sync.update(message="", error=str(e))
        except Exception:
            log.exception("gesprek met de recorder mislukt")
            self._sync.update(
                message="",
                error="De verbinding met de recorder lukt niet. Houd hem dichterbij en probeer opnieuw; "
                "een half opgehaalde opname gaat verder waar hij was.",
            )
        finally:
            self._sync.update(busy=False, progress=None)
            self._sync_lock.release()
            self._wake.set()

    async def _fetch_with_retries(self, allow_new_key: bool) -> int:
        fetched: list[int] = []

        async def work(recorder, serial: str) -> None:
            await self.fetch_from(recorder, serial, load_private_key(self.keys["private_key"]), fetched)

        await self._connected(work, allow_new_key)
        return len(fetched)

    async def _connected(self, work, allow_new_key: bool = False) -> None:
        """Verbindt en doet het werk; bij een storing opnieuw, dus het werk moet herhaald kunnen worden."""
        from . import bluetooth

        for attempt in range(3):
            try:
                keys = self.keys
                device, serial = await bluetooth.find(set(keys["signatures"]))
                self._sync["message"] = "Verbinden…"
                async with bluetooth.connect(device, serial) as recorder:
                    await recorder.unlock(
                        keys["signatures"][serial], keys["private_key"], keys["public_key"], keys["token"],
                        allow_new_key,
                    )  # fmt: skip
                    return await work(recorder, serial)
            except PlaudError:
                raise
            except Exception as e:  # Bluetooth-storing: opnieuw verbinden en verdergaan
                log.warning("poging %s mislukt: %r", attempt + 1, e)
                if attempt == 2:
                    raise
                self._sync.update(message="Verbinding viel weg, opnieuw proberen…", progress=None)
                await asyncio.sleep(2)

    # --- recorder bekijken en opruimen -----------------------------------------------------

    def look_at_recorder(self) -> None:
        """Vraagt de recorder zelf wat erop staat en hoeveel ruimte er vrij is."""

        async def work() -> str:
            await self._connected(self._look)
            return self._remains()

        self._remote = None
        self._talk(work)

    def _remains(self) -> str:
        count = len(self._remote["files"])
        what = "De recorder is leeg" if not count else f"Op de recorder: {count} opname{'s' if count > 1 else ''}"
        return f"{what} ({time.strftime('%H:%M')})"

    async def _facts(self, recorder) -> dict:
        """Vrije ruimte, en of de recorder zelf opnames verstuurt of wist. Leest alleen."""
        facts = {"time": time.time(), "free": None, "total": None, "upload": None, "erase": None}
        try:
            if space := await recorder.storage():
                facts["free"], facts["total"] = space
            facts["upload"] = await recorder.setting(SETTING_UPLOAD)
            facts["erase"] = await recorder.setting(SETTING_ERASE)
        except asyncio.TimeoutError:
            log.info("recorder geeft niet alle gegevens: %s", facts)
        self.settings.set("recorder", facts)
        return facts

    async def _files(self, recorder) -> list:
        found = await recorder.files()
        scenes = {str(f.session_id): f.scene for f in found if f.scene is not None}
        if scenes.items() - self.settings.get("scenes").items():
            self.settings.set("scenes", {**self.settings.get("scenes"), **scenes})
        return found

    def stop_upload(self) -> None:
        """Zet op de recorder uit dat hij zelf opnames naar Plaud stuurt."""

        async def work() -> str:
            async def switch(recorder, serial: str) -> None:
                await recorder.setting(SETTING_UPLOAD, 0)
                await self._facts(recorder)  # opnieuw uitlezen: dat is het bewijs

            await self._connected(switch)
            if self.settings.get("recorder")["upload"] != 0:
                raise PlaudError("De recorder heeft het versturen niet uitgezet. Zet het uit in de Plaud-app.")
            return "De recorder stuurt zelf niets meer naar Plaud"

        self._talk(work)

    # --- telefoongesprekken herkennen --------------------------------------------------------

    def _scene(self, started: float) -> int | None:
        scenes = self.settings.get("scenes")
        return next((scenes[key] for d in (0, 1, -1, 2, -2) if (key := str(round(started) + d)) in scenes), None)

    def _mark_call(self, relative: str) -> None:
        self.library.change(relative, lambda d: d["tags"].append(CALL) if CALL not in d["tags"] else None)

    def learn_calls(self, relative: str) -> int:
        """Deze opname is een telefoongesprek: opnames met dezelfde code krijgen voortaan hetzelfde label."""
        recordings = self.library.snapshot()["recordings"]
        codes = {r["id"]: self._scene(r["time"]) for r in recordings}
        code = codes.get(relative)
        if code is None:
            raise PlaudError("Van deze opname is de code niet bekend. Synchroniseer eerst.")
        if all(other in (None, code) for other in codes.values()):
            raise PlaudError("Alle opnames hebben dezelfde code. Maak eerst ook een gewone opname.")
        self.settings.set("call_scene", code)
        same = [r["id"] for r in recordings if codes[r["id"]] == code and CALL not in r["tags"]]
        for other in same:
            self._mark_call(other)
        return len(same)

    def forget_calls(self) -> None:
        self.settings.set("call_scene", None)

    async def _look(self, recorder, serial: str) -> None:
        self._sync["message"] = "Kijken wat er op de recorder staat…"
        facts = await self._facts(recorder)
        active = await recorder.active_recording()
        remote, here = [], self.library.snapshot()["recordings"]
        for file in sorted(await self._files(recorder), key=lambda f: f.session_id, reverse=True):
            copies = self.library.copies(file.session_id, here)
            fetched = self.settings.is_fetched(serial, file.session_id)
            status = "busy" if file.session_id == active else "new" if not fetched else "pc" if copies else "gone"
            name = self.library.relative(copies[0]) if copies and status == "pc" else None
            remote.append({"id": file.session_id, "size": file.size, "status": status, "name": name})
        self._remote = {
            "time": time.time(), "files": remote, "removed": None, "serial": serial,
            "free": facts["free"], "total": facts["total"],
        }  # fmt: skip

    def clean_recorder(self, ids: list[int], gone: list[int]) -> None:
        """Wist gekozen opnames van de recorder. `gone`: opnames die de gebruiker zelf al van de pc verwijderde."""
        if self._sync["busy"] or not self._remote:
            raise PlaudError("Kijk eerst opnieuw wat er op de recorder staat.")
        before = self._remote
        known = {f["id"]: f for f in before["files"]}
        chosen = [*dict.fromkeys(ids), *dict.fromkeys(gone)]
        if not chosen:
            raise PlaudError("Kies eerst welke opnames weg mogen.")
        if any(i not in known or known[i]["status"] != "pc" for i in ids) or any(
            i not in known or known[i]["status"] != "gone" for i in gone
        ):
            raise PlaudError("Deze opname kan niet worden gewist. Kijk opnieuw wat er op de recorder staat.")
        if not self.settings.get("cleaned") and len(chosen) > 1:
            raise PlaudError("Wis de eerste keer één opname, als proef. Gaat dat goed, dan kun je er meer kiezen.")

        async def work() -> str:
            safe: dict[int, Path | None] = dict.fromkeys(gone)
            for number, i in enumerate(ids, 1):
                self._sync.update(message="Controleren of alles compleet op deze pc staat…", progress=number / len(ids))
                copy = next((c for c in self.library.copies(i) if self.library.is_complete(c, known[i]["size"])), None)
                if copy:
                    safe[i] = copy
            skipped = len(chosen) - len(safe)
            if not safe:
                raise PlaudError("Niets gewist: deze opnames staan niet compleet op deze pc.")
            self._sync.update(message=SEARCHING, progress=None)

            async def remove(recorder, serial: str) -> None:
                if serial != before["serial"]:
                    raise PlaudError("Dit is een andere recorder. Er is niets gewist.")
                active = await recorder.active_recording()
                for file in await recorder.files():
                    i = file.session_id
                    if i not in safe or i == active or file.size != known[i]["size"]:
                        continue
                    if safe[i] and not safe[i].exists():
                        continue  # intussen verplaatst of verwijderd
                    self._sync["message"] = "Wissen van de recorder…"
                    await recorder.delete(i)
                await self._look(recorder, serial)

            self._remote = None
            await self._connected(remove)
            left = {f["id"] for f in self._remote["files"]}
            removed = sum(i not in left for i in chosen)
            self._remote["removed"] = removed
            self._remote["freed"] = (
                self._remote["free"] - before["free"]
                if self._remote["free"] is not None and before["free"] is not None
                else None
            )
            if removed:
                self.settings.set("cleaned", True)
            if stayed := len(chosen) - removed:
                why = "niet compleet op deze pc" if stayed == skipped else "de recorder heeft ze niet gewist"
                raise PlaudError(f"{removed} gewist, {stayed} niet: {why}. {self._remains()}")
            return f"{removed} gewist. {self._remains()}"

        self._talk(work, "Controleren of alles compleet op deze pc staat…")

    async def fetch_from(self, recorder, serial: str, private_key, fetched: list[int]) -> None:
        for step in (recorder.sync_clock, recorder.battery):
            try:
                self._battery = await step() or self._battery
            except asyncio.TimeoutError:
                log.info("geen antwoord op %s", step.__name__)
        await self._facts(recorder)
        active = await recorder.active_recording()
        files = [
            f
            for f in await self._files(recorder)
            if f.size and f.session_id != active and not self.settings.is_fetched(serial, f.session_id)
        ]
        parts = storage.app_dir() / "parts"
        parts.mkdir(exist_ok=True)
        problems = []
        for number, file in enumerate(sorted(files, key=lambda f: f.session_id), 1):
            label = f"Opname {number} van {len(files)} ophalen…"
            self._sync.update(message=label, progress=0)
            part = parts / f"{serial}-{file.session_id}-{file.size}.part"
            await recorder.download(
                file, part, lambda done, size=file.size: self._sync.update(progress=done / size)
            )
            try:
                audio = decrypt_recording(part.read_bytes(), private_key)
            except PlaudError as e:
                log.warning("opname %s: %s", file.session_id, e)
                problems.append(str(e))
                part.unlink()
                continue
            path = self.library.add(audio, file.session_id)
            self.settings.mark_fetched(serial, file.session_id)
            if file.scene is not None and file.scene == self.settings.get("call_scene"):
                self._mark_call(self.library.relative(path))
            part.unlink()
            fetched.append(file.session_id)
            self._wake.set()
        if problems:
            raise PlaudError(
                f"{len(problems)} opname(s) overgeslagen: {problems[0]} Ze staan nog op de recorder."
            )

    # --- transcriberen ---------------------------------------------------------------------

    def retry_transcription(self, relative: str) -> None:
        self._failed.discard(self.library.path(relative))
        self._text["error"] = None
        self._wake.set()

    def _transcribe_forever(self) -> None:
        while True:
            self._wake.wait()
            self._wake.clear()
            while self.transcribe_next():
                pass

    def transcribe_next(self) -> bool:
        with self.library.lock:
            try:
                path = None if self.locked else self.library.pending(self._failed)
            except OSError:
                path = None
            self.library.transcribing = path
            if path is None:
                return False
            self._text.update(busy=True, message="Transcriberen…", progress=None, error=None)

        def status(message: str, progress: float | None) -> None:
            self._text.update(message=message, progress=progress)

        try:
            with self.library.lock:
                count = self.library.details(self.library.relative(path))["count"]
                audio = io.BytesIO(self.library.read(path))
            words = self.settings.get("words")
            lines = self.transcriber.transcribe(
                audio, self.settings.get("language"), self.settings.get("quality"), status,
                vaktermen.hints(words), count,
            )  # fmt: skip
            for line in lines:
                line["text"] = replace_words(line["text"], words)
            self.library.finish_transcript(lines)
        except Exception as e:
            log.exception("transcriberen mislukt")
            with self.library.lock:
                self._failed.add(self.library.transcribing or path)
                self.library.transcribing = None
            self._text["error"] = str(e) if isinstance(e, PlaudError) else "Transcriberen is mislukt."
        finally:
            self._text.update(busy=False, message="", progress=None)
        return True


def allow_popups() -> None:
    """Laat inloggen via Apple of Google een eigen venstertje openen.

    pywebview laadt zo'n venstertje in het inlogvenster zelf. Dan is de pagina van Plaud weg en kan
    Apple niets terugmelden. Zonder ingreep opent Windows zelf een venstertje dat wel terug kan praten.
    """
    if sys.platform == "win32":
        from webview.platforms.edgechromium import EdgeChrome

        EdgeChrome.on_new_window_request = lambda self, sender, args: None


def login_cookie(window) -> str | None:
    """De inlogcode uit het Plaud-venster, zodra de site die na het inloggen heeft gezet."""
    try:
        for cookie in window.get_cookies() or []:
            if LOGIN_COOKIE in cookie and cookie[LOGIN_COOKIE].value:
                return cookie[LOGIN_COOKIE].value
    except Exception as e:  # de pagina laadt nog, of het venster gaat net dicht
        log.debug("cookies nog niet leesbaar: %r", e)
    return None
