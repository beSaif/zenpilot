"""Show me mode, live: the chat engine guides a scripted user through tasks in a throwaway Zen, on a real model.

    uv run python scripts/guide-e2e.py                         # every scenario, Sonnet on your API key
    uv run python scripts/guide-e2e.py measure export          # some of them
    uv run python scripts/guide-e2e.py measure --film DIR      # also save frames and events, for a video

The scripted user does each step the cursor shows as a person would: real (trusted) mouse and keys,
after a pause to read. Some scenarios click the wrong control first, or press "Do it for me", or replay
the lesson without the model, to cover those paths. The key comes from ANTHROPIC_API_KEY, else from the
one the sidebar stored in the keychain.

Its own profile (zp-test-guide, port 9441), config and state, so the Zen you browse with is never touched.
"""

import asyncio
import base64
import functools
import http.server
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

NAME, PORT = "zp-test-guide", 9441
REPO = Path(__file__).resolve().parent.parent
args = sys.argv[1:]
FILM = Path(args[args.index("--film") + 1]) if "--film" in args else None
PICKED = [a for a in args if not a.startswith("--") and (not FILM or a != str(FILM))]
KEY = (
    os.environ.pop("ANTHROPIC_API_KEY", "")
    or subprocess.run(
        ["/usr/bin/security", "find-generic-password", "-s", "zenpilot", "-a", "anthropic", "-w"],
        capture_output=True,
        text=True,
    ).stdout.strip()
)
if not KEY:
    sys.exit("No Anthropic key: set ANTHROPIC_API_KEY or save one in the sidebar.")
DIR = Path(tempfile.mkdtemp(prefix="zpg"))
os.environ["ZENPILOT_STATE"] = str(DIR / "state")
os.environ["ZENPILOT_CONFIG"] = str(DIR / "config.toml")
(DIR / "config.toml").write_text(
    f'port = {PORT}\nprofile = "{NAME}"\nprompts = false\ndangerously_allow_all_sites = true\n'
)

from zenpilot import server, zen  # noqa: E402  (after the environment above)
from zenpilot.browser import SELECT_CONTENT_JS, SPECIAL_KEYS, parse_keys  # noqa: E402
from zenpilot.engine import config, lesson  # noqa: E402
from zenpilot.engine.asker import Terminal  # noqa: E402
from zenpilot.engine.loop import Chat, Limits, run_turn  # noqa: E402
from zenpilot.engine.main import finish_task, prepare  # noqa: E402
from zenpilot.engine.providers import make  # noqa: E402

READ_SECONDS = 2.2  # how long the scripted user takes to read a step before doing it


def serve_fixtures() -> str:
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(REPO / "tests/fixture"))
    handler.log_message = lambda *a: None
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{httpd.server_address[1]}"


# -- the scripted user ------------------------------------------------------------------------------------

# Finds a control by its text in the page (for a wrong click), and the bubble's buttons in guide.js's sandbox.
FIND_JS = """(text) => {
  const el = [...document.querySelectorAll("button, a, li, [role=tab], [role=button], [role=option], [role^=menuitem]")]
    .find((e) => e.textContent.trim() === text && e.checkVisibility());
  if (!el) return null;
  const r = el.getBoundingClientRect();
  return [r.left + r.width / 2, r.top + r.height / 2];
}"""
BUBBLE_JS = "(name) => globalThis.zenpilotGuide?.at(name) ?? null"  # guide.js: a bubble button's centre


async def click_at(context: str, x: float, y: float) -> None:
    pointer = {"type": "pointer", "id": "user", "parameters": {"pointerType": "mouse"}}
    moves = [{"type": "pointerMove", "x": int(x), "y": int(y), "duration": 250}]
    press = [{"type": "pointerDown", "button": 0}, {"type": "pointerUp", "button": 0}]
    await server.browser.call(
        "input.performActions", {"context": context, "actions": [pointer | {"actions": moves + press}]}
    )


async def play_user(done: asyncio.Event, plan: dict) -> None:
    """Do each step the page shows, the way plan says: {n: "wrong:<text>" | "do" | "type:<text>"}."""
    b, seen = server.browser, []
    while not done.is_set():
        g = b._guide
        if not g or any(f is g["fut"] for f in seen) or g["fut"].done():
            await asyncio.sleep(0.2)
            continue
        seen.append(g["fut"])  # by object: a replay shows the same step ids again
        n, step, ref = len(seen), g["step"], g["ref"]
        await asyncio.sleep(READ_SECONDS)
        how = plan.get(n, "")
        print(f"  user: step {n} {step['action']} {step['say']!r} {how}", flush=True)
        try:
            if how.startswith("wrong:"):
                if at := await b.run(ref.context, FIND_JS, how[6:]):
                    await click_at(ref.context, *at)
                    await asyncio.sleep(READ_SECONDS)
            if how == "do" and (at := await b.run(ref.context, BUBBLE_JS, "do", sandbox="zenpilot")):
                await click_at(ref.context, *at)
                continue
            action, text = step["action"], how[5:] if how.startswith("type:") else step.get("text") or ""
            text = text or (plan.get("type", "") if action == "type" else "")
            if action == "look":
                if at := await b.run(ref.context, BUBBLE_JS, "ok", sandbox="zenpilot"):
                    await click_at(ref.context, *at)
            elif action == "press":
                if ref.shared_id:  # into the field the step points at
                    await b.run(ref.context, "(el) => el.focus()", {"sharedId": ref.shared_id})
                await b._keys(ref, parse_keys(text or "Enter"))
            elif action in ("type", "select"):
                if action == "type":
                    await b._click(ref)
                    await b.run(ref.context, SELECT_CONTENT_JS, {"sharedId": ref.shared_id})
                elif not await b.run(ref.context, "(el) => el.tagName === 'SELECT'", {"sharedId": ref.shared_id}):
                    await b._click(ref)  # a page's own dropdown: open it, then click the option
                    await asyncio.sleep(1.5)
                    if at := await b.run(ref.context, FIND_JS, text):
                        await click_at(ref.context, *at)
                    continue
                else:  # a native select takes typed letters when focused
                    await b.run(ref.context, "(el) => el.focus()", {"sharedId": ref.shared_id})
                for ch in text:
                    await b._keys(ref, [SPECIAL_KEYS.get(ch, ch)])
                    await asyncio.sleep(0.04)  # a person's typing, for the film
                if action == "type" and step.get("text") is None:
                    await b._keys(ref, parse_keys("Enter"))
            elif action == "hover":
                pointer = {"type": "pointer", "id": "user", "parameters": {"pointerType": "mouse"}}
                origin = {"type": "element", "element": {"sharedId": ref.shared_id}}
                move = {"type": "pointerMove", "x": 0, "y": 0, "origin": origin, "duration": 250}
                await b.call(
                    "input.performActions", {"context": ref.context, "actions": [pointer | {"actions": [move]}]}
                )
            else:
                for _ in range(3):  # a page still loading can swallow a click; a person clicks again
                    await b._click(ref)
                    await asyncio.sleep(4)
                    if g["fut"].done():
                        break
        except Exception as e:  # the page changed under us: the next step will say
            print(f"  user: step {n} failed: {e!r}")


# -- filming ----------------------------------------------------------------------------------------------


class Film:
    """Frames of the tab the guide is in, and the engine's events, both timed from the send."""

    def __init__(self, out: Path):
        self.out, self.t0, self.events, self.frames, self.sized = out, time.monotonic(), [], [], set()
        (out / "frames").mkdir(parents=True, exist_ok=True)

    def emit(self, ev: dict) -> None:
        self.events.append({"t": round(time.monotonic() - self.t0, 3), "msg": ev})

    async def run(self, done: asyncio.Event) -> None:
        b = server.browser
        while not done.is_set():
            ctx = (b._guide or {}).get("ref") and b.top_context(b._guide["ref"]) or b._badge_tab
            if ctx and b.connected:
                try:
                    if ctx not in self.sized:
                        self.sized.add(ctx)
                        viewport = {"width": 1280, "height": 800}
                        await b.call(
                            "browsingContext.setViewport",
                            {"context": ctx, "viewport": viewport, "devicePixelRatio": 1.5},
                        )
                    shot = await b.call("browsingContext.captureScreenshot", {"context": ctx}, timeout=5)
                    name = f"{len(self.frames):05d}.png"
                    (self.out / "frames" / name).write_bytes(base64.b64decode(shot["data"]))
                    self.frames.append({"t": round(time.monotonic() - self.t0, 3), "file": name})
                except Exception:
                    pass
            await asyncio.sleep(0.08)

    def save(self, send: dict) -> None:
        (self.out / "events.json").write_text(json.dumps({"send": send, "events": self.events}))
        (self.out / "frames.json").write_text(json.dumps(self.frames))


# -- scenarios --------------------------------------------------------------------------------------------

BASE = ""
SCENARIOS = {
    # name: (start url, message, plan, check(page text) -> bool, min lesson steps)
    "measure": (
        "/guide.html",
        "Show me how to add a measure for total sales (the sum of the Amount field) in this report.",
        {2: "wrong:Refresh", "type": "Total Sales = SUM(Sales[Amount])"},
        lambda text: "Total Sales" in text,
        3,
    ),
    "chart": (
        "/guide.html",
        "How do I change this chart to a line chart?",
        {},
        lambda text: True,
        1,
    ),
    "export": (
        "/guide.html",
        "Where do I export this report as a PDF?",
        {1: "do"},
        lambda text: True,
        1,
    ),
}
# Real public pages, no login (found 2026-12-07); `uv run python scripts/guide-e2e.py --live` runs them.
PBI = "https://app.powerbi.com/view?r=eyJrIjoiNDBmMjkwNjgtNmYxMi00YzA3LWFkNGYtMTIzMzRlYWE1MWZkIiwidCI6Ijc2YmNlNTUxLTc0NmEtNDI1Mi04NjI3LTYwYzQzZmEzYjk4MyJ9"  # noqa: E501
LIVE = {
    "powerbi": (PBI, "Show me how to see the 2013 sales on the Executive Summary page of this report.", {}, None, 2),
    "grafana": (
        "https://play.grafana.org/d/000000110/business-metrics",
        "Show me how to change this dashboard to the last 7 days.",
        {},
        None,
        2,
    ),
    "tableau": (
        "https://public.tableau.com/views/SuperstoreSalesDashboard_17403964185480/KPIsSummary?:showVizHome=no&:embed=y",
        "Show me how to look at December 2023 on this dashboard.",
        {},
        None,
        2,
    ),
    "osm": (
        "https://www.openstreetmap.org/",
        "On this map, show me how to get directions from the Brandenburg Gate to Alexanderplatz in Berlin.",
        {},
        lambda text: "Distance" in text,
        3,
    ),
    "wikipedia": (
        "https://en.wikipedia.org/wiki/Business_intelligence",
        "Where do I download this article as a PDF?",
        {},
        None,
        2,
    ),
}


async def scenario(name: str, provider_settings: dict) -> bool:
    start, message, plan, check, least = (SCENARIOS | LIVE)[name]
    check = check or (lambda text: True)
    start = start if start.startswith("http") else BASE + start
    print(f"\n== {name}: {message}")
    if FILM:  # the film's size from the start: a later change makes slow pages lay out again
        b = server.browser
        await server.call_tool("new_tab")
        ctx = (await b.tab(None))["context"]
        viewport = {"width": 1280, "height": 800}
        await b.call("browsingContext.setViewport", {"context": ctx, "viewport": viewport, "devicePixelRatio": 1.5})
        await server.call_tool("navigate", url=start)
    else:
        await server.call_tool("new_tab", url=start)
    await asyncio.sleep(25 if "powerbi" in start or "tableau" in start else 2)  # slow BI pages
    c = Chat.new(message)
    c.provider = make(provider_settings, {"anthropic": KEY})
    film = Film(FILM / name) if FILM else None
    events = []

    def emit(ev):
        events.append(ev)
        if film:
            film.emit(ev)
        if ev["type"] == "step" and ev["status"] == "running":
            print(f"  [{ev['step']}] {ev['label']} ...", flush=True)
        if ev["type"] == "step" and ev["status"] != "running":
            print(f"  [{ev['step']}] {ev['label']}: {ev['status']} {ev.get('detail', '')[:100]}")
        if ev["type"] == "turn.end":
            print(f"  -> {ev['reason']}")

    done = asyncio.Event()
    helpers = [asyncio.create_task(play_user(done, plan))]
    if film:
        helpers.append(asyncio.create_task(film.run(done)))
    try:
        try:
            reason = await asyncio.wait_for(run_turn(c, message, emit, Limits(40, 1.0), mode="guide"), 300)
        except TimeoutError:
            reason = "timeout"
            print("  -> timed out (the scripted user is stuck on a step)")
            if g := server.browser._guide:  # what the page shows, for a look
                top = server.browser.top_context(g["ref"])
                shot = await server.browser.call("browsingContext.captureScreenshot", {"context": top})
                (DIR / f"stuck-{name}.png").write_bytes(base64.b64decode(shot["data"]))
                print(f"  stuck page: {DIR}/stuck-{name}.png; step context is the top: {g['ref'].context == top}")
        steps = lesson.latest(c)
        page = await server.call_tool("read_page")
        ok = reason == "done" and len(steps) >= least and check(str(page))
        print(f"  lesson: {len(steps)} steps, ${c.usd:.3f}. {'PASS' if ok else 'FAIL'}")
        print("  reply:", c.messages[-1]["text"][:400].replace("\n", " / "))
        if ok and name == "measure":  # the lesson again, from memory, with no model
            await server.call_tool("navigate", url=start)
            c.provider = None
            again = await lesson.replay(c, emit, practice=True)
            page = await server.call_tool("read_page")
            ok = again == "done" and check(str(page))
            print(f"  practice replay without a model: {again}. {'PASS' if ok else 'FAIL'}")
        return ok
    finally:
        done.set()
        await asyncio.gather(*helpers, return_exceptions=True)
        if film:
            film.save({"text": message, "mode": "guide"})
        await finish_task()


async def main() -> int:
    global BASE
    BASE = serve_fixtures()
    profile = zen.profile_path(NAME) or zen.create_profile(NAME)
    zen.ensure_prefs(profile, [zen.SAFE_PREF, zen.WELCOME_PREF, zen.DIALOG_PREF])
    zen.launch(NAME, PORT)
    prepare(Terminal(auto=True), app="the terminal")
    server.set_zen(NAME, PORT)
    server.set_any_site(True)
    settings = config.load() | {"provider": "anthropic"}
    results = {}
    try:
        for name in PICKED or list(LIVE if "--live" in args else SCENARIOS):
            results[name] = await scenario(name, settings)
    finally:
        await server.browser.close()
        if pid := zen.holder(profile):
            zen.quit_zen(pid, profile)
    print("\n" + "\n".join(f"{'PASS' if ok else 'FAIL'}  {n}" for n, ok in results.items()))
    return 0 if all(results.values()) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
