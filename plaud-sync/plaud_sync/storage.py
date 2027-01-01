"""Instellingen en sleutels in de eigen gebruikersmap. Op Windows versleuteld met DPAPI."""

from __future__ import annotations

import json
import os
import sys
import threading
from pathlib import Path

from .protocol import PlaudError, load_private_key


def app_dir() -> Path:
    base = os.environ.get("PLAUD_SYNC_HOME")
    if base:
        path = Path(base)
    elif sys.platform == "win32":
        # LOCALAPPDATA wordt niet meegenomen door OneDrive of een zwervend profiel.
        path = Path(os.environ["LOCALAPPDATA"]) / "PlaudSync"
    else:
        path = Path.home() / ".plaud-sync"
    path.mkdir(parents=True, exist_ok=True)
    return path


def write_atomic(path: Path, data: bytes) -> None:
    temp = path.with_name(path.name + ".tmp")
    with open(temp, "wb", opener=lambda p, flags: os.open(p, flags, 0o600)) as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(temp, path)


def _dpapi(data: bytes, protect: bool) -> bytes:
    import ctypes
    from ctypes import wintypes

    class Blob(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_char))]

    source = Blob(len(data), ctypes.cast(ctypes.create_string_buffer(data, len(data)), ctypes.POINTER(ctypes.c_char)))
    target = Blob()
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32")
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    function = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    function.argtypes = [
        ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
        ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(Blob),
    ]  # fmt: skip
    if not function(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(target)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return ctypes.string_at(target.data, target.size)
    finally:
        kernel32.LocalFree(target.data)


def save_keys(keys: dict) -> None:
    data = json.dumps(keys).encode()
    write_atomic(app_dir() / "keys.bin", _dpapi(data, True) if sys.platform == "win32" else data)


def load_keys() -> dict | None:
    try:
        data = (app_dir() / "keys.bin").read_bytes()
        return json.loads(_dpapi(data, False) if sys.platform == "win32" else data)
    except (OSError, ValueError):
        return None


def pack_keys(keys: dict, fetched: dict, password: str) -> bytes:
    """Reservekopie van de sleutels, met een eigen wachtwoord, voor een andere of opnieuw geïnstalleerde pc."""
    from . import vault

    vault.check_new(password)
    content = json.dumps({"keys": keys, "fetched": fetched}).encode()
    return json.dumps({"naslag": "sleutels", "slot": vault._wrap(password, content)}, indent=1).encode()


def unpack_keys(data: bytes, password: str) -> tuple[dict, dict]:
    from . import vault

    wrong = PlaudError("Dit is geen goed sleutelbestand van Naslag.")
    try:
        outer = json.loads(data)
        if outer["naslag"] != "sleutels":
            raise wrong
        content = vault._unwrap(password, outer["slot"])
    except (PlaudError, ValueError, KeyError, TypeError) as e:
        raise wrong from e
    if content is None:
        raise PlaudError("Het wachtwoord van het sleutelbestand klopt niet.")
    try:
        content = json.loads(content)
        keys = {name: content["keys"][name] for name in ("token", "signatures", "private_key", "public_key")}
        load_private_key(keys["private_key"])
        return keys, {str(serial): [int(n) for n in ids] for serial, ids in content["fetched"].items()}
    except (ValueError, KeyError, TypeError, AttributeError) as e:
        raise wrong from e


class Settings:
    """Kleine JSON-opslag: gekozen map, taal, en welke opnames al zijn opgehaald."""

    DEFAULTS = {"root": None, "language": "nl", "quality": "best", "theme": "dark", "words": {},
                "starter": False, "styles": {}, "speed": "1", "autolock": "15", "layout": {},
                "sort_folders": "az", "sort_recordings": "new", "order": [], "backup": None, "cleaned": False,
                "recorder": None, "scenes": {}, "call_scene": None, "fetched": {}}  # fmt: skip

    def __init__(self) -> None:
        self._path = app_dir() / "settings.json"
        self._lock = threading.Lock()
        try:
            stored = json.loads(self._path.read_text("utf-8"))
        except (OSError, ValueError):
            stored = {}
        self._data = {**self.DEFAULTS, "fetched": {}, **stored}

    def get(self, name: str):
        return self._data[name]

    def set(self, name: str, value) -> None:
        with self._lock:
            self._data[name] = value
            self._save()

    @property
    def root(self) -> Path:
        # Bewust niet "Documenten": die map staat vaak in OneDrive en gaat dan alsnog naar een cloud.
        return Path(self._data["root"] or Path.home() / "Plaud opnames")

    def is_fetched(self, serial: str, session_id: int) -> bool:
        return session_id in self._data["fetched"].get(serial, [])

    def mark_fetched(self, serial: str, session_id: int) -> None:
        with self._lock:
            self._data["fetched"].setdefault(serial, []).append(session_id)
            self._save()

    def merge_fetched(self, fetched: dict) -> None:
        with self._lock:
            for serial, ids in fetched.items():
                self._data["fetched"][serial] = sorted({*self._data["fetched"].get(serial, []), *ids})
            self._save()

    def _save(self) -> None:
        write_atomic(self._path, json.dumps(self._data, indent=1).encode())
