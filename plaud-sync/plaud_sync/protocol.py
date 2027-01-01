"""Bluetooth-protocol 20 van de Plaud Note Pro: pakketten, versleuteling en bestandsformaat.

Alles hier is rekenwerk zonder Bluetooth, zodat het volledig te testen is. De feiten komen uit
PLAUD_NOTE_PRO_PROTOCOL.md van roopen219/plaude-archiver (MIT); zie NOTICE.

Wissen kan alleen per opname (CMD_DELETE); "alles wissen" staat er bewust niet in.
"""

from __future__ import annotations

import struct
import time
import zlib
from dataclasses import dataclass

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305

SERVICE = "00001910-0000-1000-8000-00805f9b34fb"
ADVERT_SERVICE = "0000504c-0000-1000-8000-00805f9b34fb"
NOTIFY = "00002bb0-0000-1000-8000-00805f9b34fb"
WRITE = "00002bb1-0000-1000-8000-00805f9b34fb"

CMD_HANDSHAKE = 1
CMD_GET_SSN = 2
CMD_GET_STATE = 3
CMD_TIME_SYNC = 4
CMD_STORAGE = 6
CMD_SETTING = 8
CMD_BATTERY = 9
CMD_EVENT = 19
CMD_LIST = 26
CMD_SYNC_START = 28
CMD_SYNC_TAIL = 29  # antwoord; als verzoek stopt 29 de overdracht
CMD_SYNC_STOP = 29
CMD_SYNC_STOP_RSP = 30
CMD_DELETE = 30  # als verzoek, met het nummer van de opname: wist die opname
CMD_DELETE_RSP = 31

SETTING_ERASE = 4  # recorder ruimt zelf oude opnames op
SETTING_UPLOAD = 26  # recorder stuurt opnames zelf naar de cloud van Plaud

FE_SIGNATURE = 0xFE10
FE_NEED_KEY = 0xFE11
FE_SECRET = 0xFE12
FE_ECC = 0xFE30

MAGIC = b"PLAUD.AI"
NO_MORE_DATA = 0xFFFFFFFF
MAX_OGG_PAGE = 27 + 255 + 255 * 255


class PlaudError(Exception):
    """Fout met een tekst die de gebruiker mag zien."""


class WrongKeyError(PlaudError):
    pass


@dataclass(frozen=True)
class RemoteFile:
    session_id: int  # starttijd van de opname in Unix-seconden
    size: int
    scene: int | None = None  # soort opname; Plaud legt niet uit welke code wat is


def command(cmd: int, params: bytes = b"") -> bytes:
    return b"\x01" + struct.pack("<H", cmd) + params


def command_id(packet: bytes) -> int | None:
    if len(packet) >= 3 and packet[0] == 1:
        return struct.unpack_from("<H", packet, 1)[0]
    return None


def chunks(cmd: int, blob: bytes) -> list[bytes]:
    parts = [blob[i : i + 100] for i in range(0, len(blob), 100)]
    return [struct.pack("<HBB", cmd, len(parts), i) + p for i, p in enumerate(parts)]


def handshake(token: str, second: bool = False) -> bytes:
    padded = token.encode("ascii").ljust(32, b"0")[:32]
    return command(CMD_HANDSHAKE, bytes([2, 0, 1 if second else 0]) + padded)


def list_request() -> bytes:
    return command(CMD_LIST, struct.pack("<IIB", int(time.time()), 0, 0))


def sync_request(session_id: int, start: int, end: int) -> bytes:
    return command(CMD_SYNC_START, struct.pack("<III", session_id, start, end))


def time_sync(now: float | None = None) -> bytes:
    now = time.time() if now is None else now
    offset = time.localtime(now).tm_gmtoff // 60
    hours = int(offset / 60)
    return command(CMD_TIME_SYNC, struct.pack("<Ibb", int(now), hours, offset - hours * 60))


def serial_from_advert(data: bytes) -> str | None:
    """Serienummer uit de fabrikantdata (zonder de 2 bytes bedrijfscode, zoals bleak ze geeft)."""
    models = ("881", "888", "880", "882", "883", "860")
    try:
        version_at = 1 + data[0]
        serial_at = version_at + 1 + data[version_at]
        length = data[serial_at]
        serial = data[serial_at + 1 : serial_at + 1 + length]
        if 8 <= length <= 10 and len(serial) == length and serial.hex().startswith(models):
            return serial.hex().upper()
    except IndexError:
        pass
    for i in range(len(data) - 7):
        if data[i : i + 8].hex().startswith(models):
            return data[i : i + 8].hex().upper()
    return None


def load_private_key(pem: str):
    return serialization.load_pem_private_key(pem.encode(), None)


def _rsa_decrypt(private_key, blob: bytes) -> bytes:
    # Let op: nieuwe OpenSSL-versies geven bij een verkeerde sleutel willekeurige bytes terug in
    # plaats van een fout. De aanroeper moet het resultaat dus altijd zelf controleren.
    try:
        return private_key.decrypt(blob, padding.PKCS1v15())
    except ValueError as e:
        raise WrongKeyError("De sleutel past niet bij deze recorder.") from e


class Session:
    """Versleutelde verbinding: ChaCha20-Poly1305 over (volgnummer + pakket)."""

    def __init__(self, key: bytes, nonce: bytes, aad: bytes):
        self._aead = ChaCha20Poly1305(key)
        self._nonce, self._aad = nonce, aad
        self._tx = 1
        self._rx = -1

    @classmethod
    def from_secret(cls, blob: bytes, private_key) -> "Session":
        plain = _rsa_decrypt(private_key, blob)
        wrong = WrongKeyError(
            "De sleutel past niet bij deze recorder. Is hij aan een ander Plaud-account gekoppeld?"
        )
        if len(plain) < 56 + 16:
            raise wrong
        session = cls(plain[:32], plain[32:44], plain[44:56])
        try:
            if session._aead.decrypt(session._nonce, plain[56:], session._aad) != MAGIC:
                raise wrong
        except InvalidTag as e:
            raise wrong from e
        return session

    def seal(self, packet: bytes) -> bytes:
        self._tx += 1
        return self._aead.encrypt(self._nonce, struct.pack("<I", self._tx) + packet, self._aad)

    def open(self, data: bytes) -> bytes | None:
        """Het pakket, of None als het onleesbaar of een herhaling is."""
        try:
            plain = self._aead.decrypt(self._nonce, data, self._aad)
        except (InvalidTag, ValueError):
            return None
        if len(plain) < 5:
            return None
        seq = struct.unpack_from("<I", plain)[0]
        if seq <= self._rx:
            return None
        self._rx = seq
        return plain[4:]


def decrypt_recording(data: bytes, private_key) -> bytes:
    """Zet een versleuteld recorderbestand om naar een gewoon Ogg Opus-geluidsbestand."""
    if data[:4] == b"OggS":
        audio = data
    else:
        if len(data) < 512 or data[:8] != MAGIC:
            raise PlaudError("Onbekend bestandsformaat op de recorder.")
        version, header_size = struct.unpack_from("<HH", data, 8)
        if version != 1:
            raise PlaudError(
                "Deze opname gebruikt een nieuwere versleuteling (protocol 30) die nog niet wordt "
                "ondersteund."
            )
        if not 512 <= header_size <= len(data):
            raise PlaudError("De opname heeft een beschadigde kop.")
        if struct.unpack_from("<I", data, 144)[0]:
            raise PlaudError("Deze opname heeft een indeling die alleen oudere modellen gebruiken.")
        key = _rsa_decrypt(private_key, data[256:512])[-32:]
        if len(key) != 32:
            raise WrongKeyError("Deze opname is met een andere sleutel versleuteld.")
        cipher = Cipher(algorithms.ChaCha20(key, data[128:132] + data[132:144]), None)
        audio = cipher.decryptor().update(data[header_size:])

    valid = valid_ogg_length(audio)
    if valid == 0:
        raise WrongKeyError("Deze opname is met een andere sleutel versleuteld.")
    # De versleuteling heeft geen eigen controlegetal; de Ogg-pagina's wel. Alleen een half
    # geschreven laatste pagina (lege batterij tijdens opname) accepteren we.
    if len(audio) - valid > MAX_OGG_PAGE:
        raise PlaudError("De opname is beschadigd overgekomen.")
    return audio[:valid]


_REVERSE = bytes(int(f"{i:08b}"[::-1], 2) for i in range(256))


def ogg_crc(page: bytes) -> int:
    # Ogg gebruikt dezelfde polynoom als zlib maar met omgekeerde bitvolgorde.
    crc = zlib.crc32(page.translate(_REVERSE), 0xFFFFFFFF) ^ 0xFFFFFFFF
    return int(f"{crc:032b}"[::-1], 2)


def valid_ogg_length(data: bytes) -> int:
    """Aantal bytes vanaf het begin dat uit hele Ogg-pagina's met een kloppend controlegetal bestaat."""
    pos = 0
    while pos + 27 <= len(data) and data[pos : pos + 4] == b"OggS":
        segments = data[pos + 26]
        size = 27 + segments + sum(data[pos + 27 : pos + 27 + segments])
        page = data[pos : pos + size]
        if len(page) < size:
            break
        stored = struct.unpack_from("<I", page, 22)[0]
        if ogg_crc(page[:22] + b"\0\0\0\0" + page[26:]) != stored:
            break
        pos += size
    return pos


def ogg_duration(path) -> float | None:
    """Duur in seconden van een bestand, uit de laatste Ogg-pagina. Leest alleen het einde."""
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - 2 * MAX_OGG_PAGE))
            return tail_duration(f.read())
    except OSError:
        return None


def tail_duration(tail: bytes) -> float | None:
    at = tail.rfind(b"OggS")
    if at < 0 or at + 14 > len(tail):
        return None
    return max(0, struct.unpack_from("<q", tail, at + 6)[0]) / 48000
