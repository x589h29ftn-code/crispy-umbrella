"""Bedient de echte interface in een browser, met de echte App en een nep-recorder erachter."""

import asyncio
import io
import time
from pathlib import Path

import pytest

sync_api = pytest.importorskip("playwright.sync_api")
av = pytest.importorskip("av")

from fake_device import encrypt_recording  # noqa: E402
from test_recorder import linked  # noqa: E402, F401

UI = Path(__file__).parent.parent / "plaud_sync" / "ui.html"


def speech_file(seconds: int) -> bytes:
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


@pytest.fixture
def recordings(keys):
    audio = speech_file(20)
    return {1790000000 + i * 86400: encrypt_recording(audio, keys[1]) for i in range(4)}


@pytest.fixture
def page(linked):  # noqa: F811
    with sync_api.sync_playwright() as play:
        try:
            browser = play.chromium.launch()
        except sync_api.Error:
            browser = play.chromium.launch(executable_path="/opt/pw-browsers/chromium")
        page = browser.new_page(viewport={"width": 1180, "height": 720}, locale="nl-NL")
        page.errors = []
        page.on("pageerror", lambda e: page.errors.append(str(e)))
        page.expose_function("pyCall", lambda action, args: linked[0].call(action, args))
        page.add_init_script("window.pywebview = {api: {call: (a, b) => window.pyCall(a, b)}}")
        page.goto("about:blank")
        yield page
        browser.close()
        assert page.errors == []


def show(page):
    page.evaluate("window.pywebview = {api: {call: (a, b) => window.pyCall(a, b)}}")
    page.set_content(UI.read_text("utf-8"))


def test_organise_recordings(page, linked, monkeypatch, tmp_path):  # noqa: F811
    app, device = linked

    class Whisper:
        def transcribe(self, path, language, quality, status):
            return "[00:00:00] Goedemiddag, we bespreken de btw-aangifte.\n[00:00:12] <b>Akkoord</b>\n"

    app.transcriber = Whisper()
    show(page)
    page.click("#sync")
    page.wait_for_selector(".item >> nth=3")
    page.wait_for_function("document.querySelector('#job-sync span').textContent.startsWith('4 nieuwe opnames')")
    while app.transcribe_next():
        pass
    page.wait_for_function("document.body.textContent.split('Transcript klaar').length > 4")

    # Map maken en een opname erheen slepen
    page.click("#new-folder")
    page.fill("#dialog input", "Bakkerij Jansen")
    page.keyboard.press("Enter")
    page.wait_for_selector(".folder.on >> text=Bakkerij Jansen")
    page.click("text=Alle opnames")
    first = page.locator(".item").first
    name = first.locator("strong").text_content()
    first.click()
    page.wait_for_function("document.querySelector('#audio').duration > 19")
    page.evaluate("window.src = document.querySelector('#audio').src")
    first.drag_to(page.locator(".folder", has_text="Bakkerij Jansen"))
    page.wait_for_function("document.querySelector('#move').value === 'Bakkerij Jansen'")
    assert (app.library.root / "Bakkerij Jansen" / f"{name}.ogg").exists()
    assert (app.library.root / "Bakkerij Jansen" / f"{name}.txt").exists()
    assert page.evaluate("document.querySelector('#audio').src === window.src")  # speelt door

    # Naam wijzigen; tekst uit een opname wordt nooit als HTML uitgevoerd
    page.fill("#title", "Jaargesprek")
    page.keyboard.press("Enter")
    page.wait_for_selector(".item.on >> text=Jaargesprek")
    assert (app.library.root / "Bakkerij Jansen" / "Jaargesprek.txt").exists()
    page.wait_for_selector(".line >> text=<b>Akkoord</b>")
    page.click(".line:nth-child(2) button")
    page.wait_for_function("document.querySelector('#audio').currentTime >= 12")
    page.wait_for_selector(".line.now >> text=Akkoord")

    # Meerdere tegelijk via het keuzemenu
    page.click(".folder >> text=Nieuw")
    page.locator(".item").nth(0).click()
    page.locator(".item").nth(1).click(modifiers=["Control"])
    page.select_option("#move", "Bakkerij Jansen")
    page.wait_for_function("document.querySelectorAll('.item').length === 1")
    assert len(list((app.library.root / "Bakkerij Jansen").glob("*.ogg"))) == 3

    page.fill("#search", "btw jaargesprek")
    page.wait_for_selector("text=Zoekresultaten (1)")
    page.click(".item")
    page.wait_for_selector(".line >> text=btw-aangifte")
    page.screenshot(path=tmp_path / "ui.png")
    page.fill("#search", "")

    # Een volle map kan niet weg
    page.hover(".folder >> text=Bakkerij Jansen")
    page.click("[aria-label='Map Bakkerij Jansen aanpassen']")
    page.click("dialog >> text=Verwijderen")
    page.wait_for_selector("#dialog >> text=Alleen een lege map kan weg")


def test_welcome_and_unbound_recorder(page, linked):  # noqa: F811
    app, device = linked
    keys, app.keys = app.keys, None
    show(page)
    page.wait_for_selector("text=Koppel je Note Pro")
    assert page.is_disabled("#sync")
    app.keys, device.public_pem = keys, None
    page.click("#sync:enabled")
    page.wait_for_selector("#dialog >> text=Recorder nu koppelen?")
    assert device.public_pem is None
    page.click("#dialog >> text=Koppelen >> visible=true >> nth=-1")
    page.wait_for_selector(".item >> nth=3")
    assert device.public_pem == keys["public_key"]
