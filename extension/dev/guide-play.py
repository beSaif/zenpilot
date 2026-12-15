"""Check the Show me overlay (src/zenpilot/guide.js) on a fake analytics app: show steps, act as the user
with real input, check the messages that come back, and screenshot the key moments.

Run from the repo: uv run python extension/dev/guide-play.py OUT_DIR [--profile zp-test-guide-ui] [--port 9431] [--keep]

Uses its own throwaway profile and port, never the browser you use, and its own ZENPILOT_CONFIG and
ZENPILOT_STATE. tests/fixture is served over http from a free port.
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
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
args = sys.argv[1:]
OUT = Path(args[0]) if args and not args[0].startswith("--") else Path("guide-shots")
NAME = args[args.index("--profile") + 1] if "--profile" in args else "zp-test-guide-ui"
PORT = int(args[args.index("--port") + 1]) if "--port" in args else 9431
if not NAME.startswith("zp-test") or PORT == 9222:
    sys.exit("use a zp-test-* profile and a test port")
os.environ.setdefault("ZENPILOT_STATE", tempfile.mkdtemp())
os.environ.setdefault("ZENPILOT_CONFIG", str(Path(tempfile.mkdtemp()) / "config.toml"))

from zenpilot import zen  # noqa: E402  (after the env above, which zenpilot reads at import)
from zenpilot.bidi import BiDi  # noqa: E402
from zenpilot.tree import unwrap  # noqa: E402

GUIDE_JS = (ROOT / "src" / "zenpilot" / "guide.js").read_text()
CHANNEL = "zenpilot-guide"
KEYS = {"Enter": "", "Meta": "", "Control": ""}


def arg(v) -> dict:
    """A BiDi local value; {"sharedId": ...} passes through."""
    if isinstance(v, dict) and "sharedId" in v:
        return v
    if v is None:
        return {"type": "null"}
    if isinstance(v, bool):
        return {"type": "boolean", "value": v}
    if isinstance(v, int | float):
        return {"type": "number", "value": v}
    if isinstance(v, list):
        return {"type": "array", "value": [arg(x) for x in v]}
    if isinstance(v, dict):
        return {"type": "object", "value": [[k, arg(x)] for k, x in v.items()]}
    return {"type": "string", "value": str(v)}


def serve() -> int:
    class Quiet(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *a) -> None:
            pass

        def end_headers(self) -> None:
            if self.path.startswith("/strict-tt.html"):  # like Google's consent page
                self.send_header("Content-Security-Policy", "require-trusted-types-for 'script'")
            super().end_headers()

    handler = functools.partial(Quiet, directory=str(ROOT / "tests" / "fixture"))
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd.server_address[1]


def step(id_, say, action="click", n=1, total=5, why=None, text=None, tip=None, can_do=True) -> dict:
    return {"id": id_, "n": n, "total": total, "say": say, "why": why, "action": action, "text": text,
            "tip": tip, "can_do": can_do}  # fmt: skip


async def main() -> bool:
    OUT.mkdir(parents=True, exist_ok=True)
    port = serve()
    profile = zen.profile_path(NAME) or zen.create_profile(NAME)
    zen.ensure_prefs(profile, [zen.SAFE_PREF, zen.WELCOME_PREF, zen.DIALOG_PREF])
    started = zen.launch(NAME, PORT)
    b = BiDi(f"ws://127.0.0.1:{PORT}/session")
    inbox: asyncio.Queue = asyncio.Queue()
    results: list[tuple[str, bool, str]] = []
    shots: list[Path] = []
    try:
        await b.connect({})
        b.on("script.message", lambda p: p.get("channel") == CHANNEL and inbox.put_nowait(unwrap(p["data"])))
        await b.send("session.subscribe", {"events": ["script.message"]})
        tree = await b.send("browsingContext.getTree", {"maxDepth": 0}, timeout=60)
        ctx = tree["contexts"][0]["context"]
        await b.send("browsingContext.setViewport", {"context": ctx, "viewport": {"width": 1280, "height": 800}})
        url = f"http://127.0.0.1:{port}/guide.html"
        await b.send("browsingContext.navigate", {"context": ctx, "url": url, "wait": "complete"})

        async def js(expr: str, sandbox: str | None = None):
            target = {"context": ctx, **({"sandbox": sandbox} if sandbox else {})}
            r = await b.send(
                "script.evaluate",
                {"expression": expr, "target": target, "awaitPromise": True, "resultOwnership": "none"},
            )
            if r["type"] == "exception":
                raise RuntimeError(f"{expr}: {r['exceptionDetails'].get('text')}")
            return unwrap(r["result"])

        async def node(expr: str) -> dict:
            """A page element by a JS expression, as a node reference."""
            el = await js(expr)
            if not isinstance(el, dict):
                raise RuntimeError(f"no element: {expr}")
            return el

        def by_text(sel: str, text: str) -> str:
            found = f"(n) => n.textContent.trim() === {json.dumps(text)}"
            return f"[...document.querySelectorAll({json.dumps(sel)})].find({found})"

        async def guide(cmd: str, el: dict | None = None, s: dict | None = None):
            r = await b.send(
                "script.callFunction",
                {
                    "functionDeclaration": GUIDE_JS,
                    "target": {"context": ctx, "sandbox": "zenpilot"},
                    "arguments": [arg(cmd), {"type": "channel", "value": {"channel": CHANNEL}}, arg(el), arg(s)],
                    "awaitPromise": False,
                    "resultOwnership": "none",
                },
            )
            if r["type"] == "exception":
                raise RuntimeError(f"guide.js: {r['exceptionDetails'].get('text')}")
            return unwrap(r["result"])

        async def show(el: dict | None, s: dict) -> None:
            while not inbox.empty():
                inbox.get_nowait()
            r = await guide("show", el, s)
            if r is not True:
                raise RuntimeError(f"show returned {r!r}")

        async def at(name: str) -> list:
            return await js(f"globalThis.zenpilotGuide.at({json.dumps(name)})", "zenpilot")

        async def click(x: float, y: float) -> None:
            actions = [{"type": "pointerMove", "x": round(x), "y": round(y), "duration": 120},
                       {"type": "pointerDown", "button": 0}, {"type": "pause", "duration": 40},
                       {"type": "pointerUp", "button": 0}]  # fmt: skip
            await b.send(
                "input.performActions",
                {"context": ctx, "actions": [{"type": "pointer", "id": "mouse", "actions": actions}]},
            )

        async def click_el(el: dict) -> None:
            point = await guide("where", el)
            if not point:
                raise RuntimeError("target not on screen")
            await click(*point)

        async def hover(el: dict) -> None:
            x, y = await guide("where", el)
            actions = [{"type": "pointerMove", "x": x, "y": y, "duration": 150}]
            await b.send(
                "input.performActions",
                {"context": ctx, "actions": [{"type": "pointer", "id": "mouse", "actions": actions}]},
            )

        async def keys(text: str, hold: str | None = None) -> None:
            actions = [{"type": "keyDown", "value": KEYS[hold]}] if hold else []
            for ch in text:
                ch = KEYS.get(ch, ch)
                actions += [{"type": "keyDown", "value": ch}, {"type": "keyUp", "value": ch}]
            if hold:
                actions.append({"type": "keyUp", "value": KEYS[hold]})
            await b.send(
                "input.performActions", {"context": ctx, "actions": [{"type": "key", "id": "kb", "actions": actions}]}
            )

        async def message(event: str, timeout: float = 3) -> dict | None:
            """The next guide message with this event, or None."""
            loop = asyncio.get_running_loop()
            end = loop.time() + timeout
            while (left := end - loop.time()) > 0:
                try:
                    kind, data = await asyncio.wait_for(inbox.get(), left)
                except TimeoutError:
                    return None
                if kind == "guide" and data.get("event") == event:
                    return data
                print("   (other message:", data, ")")
            return None

        async def shot(name: str, wait: float = 0) -> None:
            await asyncio.sleep(wait)
            data = (await b.send("browsingContext.captureScreenshot", {"context": ctx}))["data"]
            path = OUT / f"{len(shots) + 1:02d}-{name}.png"
            path.write_bytes(base64.b64decode(data))
            shots.append(path)

        def check(name: str, ok: bool, detail: object = "") -> None:
            results.append((name, ok, str(detail)))
            print(("PASS " if ok else "FAIL ") + name, detail if not ok or detail else "")

        await js("document.fonts.ready")

        # 1. Click: glide, a wrong click, then the right one.
        insert = await node("document.getElementById('tab-insert')")
        await show(
            insert, step("c1", 'Click the "Insert" tab', why="Visuals, text boxes and images live there.", total=4)
        )
        await shot("click-mid-glide", 0.45)
        await shot("click-arrived", 1.0)
        await click_el(await node("document.getElementById('tab-modeling')"))
        w = await message("wrong")
        check("click: wrong click is reported", bool(w and w["id"] == "c1" and "Modeling" in w["what"]), w)
        await shot("click-wrong-nudge", 0.5)
        await click_el(insert)
        d = await message("done")
        check("click: done on the target", d == {"id": "c1", "event": "done", "how": "clicked"}, d)
        await shot("click-success", 0.15)
        await asyncio.sleep(0.8)

        # 2. A new step replaces the old one: the old target no longer counts.
        home = await node("document.getElementById('tab-home')")
        view = await node("document.getElementById('tab-view')")
        await show(home, step("r1", 'Click "Home"', n=2))
        await show(view, step("r2", 'Click "View"', n=2))
        await asyncio.sleep(1.1)
        await click_el(home)
        w = await message("wrong")
        check("replace: old step's target is a wrong click now", bool(w and w["id"] == "r2"), w)
        await click_el(view)
        d = await message("done")
        check("replace: new step done", bool(d and d["id"] == "r2" and d["how"] == "clicked"), d)
        await asyncio.sleep(0.9)

        # 3. Type: open the formula bar, then type a measure into it.
        await js("showTab('Home')")
        new_measure = await node(by_text(".tool", "New measure"))
        await show(new_measure, step("t0", 'Click "New measure"', n=2, total=5, why="It opens the formula bar."))
        await asyncio.sleep(1.1)
        await click_el(new_measure)
        d = await message("done")
        check("type: setup click", bool(d and d["id"] == "t0"), d)
        await asyncio.sleep(0.5)
        formula = await node("document.getElementById('formula')")
        await js("document.activeElement.blur()")
        text = "Total Sales = SUM(Sales[Amount])"
        await show(
            formula,
            step(
                "t1",
                "Type this measure in the `Formula` box",
                "type",
                n=3,
                total=5,
                why="A measure sums the Amount column for whatever is on the page.",
                text=text,
                tip="Copy it, then paste with ⌘V.",
            ),  # fmt: skip
        )
        await shot("type-chip", 1.3)
        caret = await js("!globalThis.zenpilotGuide.caret.hidden", "zenpilot")
        check("type: caret hint shows before typing", caret)
        await click(*(await at("copy")))
        await asyncio.sleep(0.3)
        copied = await js("globalThis.zenpilotGuide.copy.textContent", "zenpilot")
        check("type: Copy button answers", copied in ("Copied", "Press ⌘C", "Press Ctrl+C"), copied)
        await click_el(formula)
        await keys("Total Sales = ")
        await shot("type-keep-going", 0.2)
        await keys("SUM(Sales[Amount])")
        d = await message("done")
        check("type: matching text is done", d == {"id": "t1", "event": "done", "how": "typed", "matches": True}, d)
        await keys("\ue007")
        await asyncio.sleep(0.3)
        added = await js("document.getElementById('salesFields').innerText.includes('Total Sales')")
        check("type: the page took the Enter", added)
        await asyncio.sleep(0.6)
        await js("document.getElementById('formulaBar').hidden = false")
        await show(formula, step("t2", "Type the measure", "type", n=3, text=text))
        await asyncio.sleep(1.1)
        await click_el(formula)
        await keys("Revenue")
        d = await message("done")
        check("type: other text ends with matches false", bool(d and d["how"] == "typed" and d["matches"] is False), d)
        check("type: the typed value is never sent", d is None or "Revenue" not in json.dumps(d))
        await js("document.getElementById('formula').value = ''; document.getElementById('formulaBar').hidden = true")
        await asyncio.sleep(0.8)

        # 4. Select from a native dropdown (by its keyboard type-ahead, as the popup is outside the page).
        chart_type = await node("document.getElementById('chartType')")
        await show(chart_type, step("s1", 'Pick "Line" under "Chart type"', "select", n=4, total=5, text="Line"))
        await shot("select-arrived", 1.1)
        await js("document.getElementById('chartType').focus()")
        await keys("L")
        d = await message("done")
        check(
            "select: done with the option",
            bool(d and d["how"] == "selected" and d["value"] == "Line" and d["matches"]),
            d,
        )
        await asyncio.sleep(0.8)

        # 4b. A custom dropdown (a combobox button and a listbox): opening it is fine, the item completes it.
        fiscal = await node("document.getElementById('fiscalYear')")

        def option(text: str) -> str:
            return (
                f"(() => {{ const r = {by_text('#fyList li', text)}.getBoundingClientRect();"
                " return [r.left + r.width / 2, r.top + r.height / 2]; })()"
            )

        await show(fiscal, step("cs1", 'Set "Fiscal year" to 2023', "select", n=4, total=5, text="2023"))
        await asyncio.sleep(1.1)
        await click_el(fiscal)
        await asyncio.sleep(0.6)
        quiet = inbox.empty()
        say = await js("globalThis.zenpilotGuide.say.textContent", "zenpilot")
        check("custom select: opening it is neither done nor wrong", quiet)
        check("custom select: bubble says what to choose", say == "Now choose 2023", say)
        await shot("custom-select-open", 0.3)
        await click(*(await js(option("2023"))))
        d = await message("done")
        want = {"id": "cs1", "event": "done", "how": "selected", "value": "2023", "matches": True}
        check("custom select: the item completes it", d == want, d)
        await asyncio.sleep(0.9)
        await show(fiscal, step("cs2", 'Set "Fiscal year" to 2024', "select", n=4, total=5, text="2024"))
        await asyncio.sleep(1.1)
        await click_el(fiscal)
        await asyncio.sleep(0.3)
        await click(*(await js(option("2022"))))
        d = await message("done")
        check(
            "custom select: another item is matches false",
            bool(d and d["value"] == "2022" and d["matches"] is False),
            d,
        )
        await asyncio.sleep(0.9)

        # 5. Hover.
        amount = await node(by_text("#salesFields li", "ΣAmount"))
        await show(amount, step("h1", 'Point at "Amount" in the Data pane', "hover", n=1, total=None))
        await asyncio.sleep(1.1)
        await hover(amount)
        d = await message("done")
        check("hover: done after resting on it", bool(d and d["how"] == "hovered"), d)
        await asyncio.sleep(0.8)

        # 6. Press a key combo, no target.
        await show(None, step("p1", "Save the report", "press", n=5, total=5, text="ctrl+s",
                              why="Saving keeps the new measure for everyone.", can_do=False))  # fmt: skip
        await shot("press-keycaps", 0.4)
        await keys("s", hold="Meta")
        d = await message("done")
        check("press: cmd+s counts for ctrl+s", bool(d and d["how"] == "pressed"), d)
        await asyncio.sleep(0.8)

        # 7. Off screen: a chip at the edge, then the element after scrolling; clicking its label counts.
        grid = await node("document.getElementById('gridlines')")
        await show(
            grid, step("o1", 'Turn on "Show gridlines"', n=1, total=2, why="Under Report settings, further down.")
        )
        await shot("offscreen-chip", 1.3)
        where = await guide("where", grid)
        check("offscreen: where is null", where is None, where)
        await click(*(await at("edge")))  # the chip scrolls it into view
        await shot("offscreen-arrived", 1.6)
        label = await js(
            "(() => { const r = document.getElementById('gridlines').parentElement.getBoundingClientRect();"
            " return [r.left + 60, r.top + r.height / 2]; })()"
        )
        await click(*label)
        d = await message("done")
        check("offscreen: label click counts", bool(d and d["how"] == "clicked"), d)
        await asyncio.sleep(0.8)
        await js("window.scrollTo(0, 0)")

        # 8. The target goes away (a re-render).
        await js("showTab('Home')")
        publish = await node(by_text(".tool", "Publish"))
        await show(publish, step("g1", 'Click "Publish"', n=1))
        await asyncio.sleep(0.5)
        await js("showTab('Insert')")
        d = await message("gone")
        check("gone: re-render is reported", bool(d and d["id"] == "g1"), d)
        await js("showTab('Home')")

        # 9. The bubble's buttons.
        get_data = await node(by_text(".tool", "Get data"))
        for id_, name in (("b1", "do"), ("b2", "skip"), ("b3", "stop")):
            await show(get_data, step(id_, 'Click "Get data"', n=1, why="It connects a new source."))
            await asyncio.sleep(1.1)
            if name == "do":
                await shot("bubble-buttons")
            await click(*(await at(name)))
            d = await message(name)
            check(f"button: {name}", bool(d and d["id"] == id_), d)
            await asyncio.sleep(0.5)
        await guide("off")
        await asyncio.sleep(0.3)

        # 10. A look step without a target.
        await show(None, step("l1", "This is your report canvas", "look", n=1, total=3, can_do=False,
                              why="Visuals you add appear here; drag their corners to resize them."))  # fmt: skip
        await shot("look-no-target", 0.4)
        await click(*(await at("ok")))
        d = await message("done")
        check("look: Got it", d == {"id": "l1", "event": "done", "how": "ok"}, d)
        await shot("look-success", 0.1)
        await asyncio.sleep(0.8)

        # 10b. Practice ("now you try"): a docked card; Hint or a second miss brings the full guidance.
        await js("showTab('Home')")
        refresh = await node(by_text(".tool", "Refresh"))
        state = "(() => { const g = globalThis.zenpilotGuide; return [g.cur.hidden, g.spot.hidden]; })()"
        await show(
            refresh, {**step("q1", 'Click "Refresh"', n=2, total=5, why="Pulls the latest rows."), "practice": True}
        )
        await shot("practice-docked", 0.5)
        check("practice: no cursor or spotlight at first", await js(state, "zenpilot") == [True, True])
        await click(*(await at("hint")))
        d = await message("hint")
        check("practice: Hint is reported", bool(d and d["id"] == "q1"), d)
        await shot("practice-hint", 1.3)
        check("practice: Hint shows cursor and spotlight", await js(state, "zenpilot") == [False, False])
        await click_el(refresh)
        d = await message("done")
        check("practice: done after a hint", d == {"id": "q1", "event": "done", "how": "clicked", "hinted": True}, d)
        await asyncio.sleep(0.9)
        new_column = await node(by_text(".tool", "New column"))
        kpi = await node("document.getElementById('kpiOrders')")
        await show(new_column, {**step("q2", 'Click "New column"', n=3, total=5), "practice": True})
        await asyncio.sleep(0.4)
        await click_el(kpi)
        first = await message("wrong")
        await asyncio.sleep(0.5)
        after_one = await js(state, "zenpilot")
        await click_el(kpi)
        await message("wrong")
        await shot("practice-second-miss", 1.3)
        revealed = await js(state, "zenpilot")
        check(
            "practice: a second miss shows the hint",
            bool(first) and after_one == [True, True] and revealed == [False, False],
        )
        await click_el(new_column)
        d = await message("done")
        check("practice: done after misses is hinted", bool(d and d.get("hinted") is True), d)
        await asyncio.sleep(0.9)
        publish = await node(by_text(".tool", "Publish"))
        await show(publish, {**step("q3", 'Click "Publish"', n=4, total=5), "practice": True})
        await asyncio.sleep(0.4)
        await click_el(publish)
        d = await message("done")
        check("practice: done from memory is not hinted", bool(d and d.get("hinted") is False), d)
        await asyncio.sleep(0.9)

        # 11. Hide for a screenshot, show again; then the Export menu.
        export = await node("document.getElementById('exportBtn')")
        await show(export, step("x1", 'Open the "Export" menu', n=1, total=2))
        await asyncio.sleep(1.1)
        await guide("hide")
        hidden = await js("globalThis.zenpilotGuide.host.hidden", "zenpilot")
        await shot("hidden")
        await guide("show", export, step("x1", 'Open the "Export" menu', n=1, total=2))
        shown = not await js("globalThis.zenpilotGuide.host.hidden", "zenpilot")
        check("hide: hides and comes back", hidden and shown)
        await click_el(export)
        d = await message("done")
        check("export: menu opened", bool(d and d["id"] == "x1"), d)
        await asyncio.sleep(0.5)
        csv = await node(by_text("[role=menuitem]", "Export to CSV"))
        await show(csv, step("x2", 'Choose "Export to CSV"', n=2, total=2, tip="Excel opens CSV files too."))
        await shot("menu-item", 1.2)
        await click_el(csv)
        d = await message("done")
        check("export: menu item", bool(d and d["id"] == "x2"), d)
        await shot("menu-item-success", 0.15)
        await guide("off")
        gone = await js("document.querySelector('zenpilot-guide') === null")
        check("off: removes the overlay", gone)

        # 12. A page that requires Trusted Types, where innerHTML throws.
        await b.send(
            "browsingContext.navigate",
            {"context": ctx, "url": url.replace("guide.html", "strict-tt.html"), "wait": "complete"},
        )
        enforced = await js(
            "(() => { try { document.body.insertAdjacentHTML('beforeend', '<b></b>'); return false; }"
            " catch { return true; } })()"
        )
        check("trusted types: the page enforces them", enforced)
        accept = await node("document.getElementById('accept')")
        await show(accept, step("tt1", 'Click "Accept all"', n=1, total=1))
        await shot("trusted-types", 1.2)
        await click_el(accept)
        d = await message("done")
        check("trusted types: the overlay works there", bool(d and d["id"] == "tt1"), d)
        await guide("off")
        from zenpilot.browser import BADGE_JS  # noqa: PLC0415  (only for this report)

        r = await b.send(
            "script.callFunction",
            {
                "functionDeclaration": BADGE_JS,
                "target": {"context": ctx, "sandbox": "zenpilot"},
                "arguments": [
                    arg("on"),
                    {"type": "channel", "value": {"channel": "zenpilot"}},
                    arg("Working"),
                    arg([]),
                    arg(0),
                ],
                "awaitPromise": False,
            },
        )
        print(
            "INFO the badge (BADGE_JS) on a Trusted Types page:",
            r["type"],
            r.get("exceptionDetails", {}).get("text", "ok"),
        )

        # 13. Gmail's filter options: the real checkbox is off-screen, a look-alike box with no role drives it.
        await b.send(
            "browsingContext.navigate",
            {"context": ctx, "url": url.replace("guide.html", "filter-dialog.html"), "wait": "complete"},
        )
        label = await node("document.querySelector('input[aria-label=\"Apply the label:\"]')")
        await show(label, step("f1", 'Tick "Apply the label:"', n=4, total=6, why="This is what the filter does."))
        await shot("hidden-checkbox", 1.2)
        check("hidden checkbox: no scroll chip", await at("edge") is None)
        point = await guide("where", label)
        box = await js(
            "(() => { const r = document.querySelectorAll('.box')[1].getBoundingClientRect();"
            " return [r.left, r.top, r.right, r.bottom]; })()"
        )
        inbox_ = bool(point) and box[0] - 2 <= point[0] <= box[2] + 2 and box[1] - 2 <= point[1] <= box[3] + 2
        check("hidden checkbox: points at the look-alike box", inbox_, (point, box))
        await click(840, 110)  # empty space in the dialog
        w = await message("wrong")
        check("wrong click: doesn't name the dialog", bool(w) and "Advanced search" not in w.get("what", ""), w)
        await click(*point)
        d = await message("done")
        ticked = await js("document.querySelector('input[aria-label=\"Apply the label:\"]').checked")
        check("hidden checkbox: ticking the look-alike completes it", bool(d and d["id"] == "f1") and ticked, d)
        await guide("off")

        failed = [r for r in results if not r[1]]
        print(f"\n{len(results) - len(failed)}/{len(results)} passed; {len(shots)} screenshots in {OUT}")
        return not failed
    finally:
        await b.close()
        if started and "--keep" not in args and (pid := zen.holder(profile)):
            await asyncio.sleep(1)
            try:
                zen.quit_zen(pid, profile)
            except zen.ZenError:  # Zen sometimes ignores the first quit right after the session ends
                zen.quit_zen(pid, profile)


sys.exit(0 if asyncio.run(main()) else 1)
