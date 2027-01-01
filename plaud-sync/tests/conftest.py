import pytest
from fake_device import make_keys


@pytest.fixture(scope="session")
def keys():
    return make_keys()


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("PLAUD_SYNC_HOME", str(tmp_path / "app"))
    monkeypatch.setattr("plaud_sync.vault.COST", 2**10)  # anders duurt elke test seconden
    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path / "home")
    return tmp_path


@pytest.fixture
def fake_claude(monkeypatch, tmp_path):
    """Claude Code nagebootst; bewaart wat er is meegestuurd."""
    import json
    import sys
    from pathlib import Path

    from plaud_sync import claude

    log = tmp_path / "claude-oproepen.jsonl"
    script = Path(__file__).parent / "fake_claude.py"
    monkeypatch.setenv("FAKE_CLAUDE_LOG", str(log))
    monkeypatch.setattr(claude.Claude, "command", lambda self: [sys.executable, str(script)])
    return lambda: [json.loads(line) for line in log.read_text("utf-8").splitlines()] if log.exists() else []
