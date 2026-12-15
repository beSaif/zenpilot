"""End-to-end check of the whole sidebar: real extension -> Zen -> host -> chat engine -> model -> Zen.

    uv run python scripts/sidebar-e2e.py                            # Sonnet on your API key (the default)
    uv run python scripts/sidebar-e2e.py --provider claude-code     # your Claude plan: slower, longer waits

The key comes from ANTHROPIC_API_KEY, else from the one the sidebar stored in your keychain (macOS may
ask once to let `security` read it).

Two throwaway Zens: the sidebar runs in zp-test-e2e-ui (port 9421) and the engine works in
zp-test-e2e-work (port 9422), because this script and the engine can't share one Zen's BiDi session.
Its own config, state, keychain file and a test-only host name ("zenpilot_e2e"), so the user's Zen,
settings, keychain and "zenpilot" manifest are never touched. Goes through onboarding (key.set when a key
is given), runs a read task, then a form submit that the effect gate stops: the approval card is
accepted in the sidebar and the order is sent once by the replay.
"""

import asyncio
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

UI, UI_PORT = "zp-test-e2e-ui", 9421
WORK, WORK_PORT = "zp-test-e2e-work", 9422
PROVIDER = sys.argv[sys.argv.index("--provider") + 1] if "--provider" in sys.argv else "anthropic"
KEY = os.environ.pop("ANTHROPIC_API_KEY", "")
if PROVIDER == "anthropic" and not KEY:  # the key the sidebar saved (service zenpilot, account anthropic)
    found = subprocess.run(
        ["/usr/bin/security", "find-generic-password", "-s", "zenpilot", "-a", "anthropic", "-w"],
        capture_output=True,
        text=True,
    )
    KEY = found.stdout.strip() if found.returncode == 0 else ""
if PROVIDER == "anthropic" and not KEY:
    sys.exit("No Anthropic key: set ANTHROPIC_API_KEY or save one in the sidebar, or pass --provider claude-code.")
SLOW = 2.5 if PROVIDER == "claude-code" else 1  # the Claude plan can take 2 min on a task Sonnet does in 30 s
ID = "sidebar@zenpilot.codesaif.dev"
UUID = str(uuid.UUID("5e1d0b7a-2c3f-4d8e-9a6b-7c1f0e2d3a4c"))
NAME = "zenpilot_e2e"
DIR = Path(tempfile.mkdtemp(prefix="zpe"))  # short, so the socket stays in STATE_DIR
os.environ["ZENPILOT_STATE"] = str(DIR / "state")
os.environ["ZENPILOT_CONFIG"] = str(DIR / "config.toml")
os.environ["ZENPILOT_KEYCHAIN"] = str(DIR / "test.keychain-db")
os.environ["MOZ_REMOTE_ALLOW_SYSTEM_ACCESS"] = "1"  # to drive the sidebar page; these test Zens only
(DIR / "config.toml").write_text(
    f'prompts = false\nallowlist = ["example.com", "httpbin.org"]\n\n[chat]\nprofile = "{WORK}"\nport = {WORK_PORT}\n'
)
(DIR / "state/engine").mkdir(parents=True, mode=0o700)  # the default is hands-off; this run checks the approval card
(DIR / "state/engine/settings.json").write_text('{"ask_before": "sending"}')

from zenpilot import enginesock, host, zen  # noqa: E402  (after the environment above)
from zenpilot.bidi import BiDi  # noqa: E402

REPO = Path(__file__).resolve().parent.parent
JS_HELPERS = """
window.__click = (t, scope) => {
  const root = scope ? document.querySelector(scope) : document;
  const el = [...root.querySelectorAll("button, a, summary")].find((b) => b.textContent.includes(t) && !b.disabled);
  if (!el) throw new Error("no button: " + t);
  el.click();
  return el.textContent;
};
window.__has = (t) => document.body.innerText.includes(t);
window.__send = (t) => { const ta = document.querySelector('textarea'); ta.value = t;
  ta.dispatchEvent(new Event('input')); document.querySelector('.send').click(); };
"""


def extension() -> Path:
    """The real extension (dev build), with the native host name changed to the test one."""
    ext = DIR / "extension"
    shutil.copytree(REPO / "extension", ext)
    bg = ext / "background.js"
    bg.write_text(bg.read_text().replace('const HOST = "zenpilot";', f'const HOST = "{NAME}";'))
    return ext


def launcher() -> Path:
    path = DIR / "zenpilot-host"
    env = " ".join(f"{k}={os.environ[k]}" for k in ("ZENPILOT_STATE", "ZENPILOT_CONFIG", "ZENPILOT_KEYCHAIN"))
    path.write_text(
        f"#!/bin/sh\nexport {env}\nexec {sys.executable} -I -c 'from zenpilot.cli import main; main()' host \"$@\"\n"
    )
    path.chmod(0o755)
    return path


def prepare(name: str, extra: list) -> Path:
    profile = zen.profile_path(name) or zen.create_profile(name)
    zen.ensure_prefs(profile, [zen.SAFE_PREF, zen.WELCOME_PREF, zen.DIALOG_PREF, *extra])
    return profile


async def main() -> int:
    print(f"work dir {DIR}, provider {PROVIDER}")
    kc = os.environ["ZENPILOT_KEYCHAIN"]
    subprocess.run(["/usr/bin/security", "create-keychain", "-p", "test", kc], check=True)
    subprocess.run(["/usr/bin/security", "unlock-keychain", "-p", "test", kc], check=True)
    manifest = host.register(launcher(), name=NAME)
    ui_profile = prepare(UI, [("extensions.webextensions.uuids", json.dumps(json.dumps({ID: UUID})))])
    work_profile = prepare(WORK, [])
    started = [p for n, port, p in ((UI, UI_PORT, ui_profile), (WORK, WORK_PORT, work_profile)) if zen.launch(n, port)]
    b = BiDi(f"ws://127.0.0.1:{UI_PORT}/session")
    checks: dict[str, bool] = {}
    try:
        await b.connect({})
        await b.send("webExtension.install", {"extensionData": {"type": "path", "path": str(extension())}})
        await asyncio.sleep(1.5)
        ctx = (await b.send("browsingContext.getTree", {"maxDepth": 0}, timeout=60))["contexts"][0]["context"]
        await b.send("browsingContext.setViewport", {"context": ctx, "viewport": {"width": 300, "height": 700}})

        async def js(expr: str):
            res = await b.send(
                "script.evaluate",
                {"expression": expr, "target": {"context": ctx}, "awaitPromise": True, "resultOwnership": "none"},
            )
            if res.get("type") == "exception":
                raise RuntimeError(f"{expr}: {res['exceptionDetails'].get('text')}")
            return res["result"].get("value")

        async def until(text: str, timeout: float = 60) -> bool:
            for _ in range(int(timeout * SLOW * 4)):
                if await js(f"window.__has({json.dumps(text)})"):
                    return True
                await asyncio.sleep(0.25)
            print("  page:", (await js("document.body.innerText"))[-800:].replace("\n", " | "))
            return False

        async def click(text: str, scope: str | None = None) -> None:
            await js(f"window.__click({json.dumps(text)}, {json.dumps(scope)})")
            await asyncio.sleep(0.4)

        await b.send(
            "browsingContext.navigate",
            {"context": ctx, "url": f"moz-extension://{UUID}/sidebar.html", "wait": "complete"},
        )
        await asyncio.sleep(1)
        await js(JS_HELPERS)

        # Onboarding against the real helper.
        await click("Get started")
        checks["helper found through native messaging"] = await until("Helper found", 30)
        await click("Continue")
        checks["works in this window"] = await until("zenpilot works right here")
        await click("Continue")
        if await until("Pick the AI", 10) is False and await js("window.__has('Restart Zen')"):
            await click("Later, before my first task")
        if PROVIDER == "anthropic":
            await click("Claude, with an Anthropic key")
            await js(f"document.querySelector('input[type=password]').value = {json.dumps(KEY)}")
        else:
            await click("Claude, with your Claude plan")
        await click("Start", "main")
        checks["onboarding finished"] = await until("What should zenpilot do?", 20)
        stored = (
            subprocess.run(
                ["/usr/bin/security", "find-generic-password", "-s", "zenpilot", "-a", "anthropic", kc],
                capture_output=True,
            ).returncode
            == 0
        )
        if PROVIDER == "anthropic":
            checks["key.set stored the key in the (test) keychain"] = stored

        # 0: text selected in the work Zen goes with the message. Set up before the engine holds that Zen:
        # one BiDi session per Zen. The text is made up, so only the selection can tell the model it.
        w = BiDi(f"ws://127.0.0.1:{WORK_PORT}/session")
        try:
            await w.connect({})
            wctx = (await w.send("browsingContext.getTree", {"maxDepth": 0}, timeout=60))["contexts"][0]["context"]
            await w.send(
                "browsingContext.navigate", {"context": wctx, "url": "https://example.com/", "wait": "complete"}
            )
            selected = await w.send(
                "script.evaluate",
                {
                    "expression": "const h = document.createElement('p'); h.textContent = 'Saffron otter 42'; "
                    "const v = document.createElement('p'); v.textContent = 'Velvet heron 77'; "
                    "document.body.prepend(h, v); "
                    "getSelection().selectAllChildren(h)",
                    "target": {"context": wctx},
                    "awaitPromise": False,
                },
            )
            if selected.get("type") == "exception":
                raise RuntimeError(f"selecting text failed: {selected['exceptionDetails'].get('text')}")
        finally:
            await w.close()
        await asyncio.sleep(
            1
        )  # Zen ends this session a moment after the close; the engine's peek can't connect till then
        await js("document.querySelector('textarea').dispatchEvent(new FocusEvent('focus'))")
        checks["selection: chip shows the text selected in Zen"] = await until("Your selection", 20) and await until(
            "Saffron otter 42", 5
        )
        if not checks["selection: chip shows the text selected in Zen"]:
            print("  selection.get:", await js("request({type: 'selection.get'}, 6000).then((r) => JSON.stringify(r))"))
        await js("window.__send('Repeat the text I selected, word for word. Do not open or read any page.')")
        checks["selection: quoted on the sent message"] = bool(
            await js("document.querySelector('.msg.user .quote')?.textContent === 'Saffron otter 42'")
        )
        for _ in range(240):
            if not await js("ui.chat.running"):
                break
            await asyncio.sleep(0.5)
        checks["selection: the model saw it"] = bool(
            await js("[...document.querySelectorAll('.msg.bot')].some((m) => m.innerText.includes('Saffron otter 42'))")
        )
        await js("document.getElementById('newBtn').click()")
        await asyncio.sleep(0.5)

        # 0b: "This page" sends the tab the user is on. Only the page has 'Velvet heron 77'.
        await js("document.querySelector('textarea').dispatchEvent(new FocusEvent('focus'))")
        checks["page: chip offers the tab the user is on"] = await until("This page", 20)
        await js("document.querySelector('.composer .pg').click()")
        await js(
            'window.__send(\'On the page I sent, what line comes right after "Saffron otter 42"? '
            "Answer from the page I sent, word for word, without using any tools.')"
        )
        checks["page: noted on the sent message"] = await until("With this page: Example Domain", 10)
        for _ in range(240):
            if not await js("ui.chat.running"):
                break
            await asyncio.sleep(0.5)
        checks["page: the model saw it"] = bool(
            await js("[...document.querySelectorAll('.msg.bot')].some((m) => m.innerText.includes('Velvet heron 77'))")
        )
        await js("document.getElementById('newBtn').click()")
        await asyncio.sleep(0.5)

        # 1: a read task.
        await js("window.__send('Open https://example.com and tell me its main heading, word for word.')")
        checks["read task: steps shown"] = await until("example.com", 60)
        checks["read task: answer streamed"] = await until("Example Domain", 120)
        for _ in range(240):  # the turn ends after the answer streams
            if not await js("ui.chat.running"):
                break
            await asyncio.sleep(0.5)
        checks["read task: turn ended"] = not await js("ui.chat.running")
        if not checks["read task: turn ended"]:
            print("  page:", (await js("document.body.innerText"))[-800:].replace("\n", " | "))
            raise RuntimeError("the read task never ended")

        # 2: a form submit, stopped by the effect gate, approved in the sidebar, sent once by the replay.
        await js("document.getElementById('newBtn').click()")
        await asyncio.sleep(0.5)
        await js(
            "window.__send('On https://httpbin.org/forms/post enter Sam as the customer name, choose a large pizza, "
            "and submit the order. Then tell me the custname the response echoes back.')"
        )
        checks["gate: approval card in the sidebar"] = await until("httpbin.org", 120) and await until("Send", 120)
        if checks["gate: approval card in the sidebar"]:
            for label in ("Send it", "Allow", "Approve"):
                try:
                    await click(label, "main")
                    break
                except RuntimeError:
                    continue
        checks["gate: replayed order echoed Sam"] = await until('"Sam"', 120) or await until("Sam", 5)
        await asyncio.sleep(2)
        checks["cost or plan shown"] = await js("/\\$\\d|Claude plan/.test(document.querySelector('footer').innerText)")
        return 0 if all(checks.values()) else 1
    finally:
        for what, ok in checks.items():
            print(("PASS " if ok else "FAIL ") + what)
        try:
            await b.send("webExtension.uninstall", {"extension": ID})
        except Exception:
            pass
        await b.close()
        if pid := enginesock.running_pid():
            os.kill(pid, signal.SIGTERM)
            await asyncio.sleep(2)
        for profile in started:
            if pid := zen.holder(profile):
                try:
                    zen.quit_zen(pid, profile)
                except zen.ZenError:
                    zen.quit_zen(pid, profile)
        host.unregister(NAME)
        subprocess.run(["/usr/bin/security", "delete-keychain", kc])
        print(f"cleaned up: test manifest removed ({not manifest.exists()}), engine stopped, test Zens quit")
        shutil.rmtree(DIR, ignore_errors=True)


sys.exit(asyncio.run(main()))
