"""Versleutelt de opnames met een wachtwoord.

Elk bestand krijgt AES-256-GCM met één willekeurige hoofdsleutel. Die sleutel staat zelf twee keer
versleuteld in `syncer-kluis.json` in de opnamemap: met het wachtwoord en met de herstelcode. Zonder een
van die twee zijn de bestanden niet te lezen, ook niet door de makers van dit programma.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import struct
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

from .protocol import PlaudError
from .storage import app_dir, write_atomic

NAME = "syncer-kluis.json"
MAGIC = b"SYNCER1\0"
HEAD = len(MAGIC) + 8  # herkenning + duur in seconden, zodat een lijst niet alles hoeft te ontsleutelen
MIN_LENGTH = 8
COST = 2**17  # ongeveer een halve seconde en 128 MB per poging: raden gaat zo heel langzaam


class Locked(PlaudError):
    pass


def is_sealed(data: bytes) -> bool:
    return data.startswith(MAGIC)


def sealed_duration(head: bytes) -> float | None:
    seconds = struct.unpack_from("<d", head, len(MAGIC))[0]
    return seconds if seconds >= 0 else None


def _wrap(secret: str, master: bytes) -> dict:
    salt, nonce = os.urandom(16), os.urandom(12)
    box = AESGCM(Scrypt(salt, 32, COST, 8, 1).derive(secret.encode())).encrypt(nonce, master, MAGIC)
    return {"n": COST, "salt": salt.hex(), "nonce": nonce.hex(), "box": box.hex()}


def _unwrap(secret: str, slot: dict) -> bytes | None:
    try:
        if not 2 <= slot["n"] <= 2**20:
            raise ValueError("onbekende instelling")
        key = Scrypt(bytes.fromhex(slot["salt"]), 32, slot["n"], 8, 1).derive(secret.encode())
        return AESGCM(key).decrypt(bytes.fromhex(slot["nonce"]), bytes.fromhex(slot["box"]), MAGIC)
    except InvalidTag:
        return None
    except (KeyError, TypeError, ValueError) as e:
        raise PlaudError(f"Het bestand {NAME} is beschadigd. Zet het terug uit je back-up.") from e


def _code(text: str) -> str:
    """Herstelcode zoals ingetypt: streepjes, spaties en kleine letters maken niet uit."""
    return "".join(c for c in text.upper() if c.isalnum()).translate(str.maketrans("018", "OIB"))


def new_code() -> str:
    code = base64.b32encode(os.urandom(15)).decode()
    return "-".join(code[i : i + 4] for i in range(0, len(code), 4))


def check_new(password: str) -> None:
    if len(password) < MIN_LENGTH:
        raise PlaudError(f"Kies minstens {MIN_LENGTH} tekens.")
    if len(set(password)) < 4 or password in "01234567890123456789" or password in "98765432109876543210":
        raise PlaudError("Dit is te makkelijk te raden. Kies iets anders.")


class Vault:
    def __init__(self, root: Path):
        self.file = root / NAME
        # Een tweede exemplaar, voor als iemand het bestand in de opnamemap per ongeluk weggooit.
        self.copy = app_dir() / f"kluis-{hashlib.sha256(str(root).encode()).hexdigest()[:12]}.json"
        self._slots: dict | None = None
        self._key: AESGCM | None = None
        self._master: bytes | None = None
        for place in (self.file, self.copy):
            try:
                found = json.loads(place.read_text("utf-8"))
                found["password"], found["recovery"]
            except FileNotFoundError:
                continue
            except (OSError, ValueError, KeyError, TypeError):
                # Nooit doen alsof er geen wachtwoord is.
                self._slots = self._slots or {"password": {}, "recovery": {}}
                continue
            self._slots = found
            if place == self.copy:
                write_atomic(self.file, json.dumps(found).encode())
            break

    @property
    def active(self) -> bool:
        return self._slots is not None

    @property
    def opened(self) -> bool:
        return self._key is not None

    def create(self, password: str, code: str) -> None:
        if self.active:
            raise PlaudError("Er is al een wachtwoord.")
        check_new(password)
        master = AESGCM.generate_key(256)
        self._store({"version": 1, "password": _wrap(password, master), "recovery": _wrap(_code(code), master)})
        self.use(master)

    def _store(self, slots: dict) -> None:
        data = json.dumps(slots).encode()
        write_atomic(self.copy, data)
        write_atomic(self.file, data)
        self._slots = slots

    def use(self, master: bytes) -> None:
        self._master, self._key = master, AESGCM(master)

    def check(self, secret: str, recovery: bool = False) -> bytes | None:
        """De hoofdsleutel als het wachtwoord (of de herstelcode) klopt."""
        return _unwrap(_code(secret) if recovery else secret, self._slots["recovery" if recovery else "password"])

    def set_password(self, password: str) -> None:
        check_new(password)
        self._store({**self._slots, "password": _wrap(password, self._master)})

    def close(self) -> None:
        self._key = self._master = None

    def remove(self) -> None:
        """Pas aanroepen als alle bestanden weer gewoon leesbaar zijn."""
        self.file.unlink(missing_ok=True)
        self.copy.unlink(missing_ok=True)
        self._slots = None
        self.close()

    def seal(self, data: bytes, duration: float | None = None) -> bytes:
        """Versleutelt als er een wachtwoord is ingesteld; anders blijft de inhoud zoals hij is."""
        if not self.active:
            return data
        if not self._key:
            raise Locked("Syncer is vergrendeld.")
        head, nonce = MAGIC + struct.pack("<d", -1 if duration is None else duration), os.urandom(12)
        return head + nonce + self._key.encrypt(nonce, data, head)

    def open(self, data: bytes) -> bytes:
        if not is_sealed(data):
            return data
        if not self._key:
            raise Locked("Dit bestand is versleuteld en Syncer is vergrendeld.")
        try:
            return self._key.decrypt(data[HEAD : HEAD + 12], data[HEAD + 12 :], data[:HEAD])
        except (InvalidTag, ValueError) as e:
            raise PlaudError("Dit bestand is beschadigd of hoort bij een ander wachtwoord.") from e
