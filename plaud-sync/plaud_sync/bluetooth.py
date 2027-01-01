"""Zoekt de recorder en opent de Bluetooth-verbinding (via bleak; op Windows is dat WinRT)."""

from __future__ import annotations

import asyncio
import logging
import sys
from contextlib import asynccontextmanager

from bleak import BleakClient, BleakScanner
from bleak.exc import BleakError

from . import protocol as p
from .protocol import PlaudError
from .recorder import Recorder

log = logging.getLogger(__name__)

NOT_FOUND = (
    "Recorder niet gevonden. Druk op de knop van de Note Pro zodat hij wakker is, houd hem dicht bij "
    "de pc en sluit de Plaud-app op je telefoon."
)


def _serial(advert) -> str | None:
    for data in advert.manufacturer_data.values():
        if serial := p.serial_from_advert(data):
            return serial
    return None


def _is_plaud(device, advert) -> bool:
    services = {s.lower() for s in advert.service_uuids}
    name = (device.name or advert.local_name or "").lower()
    return bool(services & {p.SERVICE, p.ADVERT_SERVICE}) or "plaud" in name


async def find(serials: set[str] | None, timeout: float = 25):
    """(apparaat, serienummer) van de eerste passende recorder. `serials=None`: elke Plaud."""
    hit: asyncio.Future = asyncio.get_running_loop().create_future()

    def seen(device, advert) -> None:
        serial = _serial(advert)
        if hit.done() or serial is None:
            return
        if serial in serials if serials is not None else _is_plaud(device, advert):
            hit.set_result((device, serial))

    try:
        async with BleakScanner(detection_callback=seen):
            return await asyncio.wait_for(hit, timeout)
    except asyncio.TimeoutError as e:
        raise PlaudError(NOT_FOUND) from e
    except (BleakError, OSError) as e:
        log.warning("zoeken mislukt: %r", e)
        raise PlaudError("Bluetooth is niet beschikbaar. Staat Bluetooth op deze pc aan?") from e


@asynccontextmanager
async def connect(device):
    loop = asyncio.get_running_loop()
    recorder: Recorder | None = None

    def dropped(_client) -> None:
        if recorder:
            loop.call_soon_threadsafe(recorder.on_disconnect)

    # Windows onthoudt anders een verouderde lijst met diensten van de recorder.
    options = {"winrt": {"use_cached_services": False}} if sys.platform == "win32" else {}
    async with BleakClient(device, disconnected_callback=dropped, timeout=30, **options) as client:
        characteristic = client.services.get_characteristic(p.WRITE)
        if characteristic is None:
            raise ConnectionError("De recorder toont zijn Plaud-dienst niet.")
        confirmed = "write" in characteristic.properties

        async def write(packet: bytes) -> None:
            await client.write_gatt_char(characteristic, packet, response=confirmed)

        recorder = Recorder(write)
        await client.start_notify(p.NOTIFY, lambda _c, data: recorder.on_notify(bytes(data)))
        yield recorder
