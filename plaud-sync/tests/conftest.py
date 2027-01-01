import pytest
from fake_device import make_keys


@pytest.fixture(scope="session")
def keys():
    return make_keys()


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("PLAUD_SYNC_HOME", str(tmp_path / "app"))
    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path / "home")
    return tmp_path
