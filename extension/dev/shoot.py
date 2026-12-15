"""Exit check for the sidebar: load the dev build into a test Zen, run the fake-engine flow end to end,
and screenshot each screen.

Run from the repo: uv run python extension/dev/shoot.py OUT_DIR [--profile zp-test-ext] [--port 9413] [--dark] [--keep]
[--float]

--float shoots the floating panel instead: float.js drawn over dev/float-fixture.html, served from
127.0.0.1 (the prototype's web_accessible_resources match), at 1280x800.

Uses its own throwaway profile and port, never the browser you use, and its own ZENPILOT_CONFIG and
ZENPILOT_STATE. The sidebar page is opened in a tab at sidebar width, because BiDi can't reach the
sidebar panel itself; that needs MOZ_REMOTE_ALLOW_SYSTEM_ACCESS=1, set here for this Zen only.
"""

import asyncio
import base64
import functools
import http.server
import json
import os
import sys
import tempfile
import threading
import uuid
from pathlib import Path

ID = "sidebar@zenpilot.codesaif.dev"
EXT = Path(__file__).resolve().parent.parent
UUID = str(uuid.UUID("5e1d0b7a-2c3f-4d8e-9a6b-7c1f0e2d3a4b"))  # fixed moz-extension:// host, set by pref below

args = sys.argv[1:]
OUT = Path(args[0]) if args and not args[0].startswith("--") else Path("ext-shots")
NAME = args[args.index("--profile") + 1] if "--profile" in args else "zp-test-ext"
PORT = int(args[args.index("--port") + 1]) if "--port" in args else 9413
FLOAT = "--float" in args
THEME = "0" if "--dark" in args else "1"  # layout.css.prefers-color-scheme.content-override: 0 dark, 1 light
if not NAME.startswith("zp-test") or PORT == 9222:
    sys.exit("use a zp-test-* profile and a test port")
os.environ["MOZ_REMOTE_ALLOW_SYSTEM_ACCESS"] = "1"
os.environ.setdefault("ZENPILOT_STATE", tempfile.mkdtemp())
os.environ.setdefault("ZENPILOT_CONFIG", str(Path(tempfile.mkdtemp()) / "config.toml"))

from zenpilot import zen  # noqa: E402  (after the env above, which zenpilot reads at import)
from zenpilot.bidi import BiDi  # noqa: E402

# Click the first button or link whose text contains `t` (optionally inside `scope`).
JS_HELPERS = """
window.__click = (t, scope) => {
  const root = scope ? document.querySelector(scope) : document;
  const el = [...root.querySelectorAll("button, a, summary")].find((b) => b.textContent.includes(t) && !b.disabled);
  if (!el) throw new Error("no button: " + t);
  el.click();
  return el.textContent;
};
window.__has = (t) => document.body.innerText.includes(t);
"""


async def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    profile = zen.profile_path(NAME) or zen.create_profile(NAME)
    uuids = json.dumps(json.dumps({ID: UUID}))
    zen.ensure_prefs(
        profile,
        [
            zen.SAFE_PREF,
            zen.WELCOME_PREF,
            zen.DIALOG_PREF,
            ("extensions.webextensions.uuids", uuids),
            ("sidebar.position_start", "false"),  # sidebar on the right, as the user wants it
            ("layout.css.prefers-color-scheme.content-override", THEME),
        ],
    )
    started = zen.launch(NAME, PORT)
    b = BiDi(f"ws://127.0.0.1:{PORT}/session")
    shots: list[Path] = []
    try:
        await b.connect({})
        try:
            await b.send("webExtension.uninstall", {"extension": ID})
        except Exception:
            pass
        r = await b.send("webExtension.install", {"extensionData": {"type": "path", "path": str(EXT)}})
        print("installed:", r["extension"])
        await asyncio.sleep(1.5)
        # A Zen that has just started may not answer this at first; reuse its first tab instead.
        tree = await b.send("browsingContext.getTree", {"maxDepth": 0}, timeout=60)
        ctx = tree["contexts"][0]["context"]
        await b.send(
            "browsingContext.setViewport",
            {"context": ctx, "viewport": {"width": 300, "height": 640}, "devicePixelRatio": 2},
        )
        url = f"moz-extension://{UUID}/sidebar.html"

        frames: list[dict] = []  # the floating panel's iframe, once it exists

        async def js(expr: str, target: dict | None = None):
            res = await b.send(
                "script.evaluate",
                {
                    "expression": expr,
                    "target": target or {"context": ctx},
                    "awaitPromise": True,
                    "resultOwnership": "none",
                },
            )
            if res.get("type") == "exception":
                raise RuntimeError(f"{expr}: {res['exceptionDetails'].get('text')}")
            return res["result"].get("value")

        async def load() -> None:
            await b.send("browsingContext.navigate", {"context": ctx, "url": url, "wait": "complete"})
            await asyncio.sleep(0.8)
            await js(JS_HELPERS)

        async def until(text: str, timeout: float = 30, target: dict | None = None) -> None:
            for _ in range(int(timeout * 5)):
                if await js(f"window.__has({json.dumps(text)})", target):
                    return
                await asyncio.sleep(0.2)
            seen = await js(
                "JSON.stringify({url: location.href, ui: typeof ui === 'undefined' ? null : [ui.conn, ui.view],"
                " text: document.body.innerText.slice(0, 600)})",
                target,
            )
            raise TimeoutError(f"never saw {text!r}; page: {seen}")

        async def click(text: str, scope: str | None = None, target: dict | None = None) -> None:
            await js(f"window.__click({json.dumps(text)}, {json.dumps(scope)})", target)
            await asyncio.sleep(0.35)

        async def shot(name: str) -> None:
            await asyncio.sleep(0.4)  # the onboarding clicks rely on this pause, even unshot
            if FLOAT and not name.startswith("float-"):
                return
            # The test window doesn't advance animations, so a fresh reply would stay at the fade-in's opacity 0.
            for target in [None, *frames]:
                await js(
                    "document.getAnimations().forEach(a => isFinite(a.effect.getTiming().iterations) && a.finish())",
                    target,
                )
            data = (await b.send("browsingContext.captureScreenshot", {"context": ctx}))["data"]
            path = OUT / f"{len(shots) + 1:02d}-{name}.png"
            path.write_bytes(base64.b64decode(data))
            shots.append(path)
            print("shot:", path)

        # No helper registered: the real native path shows the install guide.
        await load()
        await js("browser.storage.local.clear()")
        await load()
        await until("zenpilot does things in Zen for you")
        await shot("onboarding-welcome")
        await click("Get started")
        for _ in range(200):  # on a machine with the helper registered, the real one is found instead
            if await js("window.__has('Not found yet') || window.__has('Helper found')"):
                break
            await asyncio.sleep(0.2)
        if await js("window.__has('Not found yet')"):
            await shot("onboarding-helper-missing")

        # Switch the dev build to the fake engine (Settings > Developer does the same).
        await js("bg.postMessage({type: 'ui.engine', engine: 'fake'})")
        await until("Helper found")
        await shot("onboarding-helper-found")
        await click("Continue")
        await until("zenpilot works right here")
        await shot("onboarding-profile")
        await click("Continue")
        await until("Zen needs one restart")
        await shot("onboarding-restart")
        await click("Restart Zen now")
        await until("Pick the AI that does the work")
        await click("Claude, with an Anthropic key")
        await js("document.querySelector('input[type=password]').value = 'sk-ant-test-not-a-real-key'")
        await shot("onboarding-provider")
        await click("Start", "main")
        await until("What should zenpilot do?")
        await shot("chat-empty")

        if FLOAT:
            handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(EXT / "dev"))
            srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            page = f"http://127.0.0.1:{srv.server_address[1]}/float-fixture.html"
            # The panel frame needs a token minted for this tab; the content script would ask for it itself.
            token = await js("browser.runtime.sendMessage({type: 'float.token'})")
            await b.send("browsingContext.navigate", {"context": ctx, "url": page, "wait": "complete"})
            # Only now: BiDi won't resize a tab that shows a moz-extension page.
            await b.send(
                "browsingContext.setViewport",
                {"context": ctx, "viewport": {"width": 1280, "height": 800}, "devicePixelRatio": 2},
            )
            # float.js runs in a sandbox, as the content script will run in its own world.
            sandbox = {"context": ctx, "sandbox": "zp-float"}
            await js(f"globalThis.__zpBase = 'moz-extension://{UUID}/'; globalThis.__zpToken = '{token}'", sandbox)
            # The test window is often behind another one, and float.js waits for a visible tab to load the chat.
            await js("Object.defineProperty(document, 'visibilityState', {get: () => 'visible'})", sandbox)
            await js((EXT / "float.js").read_text(), sandbox)
            await shot("float-bubble")
            await js("__zpFloat.open()", sandbox)
            for _ in range(50):
                kids = (await b.send("browsingContext.getTree", {"root": ctx}))["contexts"][0].get("children") or []
                if kids:
                    break
                await asyncio.sleep(0.2)
            panel = {"context": kids[0]["context"]}
            for _ in range(50):  # the frame starts as about:blank
                if await js("location.href.includes('sidebar.html') && document.readyState === 'complete'", panel):
                    break
                await asyncio.sleep(0.2)
            await asyncio.sleep(0.5)
            await js(JS_HELPERS, panel)
            frames.append(panel)
            await until("What should zenpilot do?", target=panel)
            await shot("float-open")

            # A site Zen keeps at 120%: the panel keeps its size and place, and the chat its text size.
            # Zoom the way Zen does, from its window (this Zen allows system access, see the top).
            chrome = await b.send("browsingContext.getTree", {"maxDepth": 0, "moz:scope": "chrome"})
            win = {"context": chrome["contexts"][0]["context"]}

            async def zoom(z: float) -> None:
                await js(f"ZoomManager.setZoomForBrowser(gBrowser.selectedBrowser, {z})", win)
                await js(f"__zpFloat.zoom({z})", sandbox)  # the background tells the content script
                await asyncio.sleep(0.5)

            await zoom(1.2)
            print("chat frame width at 120%:", await js("innerWidth", panel), "(380 at 100%)")
            await shot("float-zoomed")
            await zoom(1)
            # The background's hello predates the fake restart above; a real restart reloads everything.
            await js("ui.hello.remote = true", panel)
            await click("Apply for this job", target=panel)
            await until("Use jobs.lever.co?", target=panel)
            await shot("float-approval")
            await click("Allow for this chat", target=panel)
            await until("Attach sam-rivera-cv.pdf", target=panel)
            await js("__zpFloat.move(330, 70)", sandbox)  # over the headline and the cards
            await shot("float-moved-running")
            await click("Stop", "footer", target=panel)
            srv.shutdown()
            print(f"\n{len(shots)} screenshots in {OUT}")
            return

        # The scripted task: site approval, steps, a question, a send approval, done.
        await click("Apply for this job")
        await until("Use jobs.lever.co?")
        await shot("approval-site")
        await click("Allow for this chat")
        await until("Attach sam-rivera-cv.pdf")
        await shot("chat-running-steps")
        await until("Which should I pick?")
        await shot("question")
        await click("Remote, Europe")
        await until("Send this?", 40)
        await shot("approval-send")
        await click("Send it")
        await until("Happy to talk any time", 30)  # the end of the reply
        await until("steps done")
        await shot("chat-done")
        await click("Didn't work?")
        await until("Nothing is sent")
        await js("document.querySelector('.flag textarea').value = 'It picked the wrong location.'")
        await shot("flag-open")
        await click("Save", ".flag")
        await until("Saved for the developers")
        await shot("flag-saved")

        # The restart countdown, shown without restarting: Cancel puts the message back.
        await js(
            "ui.settings = { ...ui.settings, restart_without_asking: true }; startRestart('Find a flight to Lisbon')"
        )
        await until("Your tabs and this message come back")
        await shot("restart-countdown")
        await click("Cancel", "footer")

        await js("document.getElementById('settingsBtn').click()")
        await until("Most steps per task")
        await shot("settings")
        await js("document.querySelector('main').scrollTop = 9999")
        await shot("settings-lower")

        # A second task: Pause, Resume, then Stop.
        await js("document.getElementById('newBtn').click()")
        await until("What should zenpilot do?")
        await click("Apply for this job")
        await until("Use jobs.lever.co?")
        await click("Allow for this chat")
        await until("Read the job page")
        await click("Pause", "footer")
        await until("Resume")
        await shot("paused")
        await click("Resume", "footer")
        await asyncio.sleep(1)
        await click("Stop", "footer")
        await until("Stopped. Tell zenpilot how to go on")
        await shot("stopped")

        # Chat history; the seeded release-notes chat is over 1 MB, so opening it goes through chunking.
        await js("document.getElementById('historyBtn').click()")
        await until("Summarise the Firefox 152 release notes")
        await shot("history")
        await click("Summarise the Firefox 152")
        await until("Saved chat")
        size = await js("ui.past.items.find((i) => i.kind === 'steps').list[0].detail.length")
        print(f"chunked chat: step detail of {size} chars arrived through the background's joiner")
        await shot("history-chunked-chat")

        # "busy" makes the fake engine report Claude Code holding Zen.
        await js("document.getElementById('newBtn').click()")
        await js("""(() => { const ta = document.querySelector('textarea'); ta.value = 'Check my busy calendar';
                   ta.dispatchEvent(new Event('input')); document.querySelector('.send').click(); })()""")
        await until("is using Zen right now")
        await shot("held-take-over")
        await click("Take over")
        await until("You took over")
        await until("Use jobs.lever.co?")
        await click("Stop", "footer")
        await until("Stopped. Tell zenpilot")

        # "stuck" makes it report a Zen only a restart frees: the sidebar offers it, then sends the message once.
        await js("document.getElementById('newBtn').click()")
        await js("""(() => { const ta = document.querySelector('textarea'); ta.value = 'Explain this stuck graph';
                   ta.dispatchEvent(new Event('input')); document.querySelector('.send').click(); })()""")
        await until("Your tabs and this message come back")
        await shot("stuck-restart")
        await until("Use jobs.lever.co?")  # after the countdown: "Restart without asking" is on since onboarding
        assert await js("document.body.innerText.split('Explain this stuck graph').length") == 2, "sent twice"
        await shot("stuck-restarted")
        await click("Stop", "footer")
        await until("Stopped. Tell zenpilot")

        # Show me: the composer's mode switch, a lesson with "Your turn", its actions, then a replay.
        await js("document.getElementById('newBtn').click()")
        await click("Show me", "footer")
        await until("What should zenpilot show you?")
        await shot("showme-composer")
        await click("add a measure")
        await until("STEP 2 OF 4")  # innerText is upper-cased by the CSS
        await shot("showme-your-turn")
        await until("Save how-to", 40)
        await shot("showme-done")
        await click("Save how-to")
        await until("Saved to")
        await js("document.querySelector('main').scrollTop = 9999")
        await shot("showme-saved")
        await click("Practice")
        await until("Practice this lesson")
        await until("on your own", 30)
        await shot("showme-practiced")
        await js("document.getElementById('settingsBtn').click()")
        await until("Read steps aloud")
        await js("document.querySelector('main').scrollTop = 0")
        await shot("settings-showme")

        # Text selected on the page goes with the next message: the chip, then the sent message's quote.
        await js("document.getElementById('newBtn').click()")
        await click("Do it", "footer")
        await js(
            "browser.storage.local.set({selection: {title: 'Returns and refunds – Northwind', "
            "url: 'https://shop.example/returns', text: 'Items can be returned within 30 days of delivery. "
            "Refunds go back to the original payment method within 5–10 business days, minus a restocking fee "
            "of 15% for opened electronics.'}})"
        )
        # A test window may never get focus, so the focus event is sent by hand.
        await js("document.querySelector('textarea').dispatchEvent(new FocusEvent('focus'))")
        await until("Your selection")
        await js("""(() => { const ta = document.querySelector('textarea');
                   ta.value = 'Does the fee apply to headphones?'; ta.dispatchEvent(new Event('input')); })()""")
        await shot("selection-chip")
        await js("document.querySelector('.send').click()")
        await until("Use jobs.lever.co?")
        await shot("selection-sent")
        await click("Stop", "footer")

        # "This page" sends the tab the user is on: off, turned on, then noted on the sent message.
        await js("document.getElementById('newBtn').click()")
        await js(
            "browser.storage.local.set({selection: null, page: {id: 't2', "
            "title: 'Returns and refunds – Northwind', url: 'https://shop.example/returns'}})"
        )
        await js("document.querySelector('textarea').dispatchEvent(new FocusEvent('focus'))")
        await until("This page")
        await js("""(() => { const ta = document.querySelector('textarea');
                   ta.value = 'Summarize the refund rules'; ta.dispatchEvent(new Event('input')); })()""")
        await shot("page-chip")
        await click("This page", "footer")
        await until("✓ This page")
        await shot("page-chip-on")
        await js("document.querySelector('.send').click()")
        await until("With this page")
        await shot("page-sent")
        await click("Stop", "footer")

        # Zen without remote control: the chip still shows; sending it goes through the restart.
        await js("document.getElementById('newBtn').click()")
        await js("ui.hello.remote = false; ui.page = null; ui.withPage = false; showPage()")
        await js("document.querySelector('textarea').dispatchEvent(new FocusEvent('focus'))")
        await until("This page")
        await click("This page", "footer")
        await js("""(() => { const ta = document.querySelector('textarea');
                   ta.value = 'What does this email ask me to do?'; ta.dispatchEvent(new Event('input')); })()""")
        await shot("page-chip-no-remote")
        await js("document.querySelector('.send').click()")
        await until("Your tabs and this message come back")
        await shot("page-restart")
        await click("Cancel", "footer")
        print(f"\n{len(shots)} screenshots in {OUT}")
    finally:
        # --float --keep leaves the panel up to drag around: BiDi screenshots never draw backdrop-filter,
        # so the glass can only be judged on screen. The temporary install goes when Zen quits.
        if not (FLOAT and "--keep" in args):
            try:
                await b.send("webExtension.uninstall", {"extension": ID})
            except Exception:
                pass
        await b.close()
        if started and "--keep" not in args and (pid := zen.holder(profile)):
            await asyncio.sleep(1)
            try:
                zen.quit_zen(pid, profile)
            except zen.ZenError:  # Zen sometimes ignores the first quit right after the session ends
                zen.quit_zen(pid, profile)


asyncio.run(main())
