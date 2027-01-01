import asyncio
from types import SimpleNamespace

import pytest

from plaud_sync import bluetooth
from plaud_sync.protocol import SERVICE, PlaudError

MINE, OTHER = "8810000000000001", "8810000000000002"


def advert(address, serial=None, plaud=True):
    data = {93: bytes.fromhex("0271030456000701" + "08" + serial + "1400")} if serial else {}
    device = SimpleNamespace(address=address, name=None)
    return device, SimpleNamespace(
        manufacturer_data=data, service_uuids=[SERVICE] if plaud else [], local_name=None
    )


def search(monkeypatch, *rounds):
    """Doorzoekt nagebootste rondes; elke ronde is een lijst van ontvangen berichten."""
    todo = list(rounds)

    class Scanner:
        def __init__(self, detection_callback):
            self.callback = detection_callback

        async def __aenter__(self):
            for message in todo.pop(0):
                self.callback(*message)

        async def __aexit__(self, *_):
            pass

    monkeypatch.setattr(bluetooth, "BleakScanner", Scanner)
    return asyncio.run(bluetooth.find({MINE}, rounds=len(rounds), timeout=0.01))


def test_found_in_a_later_round(monkeypatch):
    device, serial = search(monkeypatch, [advert("x", plaud=False)], [advert("o", OTHER), advert("m", MINE)])
    assert (device.address, serial) == ("m", MINE)


def test_recorder_without_serial_is_used_only_when_unambiguous(monkeypatch):
    device, serial = search(monkeypatch, [advert("m")])
    assert (device.address, serial) == ("m", MINE)
    with pytest.raises(PlaudError, match="telefoon"):
        search(monkeypatch, [advert("a"), advert("b")])


def test_message_tells_what_is_wrong(monkeypatch):
    for seen, text in (
        ([], "geen enkel"),
        ([advert("x", plaud=False)], "telefoon"),
        ([advert("o", OTHER)], "niet bij jouw"),
    ):
        with pytest.raises(PlaudError, match=text):
            search(monkeypatch, seen)


def test_recorder_still_held_by_windows(monkeypatch):
    class Client:
        reachable = True

        def __init__(self, device, timeout):
            pass

        async def __aenter__(self):
            if not self.reachable:
                raise OSError

        async def __aexit__(self, *_):
            pass

    monkeypatch.setattr(bluetooth, "BleakClient", Client)
    monkeypatch.setattr(bluetooth, "_last", ("apparaat", MINE))
    assert search(monkeypatch, [advert("x", plaud=False)]) == ("apparaat", MINE)
    Client.reachable = False
    with pytest.raises(PlaudError, match="telefoon"):
        search(monkeypatch, [advert("x", plaud=False)])
