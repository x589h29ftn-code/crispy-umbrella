"""Een nagebouwde Note Pro: dezelfde pakketten als het echte apparaat, zonder Bluetooth."""

from __future__ import annotations

import asyncio
import os
import struct

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305

from plaud_sync import protocol as p

SERIAL = "8810B50319526726"
SIGNATURE = bytes(range(256))


def make_keys() -> tuple[str, str]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    public = key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    return private.decode(), public.decode()


def make_ogg(pages: int = 40) -> bytes:
    out = b""
    for i in range(pages):
        body = os.urandom(900)
        lacing = bytes([255, 255, 255, 135])
        flags = 2 if i == 0 else 4 if i == pages - 1 else 0
        page = bytearray(struct.pack("<4sBBqIIIB", b"OggS", 0, flags, i * 48000, 7, i, 0, 4) + lacing + body)
        struct.pack_into("<I", page, 22, p.ogg_crc(bytes(page)))
        out += page
    return out


def speech_file(seconds: int) -> bytes:
    import io

    import av
    import numpy as np

    out = io.BytesIO()
    with av.open(out, "w", format="ogg") as box:
        stream = box.add_stream("libopus", rate=16000, layout="mono")
        tone = (np.sin(np.arange(16000 * seconds) / 8) * 4000).astype("int16")
        frame = av.AudioFrame.from_ndarray(tone[None], format="s16", layout="mono")
        frame.sample_rate = 16000
        box.mux(stream.encode(frame))
        box.mux(stream.encode(None))
    return out.getvalue()


def encrypt_recording(audio: bytes, public_pem: str) -> bytes:
    key, nonce = os.urandom(32), os.urandom(12)
    header = bytearray(512)
    header[:8] = p.MAGIC
    struct.pack_into("<HH", header, 8, 1, 512)
    header[132:144] = nonce
    public = serialization.load_pem_public_key(public_pem.encode())
    header[256:512] = public.encrypt(key, padding.PKCS1v15())
    cipher = Cipher(algorithms.ChaCha20(key, b"\0\0\0\0" + nonce), None).encryptor()
    return bytes(header) + cipher.update(audio)


class FakeDevice:
    def __init__(self, public_pem: str | None, token: str, files: dict[int, bytes]):
        self.public_pem, self.token, self.files = public_pem, token, files
        self.notify = None
        self.aead = None
        self.seen: list[int] = []  # ontvangen commando's
        self.requests: list[tuple[int, int, int]] = []
        self.recording: int | None = None
        self.scenes: dict[int, int] = {}
        self.settings = {4: 0, 26: 0}
        self.keep: int | None = None  # zegt "gewist", maar doet het niet
        self.skip_packet: int | None = None  # laat één datapakket vallen
        self.drop_after: int | None = None  # verbreek de verbinding na zoveel datapakketten
        self._fe: dict[int, bytes] = {}
        self._tx = 0
        self._last = -1

    def emit(self, packet: bytes) -> None:
        if self.aead:
            self._tx += 1
            packet = self.aead.encrypt(self.nonce, struct.pack("<I", self._tx) + packet, self.aad)
        self.notify(packet)

    async def write(self, data: bytes) -> None:
        await asyncio.sleep(0)
        if self.aead:
            plain = self.aead.decrypt(self.nonce, data, self.aad)
            seq = struct.unpack_from("<I", plain)[0]
            assert seq > self._last
            self._last = seq
            self.command(plain[4:])
        else:
            self.unlock(data)

    def unlock(self, data: bytes) -> None:
        cmd, total, index = struct.unpack_from("<HBB", data)
        self._fe[index] = data[4:]
        if len(self._fe) < total:
            return
        blob = b"".join(self._fe[i] for i in range(total))
        self._fe.clear()
        if cmd == p.FE_SIGNATURE:
            assert blob == SIGNATURE
            if self.public_pem is None:
                self.emit(struct.pack("<H", p.FE_NEED_KEY))
                return
        else:
            self.public_pem = blob.decode()
        key, nonce, aad = os.urandom(32), os.urandom(12), os.urandom(12)
        aead = ChaCha20Poly1305(key)
        secret = key + nonce + aad + aead.encrypt(nonce, p.MAGIC, aad)
        wrapped = serialization.load_pem_public_key(self.public_pem.encode()).encrypt(secret, padding.PKCS1v15())
        for packet in reversed(p.chunks(p.FE_SECRET, wrapped)):  # ook buiten volgorde moet werken
            self.emit(packet)
        self.aead, self.nonce, self.aad = aead, nonce, aad

    def command(self, packet: bytes) -> None:
        cmd, body = p.command_id(packet), packet[3:]
        self.seen.append(cmd)
        reply = lambda params: self.emit(p.command(cmd, params))  # noqa: E731
        if cmd == p.CMD_HANDSHAKE:
            good = body[3:] == self.token.encode().ljust(32, b"0")
            reply(bytes([0 if good else 1]) + bytes.fromhex("1400051e0101000156000701"))
        elif cmd == p.CMD_TIME_SYNC:
            reply(b"\0")
        elif cmd == p.CMD_BATTERY:
            self.emit(p.command(p.CMD_EVENT, struct.pack("<HHB", 1, 77, 1) + bytes(6)))
            reply(bytes([0, 93]))
        elif cmd == p.CMD_GET_STATE:
            reply(struct.pack("<IBBBBI", 4099 if self.recording else 0, 0, 0, 0, 0, self.recording or 0))
        elif cmd == p.CMD_LIST:
            entries = [struct.pack("<IIBB", sid, len(d), self.scenes.get(sid, 1), 0) for sid, d in self.files.items()]
            for at in range(0, max(1, len(entries)), 3):
                reply(body[:4] + struct.pack("<HH", len(entries), at) + b"".join(entries[at : at + 3]))
        elif cmd == p.CMD_SYNC_START:
            self.stream(*struct.unpack("<III", body))
        elif cmd == p.CMD_STORAGE:
            used = sum(map(len, self.files.values()))
            reply(struct.pack("<QQQ", 62 * 10**9 - used, 62 * 10**9, 0))
        elif cmd == p.CMD_SETTING:
            action, number = struct.unpack_from("<BH", body)
            if action == 2:
                self.settings[number] = struct.unpack_from("<I", body, 3)[0]
            reply(struct.pack("<HI", number, self.settings.get(number, 0xFFFFFFFF)))
        elif cmd == p.CMD_DELETE:
            sid = struct.unpack("<I", body)[0]
            if self.keep != sid:
                self.files = {k: v for k, v in self.files.items() if k != sid}
            self.emit(p.command(p.CMD_DELETE_RSP, struct.pack("<IB", sid, 0)))
        elif cmd == p.CMD_SYNC_STOP:
            self.emit(p.command(p.CMD_SYNC_STOP_RSP, b"\0"))
        elif cmd != p.CMD_EVENT:
            raise AssertionError(f"onverwacht commando {cmd}")

    def stream(self, sid: int, start: int, end: int) -> None:
        self.requests.append((sid, start, end))
        self.emit(p.command(p.CMD_SYNC_START, struct.pack("<IB", sid, 0)))
        data = self.files[sid]
        for number, at in enumerate(range(start, end, 200)):
            if self.drop_after is not None and number == self.drop_after:
                self.drop_after = None
                self.notify_disconnect()
                return
            if number == self.skip_packet:
                self.skip_packet = None
                continue
            piece = data[at : min(at + 200, end)]
            self.emit(b"\x02" + struct.pack("<IIB", sid, at, len(piece)) + piece)
        self.emit(b"\x02" + struct.pack("<IIB", sid, p.NO_MORE_DATA, 1))
        self.emit(p.command(p.CMD_SYNC_TAIL, struct.pack("<IH", sid, 0xFFFF)))
