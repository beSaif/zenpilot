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
def native_hosts(tmp_path, monkeypatch):
    """Native messaging manifests and the .pkg helper's folder in temp folders, never the user's."""
    from zenpilot import host, keychain, updater

    monkeypatch.setattr(host, "manifest_dir", lambda: tmp_path / "NativeMessagingHosts")
    monkeypatch.setattr(updater, "BUNDLE", tmp_path / "helper")
    # Keys go to the 0600 file in the temp STATE_DIR, never the login keychain or Secret Service.
    monkeypatch.setattr(keychain, "MAC", False)
    monkeypatch.setattr(keychain, "_secret_tool", lambda: None)
    return tmp_path / "NativeMessagingHosts"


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


def pytest_collection_modifyitems(config, items):
    """Live tests run only against a test Zen named in ZENPILOT_TEST_PORT, never 9222: a plain
    `pytest` must not drive the Zen you browse with. scripts/live-test.sh sets it."""
    port = os.environ.get("ZENPILOT_TEST_PORT", "")
    if port.isdigit() and int(port) != 9222:
        return
    skip = pytest.mark.skip(reason="live test: run scripts/live-test.sh (a zp-test-* Zen, not port 9222)")
    for item in items:
        if item.get_closest_marker("integration"):
            item.add_marker(skip)


@pytest.fixture(autouse=True)
def zen_in_front(request, monkeypatch):
    """Unit tests see Zen as the app in front, whatever app is in front while they run. Integration tests ask."""
    if request.node.get_closest_marker("integration"):
        return
    from zenpilot import browser

    monkeypatch.setattr(browser, "frontmost", lambda pid: True)
