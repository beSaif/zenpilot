"""End-to-end check of the native host in a throwaway Zen: extension -> Zen -> host -> stand-in engine, and back.

    uv run python scripts/host-e2e.py

Uses the zp-test-host profile on port 9414 (ZENPILOT_TEST_PROFILE / ZENPILOT_TEST_PORT override them),
its own config and state, and a test-only host name, so the user's Zen, settings and "zenpilot" manifest
are never touched. Installs a minimal extension with the sidebar's id as a temporary add-on, checks the
hello round trip, that the engine outlives the host, and that a second connection reuses the engine.
"""

import asyncio
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

PROFILE = os.environ.get("ZENPILOT_TEST_PROFILE", "zp-test-host")
PORT = int(os.environ.get("ZENPILOT_TEST_PORT", "9414"))
if PORT == 9222 or not PROFILE.startswith("zp-test"):
    sys.exit("Use a zp-test-* profile and a port other than 9222.")
WORK = Path(tempfile.mkdtemp(prefix="zph"))  # short, so the socket stays in STATE_DIR
os.environ["ZENPILOT_STATE"] = str(WORK / "state")
os.environ["ZENPILOT_CONFIG"] = str(WORK / "config.toml")
os.environ["ZENPILOT_KEYCHAIN"] = str(WORK / "test.keychain-db")  # never the login keychain
(WORK / "config.toml").write_text(f'prompts = false\n\n[chat]\nprofile = "{PROFILE}"\nport = {PORT}\n')

from zenpilot import enginesock, host, zen  # noqa: E402  (after the environment above)
from zenpilot.bidi import BiDi  # noqa: E402

NAME = "zenpilot_test"
BACKGROUND = """
const port = browser.runtime.connectNative("%s");
port.onMessage.addListener((m) => {
  if (m.type === "hello") port.postMessage({ type: "fake.report", id: "2", got: m });
});
port.postMessage({ type: "hello", id: "1", versions: [1, 1], ext: "0.0.1" });
"""


def write_extension() -> Path:
    ext = WORK / "extension"
    ext.mkdir()
    (ext / "manifest.json").write_text(
        json.dumps(
            {
                "manifest_version": 3,
                "name": "zenpilot host test",
                "version": "0.0.1",
                "browser_specific_settings": {"gecko": {"id": host.EXTENSION_ID, "strict_min_version": "128.0"}},
                "permissions": ["nativeMessaging"],
                "background": {"scripts": ["background.js"]},
            }
        )
    )
    (ext / "background.js").write_text(BACKGROUND % NAME)
    return ext


def write_launcher() -> Path:
    """What the manifest points at: the host, with this run's settings and the stand-in engine."""
    path = WORK / "zenpilot-host"
    env = " ".join(f"{k}={os.environ[k]}" for k in ("ZENPILOT_STATE", "ZENPILOT_CONFIG", "ZENPILOT_KEYCHAIN"))
    path.write_text(
        f"#!/bin/sh\nexport {env} ZENPILOT_FAKE_ENGINE=1\n"
        f"exec {sys.executable} -I -c 'from zenpilot.host import main; main()' \"$@\"\n"
    )
    path.chmod(0o755)
    return path


def log() -> list[dict]:
    path = enginesock.engine_dir() / "fake-engine.log"
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def host_pids() -> list[int]:
    out = subprocess.run(["/bin/ps", "-A", "-o", "pid=,command="], capture_output=True, text=True).stdout
    return [int(line.split()[0]) for line in out.splitlines() if "from zenpilot.host import main" in line]


async def wait_for(check, timeout=20.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if found := check():
            return found
        await asyncio.sleep(0.2)
    return None


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False


async def round_trip(b: BiDi, ext: Path, n: int) -> tuple[dict, list[int], str]:
    r = await b.send("webExtension.install", {"extensionData": {"type": "path", "path": str(ext)}})
    reports = await wait_for(lambda: [e for e in log() if e.get("got", {}).get("type") == "fake.report"][n:])
    if not reports:
        raise SystemExit(f"FAIL: round {n + 1}: the extension's report never reached the engine. Log: {log()}")
    return reports[0]["got"]["got"], host_pids(), r["extension"]


async def main() -> int:
    print(f"work dir {WORK}")
    if zen.MAC:
        kc = os.environ["ZENPILOT_KEYCHAIN"]
        subprocess.run(["/usr/bin/security", "create-keychain", "-p", "test", kc], check=True)
        subprocess.run(["/usr/bin/security", "unlock-keychain", "-p", "test", kc], check=True)
    manifest = host.register(write_launcher(), name=NAME)
    print(f"registered test host {manifest}")
    ext = write_extension()
    profile = zen.profile_path(PROFILE) or zen.create_profile(PROFILE)
    zen.ensure_prefs(profile, [zen.SAFE_PREF, zen.WELCOME_PREF, zen.DIALOG_PREF])
    started = zen.launch(PROFILE, PORT)
    zen_pid = zen.holder(profile)
    print(f"Zen on '{PROFILE}' port {PORT}, pid {zen_pid} ({'started' if started else 'already running'})")
    b = BiDi(f"ws://127.0.0.1:{PORT}/session")
    failed = False
    try:
        await b.connect({})
        hello, hosts, ext_id = await round_trip(b, ext, 0)
        print("extension got:", json.dumps(hello))
        engine = enginesock.running_pid()
        auth = next(e["auth"] for e in log() if "auth" in e)
        print(f"host pids {hosts} (Zen {zen_pid}); engine pid {engine}, own session: {os.getsid(engine) == engine}")
        print("engine saw auth:", json.dumps(auth))
        checks = {
            "hello reply reached the extension": hello.get("type") == "hello" and hello.get("re") == "1",
            f"host detected profile {PROFILE}": auth.get("profile") == PROFILE and hello.get("profile") == PROFILE,
            "host found the browser pid": auth.get("browser_pid") == zen_pid,
            f"chat port {PORT}, remote control on": hello.get("port") == PORT and hello.get("remote") is True,
            "keys came from the test keychain (none stored)": hello.get("has_key") is False,
        }
        await b.send("webExtension.uninstall", {"extension": ext_id})
        gone = await wait_for(lambda: not any(alive(p) for p in hosts), 10)
        checks["host exited when the extension went away"] = bool(gone)
        checks["engine survived the host"] = enginesock.running_pid() == engine and alive(engine)
        hello2, hosts2, ext_id = await round_trip(b, ext, 1)
        checks["second connection reused the engine"] = (
            hello2.get("type") == "hello"
            and enginesock.running_pid() == engine
            and sum("started" in e for e in log()) == 1
        )
        await b.send("webExtension.uninstall", {"extension": ext_id})
        await wait_for(lambda: not any(alive(p) for p in hosts2), 10)
        for what, ok in checks.items():
            print(("PASS " if ok else "FAIL ") + what)
        failed = not all(checks.values())
    finally:
        await b.close()
        if pid := enginesock.running_pid():
            os.kill(pid, signal.SIGTERM)
        if started and (pid := zen.holder(profile)):
            zen.quit_zen(pid, profile)
        host.unregister(NAME)
        if zen.MAC:
            subprocess.run(["/usr/bin/security", "delete-keychain", os.environ["ZENPILOT_KEYCHAIN"]])
        print(f"cleaned up: test manifest removed ({not manifest.exists()}), engine stopped, Zen quit: {started}")
        shutil.rmtree(WORK, ignore_errors=True)
    return 1 if failed else 0


sys.exit(asyncio.run(main()))
