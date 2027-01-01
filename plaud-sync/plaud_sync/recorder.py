"""Praat met de recorder over een open Bluetooth-verbinding."""

from __future__ import annotations

import asyncio
import base64
import logging
import struct
import time
from collections.abc import Awaitable, Callable
from pathlib import Path

from . import protocol as p
from .protocol import PlaudError, RemoteFile

log = logging.getLogger(__name__)


class NeedsKeyError(PlaudError):
    """De recorder heeft nog geen sleutel: hij is nooit met een account gekoppeld."""


class Recorder:
    """`write` verstuurt één pakket; voer elk binnenkomend pakket aan `on_notify`."""

    def __init__(self, write: Callable[[bytes], Awaitable[None]]):
        self._write = write
        self._queue: asyncio.Queue[bytes | None] = asyncio.Queue()
        self._session: p.Session | None = None
        self._lock = asyncio.Lock()
        self._tasks: set[asyncio.Task] = set()

    def on_notify(self, data: bytes) -> None:
        packet: bytes | None = bytes(data)
        if self._session:
            packet = self._session.open(packet)
            if packet is None:
                return
            if p.command_id(packet) == p.CMD_EVENT:
                self._acknowledge(packet)
                return
        self._queue.put_nowait(packet)

    def on_disconnect(self) -> None:
        self._queue.put_nowait(None)

    def _acknowledge(self, packet: bytes) -> None:
        if len(packet) >= 8 and packet[7] == 1:
            task = asyncio.ensure_future(self._send(p.command(p.CMD_EVENT, packet[3:7])))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)

    async def _send(self, packet: bytes) -> None:
        # Eén tegelijk: de recorder negeert pakketten met een lager volgnummer dan het vorige.
        async with self._lock:
            await self._write(self._session.seal(packet) if self._session else packet)

    async def _next(self, timeout: float) -> bytes:
        packet = await asyncio.wait_for(self._queue.get(), timeout)
        if packet is None:
            raise ConnectionError("De verbinding met de recorder viel weg.")
        return packet

    async def _reply(self, *commands: int, timeout: float = 10) -> bytes:
        deadline = time.monotonic() + timeout
        while True:
            packet = await self._next(max(0.01, deadline - time.monotonic()))
            if p.command_id(packet) in commands:
                return packet

    # --- verbinden -----------------------------------------------------------------------

    async def unlock(
        self, signature: str, private_pem: str, public_pem: str, token: str, allow_new_key: bool = False
    ) -> None:
        private_key = p.load_private_key(private_pem)
        parts: dict[int, bytes] = {}
        total = 0
        need_key = False

        async def collect(timeout: float) -> None:
            nonlocal total, need_key
            packet = await self._next(timeout)
            if len(packet) < 2:
                return
            cmd = struct.unpack_from("<H", packet)[0]
            if cmd == p.FE_ECC:
                raise PlaudError(
                    "De recorder heeft nieuwere firmware (protocol 30). Die wordt nog niet ondersteund."
                )
            if cmd == p.FE_NEED_KEY:
                need_key = True
            elif cmd == p.FE_SECRET and len(packet) > 4:
                need_key = False
                total = packet[2]
                parts[packet[3]] = packet[4:]

        async def send_all(cmd: int, blob: bytes) -> None:
            packets = p.chunks(cmd, blob)
            for i, packet in enumerate(packets):
                await self._send(packet)
                try:
                    await collect(10 if i == len(packets) - 1 else 0.3)
                except asyncio.TimeoutError:
                    pass

        await send_all(p.FE_SIGNATURE, base64.b64decode(signature))
        if need_key:
            if not allow_new_key:
                raise NeedsKeyError("De recorder is nog niet aan jouw Plaud-account gekoppeld.")
            parts.clear()
            total = 0
            await send_all(p.FE_SECRET, public_pem.encode())
        try:
            while not total or len(parts) < total:
                await collect(10)
        except asyncio.TimeoutError as e:
            raise TimeoutError("De recorder gaf geen antwoord op de ontgrendeling.") from e

        self._session = p.Session.from_secret(b"".join(parts[i] for i in sorted(parts)), private_key)

        await self._send(p.handshake(token))
        reply = await self._reply(p.CMD_HANDSHAKE, p.CMD_GET_SSN)
        if p.command_id(reply) == p.CMD_GET_SSN:
            await self._send(p.handshake(token, second=True))
            reply = await self._reply(p.CMD_HANDSHAKE)
        status = reply[3] if len(reply) > 3 else -1
        if status != 0:
            reasons = {
                1: "De recorder is aan een ander Plaud-account gekoppeld.",
                2: "De recorder is aan het opnemen. Stop de opname en probeer opnieuw.",
                3: "De verbinding is op de recorder geweigerd.",
                255: "De recorder staat niet in koppelstand.",
            }
            raise PlaudError(reasons.get(status, f"De recorder weigerde de verbinding (code {status})."))

    # --- uitlezen ------------------------------------------------------------------------

    async def sync_clock(self) -> None:
        """De opnamenamen komen van de klok in de recorder; de Plaud-app zet die ook altijd gelijk."""
        await self._send(p.time_sync())
        await self._reply(p.CMD_TIME_SYNC, timeout=5)

    async def battery(self) -> int | None:
        await self._send(p.command(p.CMD_BATTERY))
        reply = await self._reply(p.CMD_BATTERY)
        return reply[4] if len(reply) > 4 else None

    async def active_recording(self) -> int | None:
        """Id van de opname die nu loopt, of None."""
        await self._send(p.command(p.CMD_GET_STATE))
        reply = await self._reply(p.CMD_GET_STATE)
        if len(reply) < 15:
            return None
        code = struct.unpack_from("<I", reply, 3)[0]
        recording = code == 4099 or reply[8] == 1
        return struct.unpack_from("<I", reply, 11)[0] if recording else None

    async def files(self) -> list[RemoteFile]:
        await self._send(p.list_request())
        found: list[RemoteFile] = []
        total: int | None = None
        while total is None or len(found) < total:
            reply = await self._reply(p.CMD_LIST, timeout=15)
            if len(reply) < 9:
                continue
            total = struct.unpack_from("<H", reply, 7)[0]
            if len(reply) < 11 or struct.unpack_from("<H", reply, 9)[0] != len(found):
                continue
            for at in range(11, len(reply) - 9, 10):
                found.append(RemoteFile(*struct.unpack_from("<IIB", reply, at)))
        return found

    async def storage(self) -> tuple[int, int] | None:
        """Vrije en totale ruimte zoals de recorder die zelf opgeeft, in bytes."""
        await self._send(p.command(p.CMD_STORAGE))
        reply = await self._reply(p.CMD_STORAGE)
        if len(reply) < 19:
            return None
        free, total = struct.unpack_from("<QQ", reply, 3)
        return (free, total) if free <= total and 10**9 < total < 10**13 else None

    async def setting(self, number: int, value: int | None = None) -> int | None:
        """Leest een instelling van de recorder, of wijzigt die. None: deze recorder heeft hem niet."""
        if value is None:
            await self._send(p.command(p.CMD_SETTING, struct.pack("<BH", 1, number)))
        else:
            await self._send(p.command(p.CMD_SETTING, struct.pack("<BHI", 2, number, value)))
        while True:
            reply = await self._reply(p.CMD_SETTING, timeout=5)
            if len(reply) >= 9 and struct.unpack_from("<H", reply, 3)[0] == number:
                now = struct.unpack_from("<I", reply, 5)[0]
                return None if now == 0xFFFFFFFF else now

    async def delete(self, session_id: int) -> bool:
        """Wist één opname. Of die echt weg is, blijkt pas uit een nieuwe lijst."""
        number = struct.pack("<I", session_id)
        await self._send(p.command(p.CMD_DELETE, number))
        try:
            reply = await self._reply(p.CMD_DELETE_RSP, timeout=15)
        except asyncio.TimeoutError:
            log.warning("wissen van %s: geen antwoord", session_id)
            return False
        status = reply[7] if len(reply) > 7 and reply[3:7] == number else reply[3] if len(reply) > 3 else -1
        log.info("wissen van %s: antwoord %s", session_id, status)
        return status == 0

    async def download(
        self, file: RemoteFile, part: Path, progress: Callable[[int], None] = lambda done: None
    ) -> None:
        """Haal een opname op naar `part`. Gaat verder waar een eerdere poging stopte."""
        done = part.stat().st_size if part.exists() else 0
        if done > file.size:
            part.unlink()
            done = 0
        stalled = 0
        with part.open("ab") as out:
            while done < file.size:
                before = done
                while not self._queue.empty():  # restanten van een afgebroken overdracht
                    if self._queue.get_nowait() is None:
                        raise ConnectionError("De verbinding met de recorder viel weg.")
                try:
                    async for data in self._stream(file, done):
                        data = data[: file.size - done]
                        out.write(data)
                        done += len(data)
                        progress(done)
                except asyncio.TimeoutError:
                    log.info("opname %s: stilte op %s van %s", file.session_id, done, file.size)
                out.flush()
                if done < file.size:
                    stalled = 0 if done > before else stalled + 1
                    if stalled >= 3:
                        raise ConnectionError("De recorder stuurt geen gegevens meer.")
                    await self._stop()

    async def _stream(self, file: RemoteFile, start: int):
        """Opeenvolgende stukken vanaf `start`; stopt bij het einde of bij een gemist pakket."""
        await self._send(p.sync_request(file.session_id, start, file.size))
        head = await self._reply(p.CMD_SYNC_START, timeout=15)
        if len(head) > 7 and head[7]:
            raise PlaudError(f"De recorder gaf de opname niet vrij (code {head[7]}).")
        position = start
        while position < file.size:
            packet = await self._next(20)
            if p.command_id(packet) == p.CMD_SYNC_TAIL:
                if len(packet) >= 7 and struct.unpack_from("<I", packet, 3)[0] != file.session_id:
                    continue  # einde van een vorige overdracht
                return
            if len(packet) < 10 or packet[0] != 2:
                continue
            session_id, offset, length = struct.unpack_from("<IIB", packet, 1)
            if session_id != file.session_id:
                continue
            if offset == p.NO_MORE_DATA or offset > position:
                return
            if offset < position:
                continue
            data = packet[10 : 10 + length]
            position += len(data)
            yield data

    async def _stop(self) -> None:
        try:
            await self._send(p.command(p.CMD_SYNC_STOP))
            await self._reply(p.CMD_SYNC_STOP_RSP, timeout=5)
        except asyncio.TimeoutError:
            pass
