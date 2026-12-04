import os
import tempfile
from pathlib import Path

# Before zenpilot is imported, which reads these: a test that loads the config without faking it
# writes the default file, and that must never be the user's.
_scratch = Path(tempfile.mkdtemp(prefix="zenpilot-tests-"))
os.environ.setdefault("ZENPILOT_CONFIG", str(_scratch / "config.toml"))
os.environ.setdefault("ZENPILOT_STATE", str(_scratch / "state"))

import pytest  # noqa: E402

from zenpilot import safety  # noqa: E402


@pytest.fixture(autouse=True)
def state_dir(tmp_path, monkeypatch):
    """Tab ids and site grants go to a temp folder, never the user's."""
    monkeypatch.setattr(safety, "STATE_DIR", tmp_path / "state")
    return tmp_path / "state"


@pytest.fixture(autouse=True)
def no_windows_popups(monkeypatch):
    """Tests fake the platform's popups themselves: never show a real WinForms window on a Windows machine."""
    from zenpilot import dialogs

    monkeypatch.setattr(dialogs, "WINDOWS", False)


@pytest.fixture
def symlinks(tmp_path):
    """Skip a test that makes symlinks where this user can't (Windows without Developer Mode)."""
    try:
        (tmp_path / ".can-symlink").symlink_to(tmp_path)
    except OSError:
        pytest.skip("making symlinks needs Developer Mode or admin rights on Windows")
    (tmp_path / ".can-symlink").unlink()
