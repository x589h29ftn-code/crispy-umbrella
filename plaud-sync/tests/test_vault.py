import json
import os
import time

import pytest
from fake_device import speech_file
from test_claude import add, app, wait  # noqa: F401
from test_files import Window, job

from plaud_sync import app as app_module
from plaud_sync import files, vault
from plaud_sync.protocol import PlaudError

SECRET = "fietsbel en koffie"


@pytest.fixture
def safe(app):  # noqa: F811
    app.one = add(app)
    (app.library.root / "Nieuw" / "eigen notitie.txt").write_text("van mij", "utf-8")
    app.write_summary(app.one, None, "Geheime samenvatting")
    app.code = app.prepare_password(SECRET)
    app.protect(app.code[-4:])
    assert job(app)["error"] is None
    return app


def disk(app):  # noqa: F811
    return {p: p.read_bytes() for p in app.library.root.rglob("*") if p.is_file()}


def settle(app):  # noqa: F811
    deadline = time.monotonic() + 5
    while app.library.vault.opened:
        assert time.monotonic() < deadline
        time.sleep(0.02)


def test_files_are_unreadable_but_the_app_works(safe):
    before = safe.state()["recordings"][0]
    for path, data in disk(safe).items():
        if path.name == "eigen notitie.txt":
            assert data == b"van mij"
        elif path.name != vault.NAME:
            assert vault.is_sealed(data), path
        assert b"Geheime" not in data and b"OggS" not in data and SECRET.encode() not in data
    safe.save_action(safe.one, {"text": "Bellen"})
    safe.library.add(speech_file(5), 1700000000)
    assert all(vault.is_sealed(p.read_bytes()) for p in safe.library.root.rglob("*.ogg"))
    new = app_module.App()
    assert new.state() == {"locked": True, "theme": "dark", "root": str(new.library.root)}
    for action in new.ACTIONS - new.WHILE_LOCKED:
        assert new.call(action)["error"] == "Syncer is vergrendeld."
    assert new.transcribe_next() is False
    with pytest.raises(vault.Locked):
        new.library.audio(safe.one)
    with pytest.raises(PlaudError, match="klopt niet"):
        new.unlock("fietsbel en thee")
    new.unlock(SECRET)
    after = next(r for r in new.state()["recordings"] if r["id"] == safe.one)
    assert (after["time"], after["duration"]) == (before["time"], before["duration"])
    new_one = next(r for r in new.state()["recordings"] if r["time"] == 1700000000)
    assert new_one["duration"] == pytest.approx(5, abs=0.2)
    assert new.library.audio(safe.one).startswith(b"OggS") and new.search("geheime") == [safe.one]


def test_lock_waits_for_running_work(safe):
    safe._text["busy"] = True
    safe.lock()
    assert safe.state()["locked"]
    time.sleep(0.7)
    safe.library.change(safe.one, lambda d: d.update(tags=["nog net opgeslagen"]))
    safe._text["busy"] = False
    settle(safe)
    safe.unlock(SECRET)
    assert safe.detail(safe.one)["tags"] == ["nog net opgeslagen"]


def test_recovery_change_and_guessing(safe):
    safe.lock()
    settle(safe)
    with pytest.raises(PlaudError, match="herstelcode klopt niet"):
        safe.recover("AAAA-BBBB", "nieuw wachtwoord")
    safe.recover(safe.code.lower().replace("-", " "), "nieuw wachtwoord")
    safe.change_password("nieuw wachtwoord", "nog een nieuw")
    for _ in range(5):
        with pytest.raises(PlaudError, match="klopt niet"):
            safe.change_password(SECRET, "maakt niet uit")
    with pytest.raises(PlaudError, match="Wacht nog"):
        safe.unlock("nog een nieuw")
    for weak in ("kort", "01-01-1980", "1234567890", "9876543210", "0612345678", "1501198012", "1980011512", "1111111111",
                 "Welkom2026!", "Accountant1", "aaaaaaaaaa"):  # fmt: skip
        with pytest.raises(PlaudError):
            vault.check_new(weak)


def test_turning_off_restores_every_file(safe, tmp_path):
    with pytest.raises(PlaudError):
        safe.unprotect("fout fout fout")
    safe.unprotect(SECRET)
    assert job(safe)["message"] == "Het wachtwoord is uitgezet"
    assert not any(vault.is_sealed(data) for data in disk(safe).values())
    assert not (safe.library.root / vault.NAME).exists()
    assert not app_module.App().locked


def test_interrupted_encryption_continues(safe):
    plain = safe.library.root / "Nieuw" / "los.ogg"
    plain.write_bytes(speech_file(3))
    os.utime(plain, (1700000000, 1700000000))
    new = app_module.App()
    new.unlock(SECRET)
    assert job(new)["message"] == "Alles is versleuteld"
    assert vault.is_sealed(plain.read_bytes()) and plain.stat().st_mtime == 1700000000


def test_lost_or_damaged_files_never_destroy_anything(safe):
    (safe.library.root / vault.NAME).unlink()
    assert app_module.App().locked  # het tweede exemplaar wordt teruggezet
    assert (safe.library.root / vault.NAME).exists()
    details = safe.library.path(safe.one).with_suffix(".json")
    broken = details.read_bytes()[:-1] + b"?"
    details.write_bytes(broken)
    assert safe.state()["recordings"]
    with pytest.raises(PlaudError, match="beschadigd"):
        safe.set_tags(safe.one, ["x"])
    assert details.read_bytes() == broken
    (safe.library.root / vault.NAME).write_text("onzin")
    safe.library.vault.copy.write_text("onzin")
    assert app_module.App().locked


def test_strong_ones_are_accepted():
    for good in ("7305918264", "paard tafel regen kaars", "fietsbel 42"):
        vault.check_new(good)


def test_orphans_survive_turning_off(safe):
    safe.library.path(safe.one).unlink()  # alleen de opname in Verkenner gewist
    safe.unprotect(SECRET)
    assert job(safe)["error"] is None
    text = safe.library.path(safe.one).with_suffix(".txt").read_bytes()
    assert not vault.is_sealed(text)


NEW = "paard tafel regen kaars"


def test_renewal_replaces_key_password_and_code(safe, tmp_path):
    before, old_code = disk(safe), safe.code
    usb = tmp_path / "usb"
    usb.mkdir()
    safe.window = Window([str(usb)], [str(usb)])
    safe.make_backup()
    job(safe)
    orphan = safe.library.root / "Nieuw" / "wees.txt"
    orphan.write_bytes(safe.library.vault.seal(b"losse tekst"))
    with pytest.raises(PlaudError, match="klopt niet"):
        safe.prepare_renewal("fout fout fout", NEW)
    times = safe.state()["recordings"][0]["time"]
    code = safe.prepare_renewal(SECRET, NEW)
    assert disk(safe)[safe.library.root / vault.NAME] == before[safe.library.root / vault.NAME]
    safe.protect(code[-4:])
    assert job(safe)["message"] == "Alles is opnieuw versleuteld"
    after = disk(safe)
    assert all(after[p] != data for p, data in before.items() if p.name != "eigen notitie.txt")
    assert "previous" not in json.loads(after[safe.library.root / vault.NAME])
    new = app_module.App()
    for action, args in (("unlock", [SECRET]), ("recover", [old_code, "nog een ander woord"])):
        assert "klopt niet" in new.call(action, args)["error"]
    new.unlock(NEW)
    assert "Geheime" in json.dumps(new.detail(safe.one)) and new.library.read(orphan) == b"losse tekst"
    assert new.state()["recordings"][0]["time"] == times

    safe.make_backup()  # andere sleutel: de vorige back-up blijft apart en heel
    assert "vorige heet nu" in job(safe)["message"]
    [aside] = [p for p in usb.iterdir() if "oud" in p.name]
    other = app_module.App()
    other.window = Window([str(aside)])
    other.choose_root()
    other.unlock(SECRET)
    assert "Geheime" in json.dumps(other.detail(safe.one))


def test_renewal_survives_a_power_cut(safe, monkeypatch):
    from plaud_sync import library

    real, count = library.write_atomic, []

    def failing(path, data):
        count.append(path)
        if len(count) == 3:
            raise OSError("stroom weg")
        real(path, data)

    code = safe.prepare_renewal(SECRET, NEW)
    monkeypatch.setattr(library, "write_atomic", failing)
    safe.protect(code[-4:])
    assert job(safe)["error"]
    monkeypatch.setattr(library, "write_atomic", real)
    assert safe.detail(safe.one)["lines"]  # half over, toch alles leesbaar
    new = app_module.App()
    new.unlock(NEW)
    assert job(new)["message"] == "Alles is opnieuw versleuteld" and not new.library.vault.renewing
    assert "Geheime" in json.dumps(new.detail(safe.one)) and new.library.audio(safe.one)


def test_backup_opens_elsewhere(safe, tmp_path, monkeypatch):
    usb = tmp_path / "usb"
    usb.mkdir()
    safe.window = Window([str(usb)])
    safe.make_backup()
    assert job(safe)["error"] is None
    monkeypatch.setenv("PLAUD_SYNC_HOME", str(tmp_path / "andere pc"))
    other = app_module.App()
    other.window = Window([str(usb / files.BACKUP_NAME)])
    other.choose_root()
    assert other.state()["locked"]
    other.unlock(SECRET)
    assert "Geheime" in json.dumps(other.detail(safe.one))
