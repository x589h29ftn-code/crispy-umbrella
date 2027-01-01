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
        p.CMD_STORAGE, p.CMD_SETTING,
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


def finish(app):
    import time

    while app._sync["busy"]:
        time.sleep(0.01)
    return app._sync


def look(app):
    app.look_at_recorder()
    finish(app)
    return {f["id"]: f["status"] for f in app.state()["remote"]["files"]}


def test_clean_recorder(linked, recordings):
    app, device = linked
    a, b, c, d, e = sorted(recordings)
    app.settings.mark_fetched(SERIAL, e)  # zogenaamd opgehaald, maar nergens te vinden
    assert asyncio.run(app._fetch_with_retries(False)) == 4
    late = 1800000000
    device.files = {**device.files, late: encrypt_recording(make_ogg(), device.public_pem)}
    paths = {i: app.library.copies(i)[0] for i in (a, b, c, d)}
    app.library.create_folder("", "Klant")
    app.library.rename(app.library.move([app.library.relative(paths[a])], "Klant")[0], "Nieuwe naam")
    assert look(app) == {a: "pc", b: "pc", c: "pc", d: "pc", e: "gone", late: "new"}
    assert p.CMD_DELETE not in device.seen  # kijken wist niets

    for ids, gone in (([late], []), ([e], []), ([], [a]), ([1], []), ([], []), ([a, b], [])):
        with pytest.raises(p.PlaudError):
            app.clean_recorder(ids, gone)
    app.clean_recorder([a], [])  # eerste keer: één als proef
    assert finish(app)["error"] is None and set(device.files) == {b, c, d, e, late}
    remote = app.state()["remote"]
    assert remote["removed"] == 1 and remote["freed"] == len(recordings[a])

    paths[b].write_bytes(paths[b].read_bytes()[:-1000])  # niet meer compleet op de pc
    paths[c].unlink()  # na het kijken verwijderd
    device.keep = e  # de recorder zegt gewist maar doet het niet: de nieuwe lijst is beslissend
    app.clean_recorder([b, c, d], [e])
    assert finish(app)["error"].startswith("1 gewist, 3 niet")
    assert set(device.files) == {b, c, e, late}
    device.keep = None
    assert look(app)[c] == "gone"
    app.clean_recorder([], [c, e])
    assert finish(app)["error"] is None and set(device.files) == {b, late}


def test_clean_when_encrypted_and_link_drops(linked, recordings):
    app, device = linked
    asyncio.run(app._fetch_with_retries(False))
    app.library.vault.create("fietsbel 42", "code")
    app.library.convert(True, lambda done: None)
    app.settings.set("cleaned", True)
    look(app)
    real, dropped = device.command, []

    def command(packet):
        real(packet)
        if p.command_id(packet) == p.CMD_DELETE and not dropped:
            dropped.append(1)
            device.notify_disconnect()

    device.command = command
    app.clean_recorder(sorted(recordings), [])
    assert finish(app)["error"] is None, app._sync
    assert device.files == {} and app.state()["remote"]["removed"] == 5
    assert "De recorder is leeg" in app._sync["message"]


def test_key_copy_links_another_pc(linked, tmp_path):
    from plaud_sync import storage

    app, _ = linked
    app.settings.mark_fetched(SERIAL, 5)
    with pytest.raises(p.PlaudError, match="minstens"):
        storage.pack_keys(app.keys, app.settings.get("fetched"), "kort")
    data = storage.pack_keys(app.keys, app.settings.get("fetched"), "fietsbel 42")
    assert b"PRIVATE" not in data and SERIAL.encode() not in data
    keys, app.keys = app.keys, None
    app._key_copy = data
    with pytest.raises(p.PlaudError, match="klopt niet"):
        app.open_key_copy("fietsbel 43")
    app.settings.set("fetched", {SERIAL: [7]})
    app.open_key_copy("fietsbel 42")
    assert app.keys == keys == storage.load_keys() and app.settings.get("fetched") == {SERIAL: [5, 7]}
    for bad in (b"", b"[]", b"{}", b'{"naslag": "sleutels"}', b'{"naslag": "sleutels", "slot": {"n": 1}}'):
        with pytest.raises(p.PlaudError, match="geen goed"):
            storage.unpack_keys(bad, "x")


def test_privacy_and_space(linked, recordings):
    app, device = linked
    device.settings = {4: 3, 26: 1}
    asyncio.run(app._fetch_with_retries(False))
    facts = app.state()["recorder"]
    assert (facts["upload"], facts["erase"], facts["total"]) == (1, 3, 62 * 10**9)
    assert device.settings == {4: 3, 26: 1}  # synchroniseren verandert niets
    app.stop_upload()
    assert finish(app)["error"] is None
    assert device.settings == {4: 3, 26: 0} and app.state()["recorder"]["upload"] == 0
    device.settings = {}  # recorder kent ze niet
    look(app)
    assert app.state()["recorder"]["upload"] is None


def test_learns_which_code_is_a_call(linked, recordings):
    app, device = linked
    a, b, c, d, e = sorted(recordings)
    device.files = {k: recordings[k] for k in (a, b, c)}
    asyncio.run(app._fetch_with_retries(False))

    def calls():
        return {round(r["time"]) for r in app.state()["recordings"] if "Telefoongesprek" in r["tags"]}

    first = next(r["id"] for r in app.state()["recordings"] if round(r["time"]) == a)
    with pytest.raises(p.PlaudError, match="dezelfde code"):
        app.learn_calls(first)
    device.scenes = {a: 2, b: 2, d: 2}
    app.settings.set("scenes", {})
    look(app)  # ook opnames die er al stonden krijgen hun code
    assert calls() == set()
    assert app.learn_calls(first) == 2 and calls() == {a, b}
    device.files = dict(recordings)
    asyncio.run(app._fetch_with_retries(False))
    assert calls() == {a, b, d}
    app.forget_calls()
    assert app.state()["call_scene"] is None
