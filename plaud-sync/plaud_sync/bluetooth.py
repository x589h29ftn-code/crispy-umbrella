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
    "Recorder niet gevonden, Bluetooth op deze pc werkt wel. Meestal houdt je telefoon hem vast: zet "
    "Bluetooth op je telefoon even uit, druk op de knop van de Note Pro en probeer opnieuw."
)
NOTHING_SEEN = (
    "Deze pc ziet geen enkel Bluetooth-apparaat. Zet Bluetooth in Windows uit en weer aan, druk op de knop "
    "van de Note Pro en probeer opnieuw."
)
OTHER_RECORDER = "Er is wel een Plaud-recorder in de buurt, maar die hoort niet bij jouw Plaud-account."
ROUNDS, ROUND_TIME = 3, 15  # opnieuw beginnen met zoeken helpt als Windows de eerste keer iets mist


_last: tuple | None = None  # (apparaat, serienummer) waarmee het eerder in deze sessie lukte


def _serial(advert) -> str | None:
    for data in advert.manufacturer_data.values():
        if serial := p.serial_from_advert(data):
            return serial
    return None


def _is_plaud(device, advert) -> bool:
    services = {s.lower() for s in advert.service_uuids}
    name = (device.name or advert.local_name or "").lower()
    return bool(services & {p.SERVICE, p.ADVERT_SERVICE}) or "plaud" in name


async def _still_held(serials: set[str] | None) -> bool:
    """Houdt Windows de vorige verbinding nog vast? Dan is de recorder onvindbaar maar wel bereikbaar."""
    if _last is None or (serials is not None and _last[1] not in serials):
        return False
    try:
        async with BleakClient(_last[0], timeout=10):
            return True
    except (BleakError, OSError, asyncio.TimeoutError) as e:
        log.info("vorige recorder ook niet rechtstreeks bereikbaar: %r", e)
        return False


async def find(serials: set[str] | None, rounds: int = ROUNDS, timeout: float = ROUND_TIME):
    """(apparaat, serienummer) van de eerste passende recorder. `serials=None`: elke Plaud."""
    hit: asyncio.Future = asyncio.get_running_loop().create_future()
    everything: set[str] = set()
    others: set[str] = set()
    nameless: dict[str, object] = {}  # lijkt op een Plaud, maar het serienummer is niet ontvangen

    def seen(device, advert) -> None:
        everything.add(device.address)
        serial = _serial(advert)
        if hit.done():
            return
        if serial is None:
            if _is_plaud(device, advert):
                nameless[device.address] = device
        elif serial in serials if serials is not None else _is_plaud(device, advert):
            hit.set_result((device, serial))
        elif _is_plaud(device, advert):
            others.add(device.address)

    try:
        for _ in range(rounds):
            async with BleakScanner(detection_callback=seen):
                await asyncio.wait([hit], timeout=timeout)
            if hit.done():
                return hit.result()
            unknown = [d for address, d in nameless.items() if address not in others]
            if serials and len(serials) == 1 and len(unknown) == 1:
                # Veilig: een ander apparaat kan de ontgrendeling met jouw sleutel niet beantwoorden.
                log.info("recorder zonder serienummer gevonden; toch proberen")
                return unknown[0], next(iter(serials))
    except (BleakError, OSError) as e:
        log.warning("zoeken mislukt: %r", e)
        raise PlaudError("Bluetooth is niet beschikbaar. Staat Bluetooth op deze pc aan?") from e
    if await _still_held(serials):
        log.info("recorder rechtstreeks bereikt zonder zoeken")
        return _last
    log.warning(
        "recorder niet gevonden: %d apparaten gezien, %d andere Plaud, %d Plaud zonder serienummer",
        len(everything), len(others), len(nameless),
    )  # fmt: skip
    raise PlaudError(OTHER_RECORDER if others else NOT_FOUND if everything else NOTHING_SEEN)


@asynccontextmanager
async def connect(device, serial: str):
    global _last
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
        _last = (device, serial)
        yield recorder
