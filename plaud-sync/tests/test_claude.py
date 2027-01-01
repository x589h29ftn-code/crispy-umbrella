import time

import pytest

from plaud_sync import app as app_module
from plaud_sync.protocol import PlaudError


@pytest.fixture
def app(fake_claude):
    app = app_module.App()
    app.calls = fake_claude
    return app


def add(app, text="[00:00:12] Ik stuur vrijdag de facturen.", when=1790000000):
    path = app.library.add(b"OggS", when)
    path.with_suffix(".txt").write_text(text, "utf-8-sig")
    return app.library.relative(path)


def wait(app):
    deadline = time.monotonic() + 20
    while app.state()["ai"]["busy"]:
        assert time.monotonic() < deadline
        time.sleep(0.02)
    return app.state()["ai"]["error"]


def test_nothing_leaves_the_pc_without_permission(app):
    one = add(app)
    for action in (lambda: app.summarize(one, "auto"), lambda: app.mindmap(one), lambda: app.ask(one, None, "Wat?")):
        with pytest.raises(PlaudError, match="toestemming"):
            action()
    with pytest.raises(PlaudError, match="geen transcripten"):
        app.ask(None, "", "Wat?")
    app.set_sensitive(one, True)
    for action in (lambda: app.summarize(one, "auto", "", True), lambda: app.ask(one, None, "Wat?", True)):
        with pytest.raises(PlaudError, match="gevoelig"):
            action()
    with pytest.raises(PlaudError, match="geen transcripten"):
        app.ask(None, "", "Wat?", True)
    assert app.calls() == []


def test_summary_versions_and_moving_meanwhile(app, monkeypatch):
    one = add(app)
    monkeypatch.setenv("FAKE_CLAUDE", "traag")
    app.summarize(one, "klant", "", True)
    with pytest.raises(PlaudError, match="nog bezig"):
        app.mindmap(one)
    folder = app.create_folder("", "Jansen")
    [moved] = app.move([one], folder)
    monkeypatch.setenv("FAKE_CLAUDE", "")
    assert wait(app) is None
    detail = app.detail(moved)
    assert detail["summaries"][0]["style"] == "Klantgesprek"
    assert app.library.path(moved).with_suffix(".md").read_text("utf-8-sig").startswith("# Kwartaalgesprek")
    app.summarize(moved, "eigen", "alleen de btw")  # toestemming is één keer per opname genoeg
    assert wait(app) is None
    assert len(app.detail(moved)["summaries"]) == 2
    app.delete_summary(moved, app.detail(moved)["chosen"])
    assert app.detail(moved)["chosen"] == detail["chosen"]
    call = app.calls()[0]
    assert "vrijdag de facturen" in call["prompt"] and "klantdossier" in call["prompt"]
    assert "facturen" not in " ".join(call["args"])  # inhoud staat nooit in de opdrachtregel
    assert call["args"][call["args"].index("--tools") + 1] == ""
    assert call["cwd"] == []


def test_questions_use_history_and_folder(app):
    one, two, secret = add(app), add(app, "[00:00:01] De oven is geleverd.", 1790100000), add(app, "geheim", 1790200000)
    app.set_sensitive(secret, True)
    app.ask(one, None, "Wanneer komen de facturen?", True)
    assert wait(app) is None
    app.ask(one, None, "En daarna?")
    assert wait(app) is None
    assert "Wanneer komen de facturen?" in app.calls()[1]["prompt"]
    assert [t["question"] for t in app.detail(one)["chat"]] == ["Wanneer komen de facturen?", "En daarna?"]
    app.ask(None, "Nieuw", "Alles?", True)
    assert wait(app) is None
    prompt = app.calls()[2]["prompt"]
    assert "oven" in prompt and "facturen" in prompt and "geheim" not in prompt
    assert app.state()["chats"]["Nieuw"][0]["note"] == "2 gebruikt, 1 niet meegenomen"


def test_problems_are_explained(app, monkeypatch):
    one = add(app)
    for mode, message in (("oud", "te oud"), ("limiet", "session limit")):
        monkeypatch.setenv("FAKE_CLAUDE", mode)
        app.summarize(one, "kort", "", True)
        assert message in wait(app)
    monkeypatch.setenv("FAKE_CLAUDE", "traag")
    app.summarize(one, "kort")
    time.sleep(0.8)
    app.stop_claude()
    assert wait(app) == "Gestopt."
    assert app.detail(one)["summaries"] == []
    monkeypatch.setenv("FAKE_CLAUDE", "logout")
    app.check_claude()
    with pytest.raises(PlaudError, match="niet gekoppeld"):
        app.summarize(one, "kort")


def test_word_list(app):
    one = add(app, "[00:00:00] Visplanner is open.")
    app.remember(one, "visplanner", "Visionplanner")
    assert app.library.transcript(one) == "[00:00:00] Visionplanner is open.\n"
    assert app.settings.get("words")["resultaten rekening"] == "resultatenrekening"
    app.set_words("Jansen = Janssen\n\n De Vries \n=x")
    assert app.settings.get("words") == {"Jansen": "Janssen", "De Vries": "De Vries"}
    assert app_module.App().settings.get("words") == app.settings.get("words")  # aanzet komt niet terug
