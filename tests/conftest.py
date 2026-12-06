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
def no_navigation_guard(request, monkeypatch):
    """Most tests fake only the BiDi calls they're about, so the navigation guard's intercepts are left out.

    Tests marked real_guard keep it.
    """
    if request.node.get_closest_marker("real_guard"):
        return

    from contextlib import asynccontextmanager

    from zenpilot.browser import Browser

    @asynccontextmanager
    async def unguarded(self, context, every_tab=False):
        yield

    monkeypatch.setattr(Browser, "_guarding", unguarded)


@pytest.fixture(autouse=True)
def zen_in_front(request, monkeypatch):
    """Unit tests see Zen as the app in front, whatever app is in front while they run. Integration tests ask."""
    if request.node.get_closest_marker("integration"):
        return
    from zenpilot import browser

    monkeypatch.setattr(browser, "frontmost", lambda pid: True)
