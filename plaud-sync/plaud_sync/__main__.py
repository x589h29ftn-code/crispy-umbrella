from __future__ import annotations

import logging
import logging.handlers
import sys
from pathlib import Path

from .app import App
from .storage import app_dir


def _already_running() -> bool:
    if sys.platform != "win32":
        return False
    import ctypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _already_running.handle = kernel32.CreateMutexW(None, False, "PlaudSync-programma")
    return ctypes.get_last_error() == 183  # ERROR_ALREADY_EXISTS


class Bridge:
    """Het enige dat de pagina kan aanroepen."""

    def __init__(self, app: App):
        self._app = app

    def call(self, action, args=None):
        return self._app.call(action, args)


def main() -> None:
    handler = logging.handlers.RotatingFileHandler(
        app_dir() / "logboek.txt", maxBytes=500_000, backupCount=1, encoding="utf-8"
    )
    logging.basicConfig(level=logging.INFO, handlers=[handler], format="%(asctime)s %(name)s %(message)s")
    for noisy in ("httpx", "httpx2"):  # downloadadressen horen niet in het logboek
        logging.getLogger(noisy).setLevel(logging.WARNING)
    if "--zelftest" in sys.argv:
        from .selftest import run

        sys.exit(run(sys.argv[sys.argv.index("--zelftest") + 1 :]))
    if _already_running():
        return

    import webview

    app = App()
    html = (Path(__file__).parent / "ui.html").read_text("utf-8")
    app.window = webview.create_window(
        "Plaud Sync", html=html, js_api=Bridge(app), width=1180, height=760, min_size=(860, 560)
    )
    webview.start(app.start, private_mode=True)


if __name__ == "__main__":
    main()
