import asyncio
import base64

import pytest
from fake_device import SERIAL, SIGNATURE, FakeDevice, encrypt_recording, make_keys, make_ogg

from plaud_sync import app as app_module
from plaud_sync import protocol as p
from plaud_sync.recorder import NeedsKeyError, Recorder

TOKEN = "user123"
SIG = base64.b64encode(SIGNATURE).decode()


def connect(device):
    recorder = Recorder(device.write)
    device.notify = recorder.on_notify
    device.notify_disconnect = recorder.on_disconnect
    return recorder


@pytest.fixture
def recordings(keys):
    return {1790000000 + i * 3600: encrypt_recording(make_ogg(20 + i), keys[1]) for i in range(5)}


def test_unlock_list_and_download(keys, recordings, tmp_path):
    device = FakeDevice(keys[1], TOKEN, recordings)
    device.skip_packet = 7  # een gemist pakket moet vanzelf goedkomen

    async def go():
        recorder = connect(device)
        await recorder.unlock(SIG, *keys, TOKEN)
        await recorder.sync_clock()
        assert await recorder.battery() == 93
        files = await recorder.files()
        assert {f.session_id: f.size for f in files} == {k: len(v) for k, v in recordings.items()}
        part = tmp_path / "x.part"
        await recorder.download(files[0], part)
        assert part.read_bytes() == recordings[files[0].session_id]
        assert device.requests[1][1] == 1400  # verder vanaf het gat, niet opnieuw

    asyncio.run(go())
    assert p.CMD_EVENT in device.seen  # gebeurtenis is bevestigd


def test_wrong_key_wrong_account_and_unbound(keys, recordings):
    async def go(device, token=TOKEN, pair=keys, **kwargs):
        await connect(device).unlock(SIG, *pair, token, **kwargs)

    with pytest.raises(p.WrongKeyError):
        asyncio.run(go(FakeDevice(make_keys()[1], TOKEN, recordings)))
    with pytest.raises(p.PlaudError, match="ander Plaud-account"):
        asyncio.run(go(FakeDevice(keys[1], "iemand-anders", recordings)))
    device = FakeDevice(None, TOKEN, recordings)
    with pytest.raises(NeedsKeyError):
        asyncio.run(go(device))
    assert device.public_pem is None  # zonder toestemming wordt er niets op de recorder gezet
    asyncio.run(go(device, allow_new_key=True))
    assert device.public_pem == keys[1]


def test_newer_firmware_is_explained(keys):
    async def go():
        recorder = Recorder(lambda data: asyncio.sleep(0))
        recorder.on_notify(b"\x30\xfe\x02")
        await recorder.unlock(SIG, *keys, TOKEN)

    with pytest.raises(p.PlaudError, match="protocol 30"):
        asyncio.run(go())


@pytest.fixture
def linked(keys, recordings, monkeypatch):
    """Een App met een nep-recorder in plaats van Bluetooth."""
    from contextlib import asynccontextmanager

    from plaud_sync import bluetooth

    device = FakeDevice(keys[1], TOKEN, recordings)
    app = app_module.App()
    app.keys = {"token": TOKEN, "signatures": {SERIAL: SIG}, "private_key": keys[0], "public_key": keys[1]}

    async def find(serials, timeout=0):
        assert serials == {SERIAL}
        return object(), SERIAL

    @asynccontextmanager
    async def fake_connect(_, _serial):
        device.aead, device._last = None, -1
        yield connect(device)

    monkeypatch.setattr(bluetooth, "find", find)
    monkeypatch.setattr(bluetooth, "connect", fake_connect)
    real_sleep = asyncio.sleep
    monkeypatch.setattr(app_module.asyncio, "sleep", lambda s: real_sleep(0))
    return app, device


def test_sync_resumes_after_dropped_link_and_never_deletes(linked, recordings):
    app, device = linked
    device.drop_after = 30
    device.recording = max(recordings)  # die loopt nog en wordt dus overgeslagen
    assert asyncio.run(app._fetch_with_retries(False)) == 4
    assert device.requests[1][1] == 30 * 200
    names = [r["id"] for r in app.library.snapshot()["recordings"]]
    assert len(names) == 4 and all(n.startswith("Nieuw/2026-") for n in names)
    assert len(device.files) == 5

    device.recording = None
    assert asyncio.run(app._fetch_with_retries(False)) == 1
    assert asyncio.run(app._fetch_with_retries(False)) == 0
    # Ook na weggooien op de pc komt een opname niet ongevraagd terug.
    app.library.path(names[0]).unlink()
    assert asyncio.run(app._fetch_with_retries(False)) == 0
    assert set(device.seen) <= {
        p.CMD_HANDSHAKE, p.CMD_GET_STATE, p.CMD_TIME_SYNC, p.CMD_BATTERY,
        p.CMD_EVENT, p.CMD_LIST, p.CMD_SYNC_START, p.CMD_SYNC_STOP,
    }  # fmt: skip


def test_one_bad_recording_does_not_block_the_rest(linked, recordings):
    app, device = linked
    bad = sorted(recordings)[1]
    device.files = {**recordings, bad: encrypt_recording(make_ogg(), make_keys()[1])}
    with pytest.raises(p.PlaudError, match="1 opname"):
        asyncio.run(app._fetch_with_retries(False))
    assert len(app.library.snapshot()["recordings"]) == 4


def test_damaged_audio_is_rejected(keys):
    private = p.load_private_key(keys[0])
    audio = make_ogg(300)
    assert p.decrypt_recording(encrypt_recording(audio, keys[1]), private) == audio
    assert p.decrypt_recording(encrypt_recording(audio[:-50], keys[1]), private) == audio[: -len(audio) // 300]
    broken = bytearray(encrypt_recording(audio, keys[1]))
    broken[5000] ^= 1
    with pytest.raises(p.PlaudError, match="beschadigd"):
        p.decrypt_recording(bytes(broken), private)


def test_serial_from_advert():
    data = bytes.fromhex("027103" + "0456000701" + "08" + SERIAL + "00" + "1400")
    assert p.serial_from_advert(data) == SERIAL
    assert p.serial_from_advert(b"\x01\x02") is None
