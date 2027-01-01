import os
import time

import pytest
from fake_device import speech_file
from test_claude import add, app, wait  # noqa: F401

from plaud_sync import files
from plaud_sync.protocol import PlaudError, ogg_duration


class Window:
    def __init__(self, *choices):
        self.choices = list(choices)

    def create_file_dialog(self, *args, **options):
        return self.choices.pop(0)


def job(app):  # noqa: F811
    deadline = time.monotonic() + 20
    while app.state()["job"]["busy"]:
        assert time.monotonic() < deadline
        time.sleep(0.02)
    return app.state()["job"]


def test_add_existing_files(app, tmp_path):  # noqa: F811
    good, bad = tmp_path / "Gesprek Jansen.opus", tmp_path / "brief.mp3"
    good.write_bytes(speech_file(7))
    os.utime(good, (1700000000, 1700000000))
    bad.write_text("geen geluid")
    folder = app.create_folder("", "Klant")
    app.window = Window([str(bad), str(good)])
    assert app.add_files(folder)
    assert "1 van 2 niet toegevoegd: “brief.mp3”" in job(app)["error"]
    [recording] = app.state()["recordings"]
    assert recording["id"] == "Klant/Gesprek Jansen.ogg" and recording["time"] == 1700000000
    assert ogg_duration(app.library.path(recording["id"])) == pytest.approx(7, abs=0.2)
    assert good.exists()
    app.window = Window(None)
    assert app.add_files() is False


def test_backup_copies_only_changes_and_never_deletes(app, tmp_path):  # noqa: F811
    one, usb = add(app), tmp_path / "usb"
    usb.mkdir()
    app.window = Window([str(usb)], [str(usb)], [str(usb)], [str(app.library.root)], [str(app.library.root.parent)])
    app.make_backup()
    assert job(app)["message"] == "Back-up klaar: 2 bestanden bijgewerkt"
    app.make_backup()
    assert job(app)["message"] == "Back-up was al helemaal bij"
    app.library.change(one, lambda d: d.update(tags=["btw"]))
    app.library.path(one).unlink()
    app.make_backup()
    assert job(app)["message"] == "Back-up klaar: 1 bestanden bijgewerkt"
    assert (usb / files.BACKUP_NAME / one).exists()
    app.make_backup()
    assert "buiten je opnamemap" in job(app)["error"]


def test_own_summary_keeps_the_version_of_claude(app):  # noqa: F811
    one = add(app)
    app.summarize(one, "kort", "", True)
    assert wait(app) is None
    made = app.detail(one)["chosen"]
    app.write_summary(one, made, "# Beter")
    app.write_summary(one, app.detail(one)["chosen"], "# Nog beter")
    app.write_summary(one, None, "los")
    assert [(s["style"], s["text"][:12]) for s in app.detail(one)["summaries"]] == [
        ("Heel kort", "# Kwartaalge"), ("Heel kort, aangepast", "# Nog beter"), ("Zelf geschreven", "los"),
    ]  # fmt: skip
    assert app.library.path(one).with_suffix(".md").read_text("utf-8-sig") == "los"


def test_own_style(app):  # noqa: F811
    one = add(app)
    style = app.save_style(" Jaarrekening ", "Alleen de cijfers")
    assert app.state()["styles"][style] == "Jaarrekening"
    app.summarize(one, style, "", True)
    assert wait(app) is None
    assert app.detail(one)["summaries"][0]["style"] == "Jaarrekening"
    assert "Alleen de cijfers" in app.calls()[0]["prompt"]
    app.delete_style("Jaarrekening")
    with pytest.raises(PlaudError):
        app.summarize(one, style)


def test_actions(app):  # noqa: F811
    one = add(app)
    app.save_action(one, {"text": "facturen sturen", "who": "", "due": ""})
    app.set_sensitive(one, True)
    with pytest.raises(PlaudError, match="gevoelig"):
        app.find_actions(one, True)
    app.set_sensitive(one, False)
    with pytest.raises(PlaudError, match="toestemming"):
        app.find_actions(one)
    app.find_actions(one, True)
    assert wait(app) is None
    found = app.state()["recordings"][0]["actions"]
    assert [(a["text"], a["who"], a["due"]) for a in found] == [
        ("facturen sturen", "", ""), ("Aftrek nakijken", "", ""), ("Bellen", "Otto", ""),
    ]  # fmt: skip
    app.save_action(one, {**found[0], "done": True})
    app.delete_action(one, found[1]["id"])
    assert [a["done"] for a in app.detail(one)["actions"]] == [True, False]
    assert app.search("bellen") == [one]
