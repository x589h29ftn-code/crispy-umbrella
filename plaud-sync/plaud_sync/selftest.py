"""Controle van het gebouwde Windows-programma: Syncer.exe --zelftest <uitslag.txt> <spraak.wav>

Draait bij elke build. Controleert wat alleen in de echte .exe te zien is: de sleutelkluis, het
Bluetooth-onderdeel, de spraak- en sprekerherkenning, Claude Code, het venster en de inlogcode.
"""

from __future__ import annotations

import asyncio
import http.server
import io
import os
import threading
import time
import traceback
from pathlib import Path


def _check_keys() -> str:
    from . import storage

    storage.save_keys({"geheim": "é" * 3000})
    assert storage.load_keys() == {"geheim": "é" * 3000}
    assert "geheim" not in (storage.app_dir() / "keys.bin").read_bytes().decode("latin-1")
    (storage.app_dir() / "keys.bin").unlink()
    return "versleuteld opgeslagen"


def _check_bluetooth() -> str:
    from . import bluetooth
    from .protocol import PlaudError

    try:
        return f"gevonden: {asyncio.run(bluetooth.find(None, rounds=1, timeout=3))[1]}"
    except PlaudError as e:
        return str(e)


def _check_speech(source: Path) -> str:
    from . import files
    from .app import App

    app = App()
    app.settings.set("language", "en")
    quality = os.environ.get("PLAUD_TEST_QUALITY") or "fast"
    app.settings.set("quality", quality)
    target = app.library.root / "Nieuw" / "test.ogg"
    files.to_ogg(source, target, lambda done: None)
    assert app.transcribe_next(), "niets te transcriberen"
    text = app.library.transcript("Nieuw/test.ogg")
    assert text and "invoice" in text.lower(), f"onverwachte tekst: {text!r} {app._text}"
    assert "Spreker 1: " in text, f"geen sprekers herkend: {text!r}"
    from . import sound, vaktermen

    level, sound.level = sound.level, lambda samples: samples
    plain = app.transcriber.transcribe(io.BytesIO(app.library.audio("Nieuw/test.ogg")), "en", quality, lambda *_: None, vaktermen.hints(app.settings.get("words")))
    sound.level = level
    text += "\n      zonder harder zetten: " + " ".join(line["text"] for line in plain)
    from faster_whisper.audio import decode_audio

    from .speakers import find_turns

    samples = decode_audio(str(target))
    found = {t: len({turn[2] for turn in find_turns(samples, threshold=t)}) for t in (0.6, 0.7, 0.8)}
    asked = [(round(a, 1), round(b, 1), who) for a, b, who in find_turns(samples, 2)]
    assert len({who for _, _, who in asked}) == 2, f"twee sprekers gevraagd: {asked}"
    return f"{text.strip()}\n      sprekers per drempel {found}; met twee opgegeven {asked}"


def _check_claude() -> str:
    """Op de bouwserver is niemand ingelogd; we verwachten dus precies die melding van Claude Code."""
    from .claude import Claude
    from .protocol import PlaudError

    claude = Claude()
    status = claude.status()
    assert status["installed"], "Claude Code niet gevonden"
    if status["linked"]:
        return "ingelogd"
    try:
        claude.ask("Zeg hallo.\n", lambda text: None)
    except PlaudError as e:
        assert "niet (meer) ingelogd" in str(e), str(e)
        return "gevonden, nog niet ingelogd"
    raise AssertionError("antwoord zonder inlog")


def _check_password() -> str:
    """Zelfde programma, nu met wachtwoord: de bestanden zijn onleesbaar en na ontgrendelen weer terug."""
    from .app import App

    app = App()
    text, audio = app.library.transcript("Nieuw/test.ogg"), app.library.audio("Nieuw/test.ogg")
    code = app.prepare_password("een lang wachtwoord")
    app.protect(code[-4:])
    while app._job["busy"]:
        time.sleep(0.1)
    assert not app._job["error"], app._job
    for file in (app.library.root / "Nieuw").iterdir():
        assert file.read_bytes().startswith(b"SYNCER1"), file
    app = App()
    assert app.state()["locked"] and "error" in app.call("detail", ["Nieuw/test.ogg"])
    start = time.monotonic()
    app.unlock("een lang wachtwoord")
    took = time.monotonic() - start
    assert (app.library.transcript("Nieuw/test.ogg"), app.library.audio("Nieuw/test.ogg")) == (text, audio)
    app.unprotect("een lang wachtwoord")
    while app._job["busy"]:
        time.sleep(0.1)
    assert (app.library.root / "Nieuw/test.ogg").read_bytes() == audio and not app._job["error"], app._job
    return f"versleuteld, ontgrendeld in {took:.1f} s en weer uitgezet"


def _check_word() -> str:
    from . import files
    from .storage import app_dir

    target = app_dir() / "test.docx"
    action = {"text": "Factuur sturen", "who": "Otto", "due": "2026-10-02", "done": False}
    files.word(target, "Test", "nu", "# Kop\n- **punt**", [action], [{"at": None, "speaker": None, "text": "hallo"}])
    return f"document van {target.stat().st_size} bytes"


class _LoginPage(http.server.BaseHTTPRequestHandler):
    """Werkt als inloggen met Apple: een venstertje meldt iets terug, pas daarna volgt de inlogcode."""

    PAGES = {
        "/": b"<script>onmessage = () => location = '/klaar'; open('/venstertje', 'x', 'width=400,height=300')</script>",
        "/venstertje": b"<script>opener.postMessage('ok', '*'); close()</script>",
        "/klaar": b"<h1>ingelogd</h1>",
    }

    def do_GET(self):  # noqa: N802
        self.send_response(200)
        if self.path == "/klaar":
            self.send_header("Set-Cookie", "pld_ut=test-code; HttpOnly; Path=/")
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(self.PAGES.get(self.path, b""))

    def log_message(self, *args):
        pass


def _check_window() -> str:
    import webview

    from .__main__ import Bridge
    from .app import App, allow_popups, login_cookie

    allow_popups()
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _LoginPage)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    html = (Path(__file__).parent / "ui.html").read_text("utf-8")
    window = webview.create_window("Syncer", html=html, js_api=Bridge(App()))
    found: dict = {}

    def probe() -> None:
        try:
            deadline = time.monotonic() + 40
            while time.monotonic() < deadline and not found.get("mappen"):
                found["mappen"] = window.evaluate_js("document.querySelectorAll('.folder').length")
                time.sleep(0.5)
            login = webview.create_window("Inloggen", f"http://127.0.0.1:{server.server_port}/")
            while time.monotonic() < deadline and not found.get("code"):
                found["code"] = login_cookie(login)
                time.sleep(0.5)
            login.clear_cookies()
            login.destroy()
        finally:
            window.destroy()

    webview.start(probe, private_mode=True)
    assert (found.get("mappen") or 0) >= 2, f"de interface laadt niet: {found}"
    assert found.get("code") == "test-code", f"de inlogcode is niet leesbaar: {found}"
    return "venster, koppeling, inlogvenstertje en inlogcode werken"


def run(args: list[str]) -> int:
    report, speech = Path(args[0]), Path(args[1])
    failed = 0
    lines = []
    checks = {
        "sleutels": _check_keys,
        "bluetooth": _check_bluetooth,
        "spraak": lambda: _check_speech(speech),
        "wachtwoord": _check_password,
        "word": _check_word,
        "claude": _check_claude,
        "venster": _check_window,
    }
    for name, check in checks.items():
        try:
            lines.append(f"OK    {name}: {check()}")
        except Exception:
            failed += 1
            lines.append(f"FOUT  {name}:\n{traceback.format_exc()}")
        report.write_text("\n".join(lines), "utf-8")
    return 1 if failed else 0
