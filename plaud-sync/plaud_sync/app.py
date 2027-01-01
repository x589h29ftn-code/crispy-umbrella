"""Verbindt de onderdelen en beantwoordt de vragen van de interface."""

from __future__ import annotations

import asyncio
import base64
import logging
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import storage
from .account import LOGIN_COOKIE, LOGIN_URL, Account
from .library import Library
from .protocol import PlaudError, decrypt_recording, load_private_key
from .recorder import NeedsKeyError
from .transcribe import Transcriber

log = logging.getLogger(__name__)

CLOUD_FOLDERS = ("onedrive", "dropbox", "google drive", "googledrive", "icloud")


class App:
    ACTIONS = {
        "state", "sync", "link", "link_with_code", "unlink", "transcript", "audio", "search",
        "move", "rename", "trash", "create_folder", "rename_folder", "delete_folder",
        "reveal", "choose_root", "set_option", "retry_transcription",
    }  # fmt: skip

    def __init__(self) -> None:
        self.window = None
        self.settings = storage.Settings()
        try:
            self.library = Library(self.settings.root)
        except PlaudError:  # bijvoorbeeld een losgekoppelde schijf
            self.settings.set("root", None)
            self.library = Library(self.settings.root)
        self.keys = storage.load_keys()
        self.transcriber = Transcriber()
        self._sync_lock = threading.Lock()
        self._link_lock = threading.Lock()
        self._wake = threading.Event()
        self._failed: set[Path] = set()
        self._sync = {"busy": False, "message": "", "progress": None, "error": None, "needs_key": False}
        self._text = {"busy": False, "message": "", "progress": None, "error": None, "id": None}
        self._battery: int | None = None

    def start(self) -> None:
        threading.Thread(target=self._transcribe_forever, daemon=True).start()
        self._wake.set()

    def call(self, action: str, args: list | None = None) -> dict:
        """Enige ingang voor de interface; geeft fouten als leesbare tekst terug."""
        try:
            if action not in self.ACTIONS:
                raise PlaudError("Onbekende actie.")
            return {"value": getattr(self, action)(*(args or []))}
        except PlaudError as e:
            return {"error": str(e)}
        except Exception:
            log.exception("actie %s mislukt", action)
            return {"error": "Er ging iets mis. Zie het logboek in de programmamap."}

    # --- toestand en instellingen ----------------------------------------------------------

    def state(self) -> dict:
        with self.library.lock:
            active = self.library.transcribing
            current = self.library.relative(active) if active else None
            return {
                **self.library.snapshot(),
                "linked": bool(self.keys),
                "root": str(self.library.root),
                "cloud": any(c in str(self.library.root).lower() for c in CLOUD_FOLDERS),
                "sync": dict(self._sync),
                "text": {**self._text, "id": current},
                "failed": [
                    self.library.relative(p) for p in self._failed if self.library.root in p.parents
                ],
                "battery": self._battery,
                "language": self.settings.get("language"),
                "quality": self.settings.get("quality"),
            }

    def set_option(self, name: str, value: str) -> None:
        allowed = {"language": ("nl", "en", "de", "fr", "auto"), "quality": ("best", "fast")}
        if value not in allowed.get(name, ()):
            raise PlaudError("Onbekende instelling.")
        self.settings.set(name, value)

    def choose_root(self) -> bool:
        import webview

        chosen = self.window.create_file_dialog(
            webview.FileDialog.FOLDER, directory=str(self.library.root)
        )
        if not chosen:
            return False
        self.library.open(Path(chosen[0]))
        self.settings.set("root", str(self.library.root))
        self._wake.set()
        return True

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

    def transcript(self, relative):
        return self.library.transcript(relative)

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
        return self.library.rename_folder(relative, name)

    def delete_folder(self, relative):
        self.library.delete_folder(relative)

    # --- koppelen --------------------------------------------------------------------------

    def link(self) -> None:
        """Opent de inlogpagina van Plaud en wacht tot de gebruiker is ingelogd."""
        import webview

        if not self._link_lock.acquire(blocking=False):
            raise PlaudError("Het inlogvenster staat al open.")
        try:
            webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = False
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

    def unlink(self) -> None:
        (storage.app_dir() / "keys.bin").unlink(missing_ok=True)
        self.keys = None

    # --- ophalen ---------------------------------------------------------------------------

    def sync(self, allow_new_key: bool = False) -> None:
        if not self.keys:
            raise PlaudError("Koppel eerst je recorder.")
        if self._sync_lock.acquire(blocking=False):
            self._sync.update(
                busy=True, message="Recorder zoeken…", progress=None, error=None, needs_key=False
            )
            threading.Thread(target=self._sync_thread, args=(allow_new_key,), daemon=True).start()

    def _sync_thread(self, allow_new_key: bool) -> None:
        try:
            count = asyncio.run(self._fetch_with_retries(allow_new_key))
            stamp = time.strftime("%H:%M")
            what = {0: "Geen nieuwe opnames", 1: "1 nieuwe opname"}.get(count, f"{count} nieuwe opnames")
            self._sync["message"] = f"{what} opgehaald om {stamp}" if count else f"{what} ({stamp})"
        except NeedsKeyError:
            self._sync.update(message="", needs_key=True)
        except PlaudError as e:
            self._sync.update(message="", error=str(e))
        except Exception:
            log.exception("ophalen mislukt")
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
        for attempt in range(3):
            try:
                await self._fetch(allow_new_key, fetched)
                return len(fetched)
            except PlaudError:
                raise
            except Exception as e:  # Bluetooth-storing: opnieuw verbinden en verdergaan
                log.warning("poging %s mislukt: %r", attempt + 1, e)
                if attempt == 2:
                    raise
                self._sync.update(message="Verbinding viel weg, opnieuw proberen…", progress=None)
                await asyncio.sleep(2)
        return len(fetched)

    async def _fetch(self, allow_new_key: bool, fetched: list[int]) -> None:
        from . import bluetooth

        keys = self.keys
        private_key = load_private_key(keys["private_key"])
        device, serial = await bluetooth.find(set(keys["signatures"]))
        self._sync["message"] = "Verbinden…"
        async with bluetooth.connect(device) as recorder:
            await recorder.unlock(
                keys["signatures"][serial], keys["private_key"], keys["public_key"], keys["token"],
                allow_new_key,
            )  # fmt: skip
            await self.fetch_from(recorder, serial, private_key, fetched)

    async def fetch_from(self, recorder, serial: str, private_key, fetched: list[int]) -> None:
        for step in (recorder.sync_clock, recorder.battery):
            try:
                self._battery = await step() or self._battery
            except asyncio.TimeoutError:
                log.info("geen antwoord op %s", step.__name__)
        active = await recorder.active_recording()
        files = [
            f
            for f in await recorder.files()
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
            self.library.add(audio, file.session_id)
            self.settings.mark_fetched(serial, file.session_id)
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
                path = self.library.pending(self._failed)
            except OSError:
                path = None
            self.library.transcribing = path
        if path is None:
            return False

        def status(message: str, progress: float | None) -> None:
            self._text.update(message=message, progress=progress)

        self._text.update(busy=True, message="Transcriberen…", progress=None, error=None)
        try:
            text = self.transcriber.transcribe(
                path, self.settings.get("language"), self.settings.get("quality"), status
            )
            self.library.finish_transcript(text)
        except Exception as e:
            log.exception("transcriberen mislukt")
            with self.library.lock:
                self._failed.add(self.library.transcribing or path)
                self.library.transcribing = None
            self._text["error"] = str(e) if isinstance(e, PlaudError) else "Transcriberen is mislukt."
        finally:
            self._text.update(busy=False, message="", progress=None)
        return True


def login_cookie(window) -> str | None:
    """De inlogcode uit het Plaud-venster, zodra de site die na het inloggen heeft gezet."""
    try:
        for cookie in window.get_cookies() or []:
            if LOGIN_COOKIE in cookie and cookie[LOGIN_COOKIE].value:
                return cookie[LOGIN_COOKIE].value
    except Exception as e:  # de pagina laadt nog, of het venster gaat net dicht
        log.debug("cookies nog niet leesbaar: %r", e)
    return None
