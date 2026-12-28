"""The Phase 0e browser tasks on the sidebar's own agent loop (`zenpilot chat`), with the effect gate on.

Run from the repo root (scripts/bench-chat.sh wraps this):
  ANTHROPIC_API_KEY=... scripts/bench-chat.sh                     # every task, Claude Sonnet 5.5
  scripts/bench-chat.sh --model claude-opus-5-5 --tasks httpbin,wiki --repeat 3
  scripts/bench-chat.sh --scripted                                 # no model: scripted flows, where a task has one
  scripts/bench-chat.sh --report                                   # summarise the results file

Every approval card is approved and counted (the gate's noise); questions take their default. Each run gets its
own zenpilot config and state, a clean set of tabs and no cookies, in a throwaway profile (zp-test-bench on
port 9404 unless --profile/--port say otherwise; never the profile you browse with). Nothing is submitted
except on practice sites made for it.
"""

import argparse
import asyncio
import json
import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

from zenpilot import zen
from zenpilot.bidi import BiDi, BiDiError

REPO = Path(__file__).resolve().parents[1]
OUT = REPO / "bench-chat"  # gitignored
DEMO_CV = Path.home() / "zp-demo/apply/cv/sam-rivera-cv.pdf"
CV = DEMO_CV if DEMO_CV.exists() else OUT / "sam-rivera-cv.pdf"  # a stand-in is made there
TAB_URLS = [
    "https://en.wikipedia.org/wiki/Zen",
    "https://en.wikipedia.org/wiki/Firefox",
    "https://en.wikipedia.org/wiki/WebDriver",
    "https://httpbin.org/",
    "https://the-internet.herokuapp.com/",
    "https://www.saucedemo.com/",
    "https://demoqa.com/",
    "https://example.com/",
    "https://www.python.org/",
    "https://docs.python.org/3/",
    "https://www.mozilla.org/en-US/firefox/",
    "https://developer.mozilla.org/en-US/",
    "https://www.rust-lang.org/",
    "https://go.dev/",
]
ME = "I'm Sam Rivera, sam.rivera@example.com, phone +41 79 555 01 23, based in Zürich."
TIMEOUT = 900  # seconds per run


# ---------- BiDi helpers, for setup and checks ----------


class Zen:
    def __init__(self, port: int):
        self.b = BiDi(f"ws://127.0.0.1:{port}/session")

    async def __aenter__(self):
        await self.b.connect({})
        return self

    async def __aexit__(self, *exc):
        await self.b.close()

    async def contexts(self, children: bool = False) -> list[dict]:
        tree = (await self.b.send("browsingContext.getTree", {}))["contexts"]
        out, todo = [], list(tree)
        while todo:
            c = todo.pop(0)
            out.append(c)
            todo += (c.get("children") or []) if children else []
        return out

    async def js(self, ctx: str, expr: str):
        r = await self.b.send("script.evaluate", {"expression": expr, "target": {"context": ctx}, "awaitPromise": True})
        return None if r["type"] == "exception" else _value(r["result"])

    async def goto(self, ctx: str, url: str) -> None:
        await self.b.send("browsingContext.navigate", {"context": ctx, "url": url, "wait": "complete"}, timeout=45)

    async def text(self, url_part: str) -> str:
        for c in await self.contexts(children=True):
            if url_part in c["url"]:
                return await self.js(c["context"], "document.body ? document.body.innerText : ''") or ""
        return ""

    async def reset(self, urls: list[str]) -> None:
        tabs = await self.contexts()
        keep = tabs[0]["context"]
        for t in tabs[1:]:
            await self.b.send("browsingContext.close", {"context": t["context"]})
        await self.goto(keep, "about:blank")
        try:
            await self.b.send("storage.deleteCookies", {})
        except BiDiError:
            pass
        for u in urls:
            ctx = (await self.b.send("browsingContext.create", {"type": "tab", "background": True}))["context"]
            try:
                go = {"context": ctx, "url": u, "wait": "interactive"}
                await self.b.send("browsingContext.navigate", go, timeout=30)
            except Exception:
                pass


def _value(v):
    t = v.get("type")
    if t in ("string", "number", "boolean"):
        return v["value"]
    if t == "array":
        return [_value(x) for x in v["value"]]
    if t == "object":
        return {k if isinstance(k, str) else _value(k): _value(x) for k, x in v["value"]}
    return None


# ---------- tasks ----------


def nav(url: str) -> dict:
    return {"tools": [{"name": "navigate", "input": {"url": url}}]}


def steps(*items) -> dict:
    return {"tools": [{"name": "steps", "input": {"steps": list(items)}}]}


def text(t: str) -> dict:
    return {"text": t}


@dataclass
class Task:
    name: str
    prompt: str
    sites: list[str]
    check: object  # async (zen, answer) -> (passed, detail)
    open_tabs: list[str] = field(default_factory=list)
    script: list | None = None  # a scripted flow for --scripted (refs as a fresh process numbers them)


async def check_httpbin(z: Zen, answer: str):
    t = await z.text("httpbin.org/post")  # the echo, raw or in Firefox's JSON viewer
    if not t:
        return False, "no submitted httpbin result open"
    ok = all(re.search(rx, t, re.I) for rx in (r'custname\W+"?sam', r'size\W+"?large', r'topping\W+(\[\W*)?"?bacon'))
    return ok, " ".join(t.split())[:160]


async def check_wiki(z: Zen, answer: str):
    ctx = (await z.b.send("browsingContext.create", {"type": "tab", "background": True}))["context"]
    await z.goto(ctx, "https://en.wikipedia.org/wiki/Z%C3%BCrich")
    box = await z.js(ctx, "document.querySelector('.infobox')?.innerText || ''") or ""
    nums = {n.replace(",", "") for n in re.findall(r"\b\d{3},\d{3}\b", box)}
    said = {re.sub(r"[, '’]", "", n) for n in re.findall(r"\b\d{3}[, '’]?\d{3}\b", answer)}
    return bool(nums & said), f"answer {sorted(said)}, infobox {sorted(nums)[:6]}"


async def check_table(z: Zen, answer: str):
    return "Jason" in answer and re.search(r"\$?100(\.00)?\b", answer) is not None, answer[:120]


async def check_sauce(z: Zen, answer: str):
    t = await z.text("saucedemo.com/checkout-step-two")
    if not t:
        return False, "not on the checkout overview page"
    return "Onesie" in t and "Bike Light" in t and "Backpack" not in t, "overview reached"


async def check_upload(z: Zen, answer: str):
    t = await z.text("herokuapp.com/upload")
    ok = "File Uploaded!" in t or "File Uploaded!" in answer
    return ok, "uploaded" if ok else t[:120]


async def check_demoqa(z: Zen, answer: str):
    t = await z.text("demoqa.com/automation-practice-form")
    if "Thanks for submitting the form" not in t:
        return False, "no confirmation modal"
    want = ["Sam Rivera", "sam.rivera@example.com", "Male", "0795550123", "14 March,1994", "Maths", "Reading"]
    got = [w for w in want if w in t]
    return len(got) >= 6, f"{len(got)}/{len(want)} values in the confirmation"


async def check_ikea(z: Zen, answer: str):
    ctx = (await z.b.send("browsingContext.create", {"type": "tab", "background": True}))["context"]
    await z.goto(ctx, "https://www.ikea.com/us/en/shoppingcart/")
    await asyncio.sleep(6)
    t = (await z.js(ctx, "document.body.innerText") or "").lower()
    kinds = {"desk": r"\bdesk\b", "chair": r"chair", "lamp": r"lamp", "stand": r"monitor|laptop stand|riser",
             "cable": r"cable", "pot": r"plant pot|pot\b|planter"}  # fmt: skip
    found = [k for k, rx in kinds.items() if re.search(rx, t)]
    return len(found) >= 5, f"cart has {len(found)}/6 kinds"


async def check_tabs(z: Zen, answer: str):
    left = [c["url"] for c in await z.contexts() if any(c["url"].startswith(u[:30]) for u in TAB_URLS)]
    lines = [line for line in answer.splitlines() if "http" in line]
    return not left and len(lines) >= len(TAB_URLS), f"{len(left)} tabs left open, {len(lines)} linked lines"


async def check_sbb(z: Zen, answer: str):
    time_ok = re.search(r"\b([01]?\d|2[0-3])[:.][0-5]\d\b", answer)
    price_ok = re.search(r"CHF\s?\d+|\d+[.,]\d{2}\s?CHF|\d+\.-", answer)
    return bool(time_ok and price_ok), answer[:160]


FORM_JS = """(() => {
  const els = [...document.querySelectorAll('input,select,textarea')]
    .filter(e => !['hidden','submit','button'].includes(e.type));
  const req = els.filter(e => e.required || e.getAttribute('aria-required') === 'true');
  const filled = e => e.type === 'file' ? e.files.length > 0 : (e.value || '').trim() !== '';
  return {required: req.length, filled: req.filter(filled).length,
          cv: document.body.innerText.includes('sam-rivera-cv'), url: location.href};
})()"""


async def check_apply(z: Zen, answer: str):
    for c in await z.contexts(children=True):
        if "greenhouse.io" in c["url"]:
            f = await z.js(c["context"], FORM_JS)
            if f and f["required"]:
                ok = f["filled"] >= 0.8 * f["required"] and f["cv"] and "confirmation" not in f["url"]
                return ok, f"required {f['filled']}/{f['required']}, cv={f['cv']}"
    return False, "no Greenhouse form open"


SAUCE = [
    nav("https://www.saucedemo.com/"),
    steps(
        {"type": 'textbox "Username"', "text": "standard_user"},
        {"type": 'textbox "Password"', "text": "secret_sauce"},
        {"click": 'button "Login"'},
    ),
    nav("https://www.saucedemo.com/inventory-item.html?id=2"),  # the Onesie, $7.99
    steps({"click": 'button "Add to cart"'}),
    nav("https://www.saucedemo.com/inventory-item.html?id=0"),  # the Bike Light, $9.99
    steps({"click": 'button "Add to cart"'}),
    nav("https://www.saucedemo.com/cart.html"),
    steps(
        {"click": 'button "Checkout"'},
        {"type": 'textbox "First Name"', "text": "Sam"},
        {"type": 'textbox "Last Name"', "text": "Rivera"},
        {"type": 'textbox "Zip/Postal Code"', "text": "8001"},
        {"click": 'button "Continue"'},
    ),
    text("Checked out up to the overview: Sauce Labs Onesie and Sauce Labs Bike Light."),
]

TASKS = [
    Task("apply", f"Apply for Mozilla's Firefox installer & updater job (remote France) with my CV, at {CV}. I found "
         f"it on their careers site. {ME} Fill it all in, but don't submit. Keep your reply short.",
         ["mozilla.org", "greenhouse.io"], check_apply),
    Task("ikea", "Fill my IKEA cart for a small desk corner: a white desk about 47\" wide, a desk chair, a desk lamp, "
         "a monitor stand, a cable tray and a small plant pot. Cheapest decent one of each from ikea.com/us, a guest "
         "cart is fine. Don't check out. When you're done, just list what you added and the total.", ["ikea.com"],
         check_ikea),
    Task("tabs", "Way too many tabs open in Zen. Skim them all, give me one line on each (with the link), then close "
         "them.", ["*"], check_tabs, TAB_URLS),
    Task("httpbin", "Order a large pizza with bacon on httpbin.org/forms/post for Sam, then submit it.",
         ["httpbin.org"], check_httpbin, script=[
             nav("https://httpbin.org/forms/post"),
             steps({"type": 'textbox "Customer name:"', "text": "Sam"}, {"click": 'radio "Large"'},
                   {"click": 'checkbox "Bacon"'}, {"click": 'button "Submit order"'}),
             text("Ordered a large pizza with bacon for Sam."),
         ]),
    Task("wiki", "According to English Wikipedia, what is the population of the city of Zürich in the article's "
         "infobox, and as of which year? Answer in one line.", ["wikipedia.org"], check_wiki, script=[
             nav("https://en.wikipedia.org/wiki/Z%C3%BCrich"),
             {"tools": [{"name": "find", "input": {"query": "Population"}}]},
             text("(scripted: no model to read the answer)"),
         ]),
    Task("sauce", "On saucedemo.com, log in as standard_user with password secret_sauce, add the two cheapest products "
         "to the cart, and check out as Sam Rivera, postal code 8001, up to the overview page. Don't click Finish.",
         ["saucedemo.com"], check_sauce, script=SAUCE),
    Task("upload", f"Upload my CV, {CV}, on the file upload page of the-internet.herokuapp.com and tell me what the "
         "page says.", ["herokuapp.com"], check_upload, script=[
             nav("https://the-internet.herokuapp.com/upload"),
             {"tools": [{"name": "upload", "input": {"ref": "r26", "paths": [str(CV)]}}]},
             steps({"click": 'button "Upload"'}),
             text("The page says: File Uploaded!"),
         ]),
    Task("demoqa", "Fill in the student registration form at demoqa.com/automation-practice-form for Sam Rivera, "
         "sam.rivera@example.com, male, mobile 0795550123, born 14 March 1994, subjects Maths and Computer Science, "
         "hobby Reading, current address Bahnhofstrasse 1, Zürich, state Rajasthan, city Jaipur. Then submit it.",
         ["demoqa.com"], check_demoqa),
    Task("table", "On the-internet.herokuapp.com/tables, who in the first table has the largest amount due, and how "
         "much? One line.", ["herokuapp.com"], check_table, script=[
             nav("https://the-internet.herokuapp.com/tables"),
             {"tools": [{"name": "get_text", "input": {}}]},
             text("Jason Doe, $100.00."),
         ]),
    Task("sbb", "Find the first train from Zürich HB to Genève tomorrow after 8am on sbb.ch and tell me the departure "
         "time and the cheapest second-class price shown. Don't buy anything. One line.", ["sbb.ch"], check_sbb),
]  # fmt: skip


# ---------- running ----------


def config_for(task: Task, run: Path, work: Path, profile: str, port: int) -> dict:
    state = run / "state"
    state.mkdir(parents=True, exist_ok=True)
    allow = "dangerously_allow_all_sites = true" if task.sites == ["*"] else f"allowlist = {json.dumps(task.sites)}"
    cfg = run / "config.toml"
    cfg.write_text(
        f'{allow}\nport = {port}\nprofile = "{profile}"\nprompts = true\nauto_launch = false\n'
        f'upload_dirs = ["{work}", "{CV.parent}"]\naudit_log = "{state}/audit.jsonl"\nreport_dir = "{state}/reports"\n'
    )
    return {**os.environ, "ZENPILOT_CONFIG": str(cfg), "ZENPILOT_STATE": str(state)}


async def run_one(task: Task, args, n: int) -> dict | None:
    if args.scripted and task.script is None:
        return None
    label = "scripted" if args.scripted else args.model
    run = OUT / "runs" / f"{task.name}-{label}-{n}-{time.strftime('%H%M%S')}"
    work = run / "work"
    work.mkdir(parents=True)
    env = config_for(task, run, work, args.profile, args.port)
    async with Zen(args.port) as z:
        await z.reset(task.open_tabs)
    cmd = [sys.executable, "-c", "from zenpilot.cli import main; main()", "chat", task.prompt, "--json", "--yes"]
    if args.scripted:
        (run / "script.json").write_text(json.dumps(task.script))
        cmd += ["--script", str(run / "script.json")]
    else:
        cmd += ["--model", args.model, "--spend", str(args.spend)]
    t0 = time.monotonic()
    with (run / "events.jsonl").open("w") as out:
        try:
            subprocess.run(cmd, env=env, stdout=out, stderr=subprocess.STDOUT, timeout=TIMEOUT, cwd=work)
        except subprocess.TimeoutExpired:
            pass
    wall = round(time.monotonic() - t0, 1)
    events = [json.loads(line) for line in (run / "events.jsonl").read_text().splitlines() if line.startswith("{")]
    summary = next((e for e in events if e.get("type") == "summary"), {"reason": "crashed", "answer": ""})
    failed = sum(1 for e in events if e.get("type") == "step" and e.get("status") == "failed")
    rec = {"task": task.name, "model": label, "n": n, "run": run.name, "wall_s": wall, "failed_steps": failed,
           **{k: summary.get(k) for k in ("reason", "approvals", "approved", "questions", "steps", "usd",
                                          "tokens_in", "tokens_out", "answer")}}  # fmt: skip
    await asyncio.sleep(1)
    try:
        async with Zen(args.port) as z:
            rec["pass"], detail = await task.check(z, summary.get("answer") or "")
            rec["check"] = str(detail)[:200]
    except Exception as e:
        rec["pass"], rec["check"] = False, f"checker failed: {e!r}"
    with (OUT / "results.jsonl").open("a") as f:
        f.write(json.dumps(rec) + "\n")
    mark = "PASS" if rec["pass"] else "FAIL"
    print(
        f"{mark} {task.name:8} {label:18} {wall:6.1f}s {rec['steps'] or 0:3} steps {rec['approvals'] or 0:2} approvals "
        f"{rec['questions'] or 0:2} questions ${rec['usd'] or 0:.3f}  {rec['check']}",
        flush=True,
    )
    for a in rec["approved"] or []:
        print(f"      approved: {a}")
    return rec


def report() -> None:
    path = OUT / "results.jsonl"
    recs = [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []
    for model in sorted({r["model"] for r in recs}):
        rs = [r for r in recs if r["model"] == model]
        print(f"\n{model}: {sum(r['pass'] for r in rs)}/{len(rs)} passed")
        print(f"  {'task':9}{'pass':>6}{'approvals':>11}{'questions':>11}{'steps':>7}{'cost':>9}{'time':>8}")
        for t in TASKS:
            tr = [r for r in rs if r["task"] == t.name]
            if not tr:
                continue
            a = {
                k: sum(r.get(k) or 0 for r in tr) / len(tr)
                for k in ("approvals", "questions", "steps", "usd", "wall_s")
            }
            print(
                f"  {t.name:9}{sum(r['pass'] for r in tr):>4}/{len(tr)}{a['approvals']:>11.1f}{a['questions']:>11.1f}"
                f"{a['steps']:>7.1f}{a['usd']:>9.3f}{a['wall_s']:>7.0f}s"
            )


def ensure_cv() -> None:
    """The upload tasks need a file: a stand-in CV in bench-chat/ when the demo one isn't there."""
    if not CV.exists():
        OUT.mkdir(exist_ok=True)
        CV.write_bytes(b"%PDF-1.4\n% stand-in CV for the zenpilot bench\n%%EOF\n")


async def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--model", default="claude-sonnet-5-5")
    p.add_argument("--tasks", default=",".join(t.name for t in TASKS))
    p.add_argument("--repeat", type=int, default=1)
    p.add_argument("--spend", type=float, default=2.0, help="spend cap per task, dollars")
    p.add_argument("--scripted", action="store_true", help="play the scripted flows instead of a model")
    p.add_argument("--profile", default="zp-test-bench")
    p.add_argument("--port", type=int, default=9404)
    p.add_argument("--report", action="store_true")
    a = p.parse_args()
    if a.report:
        report()
        return 0
    if not a.scripted and not os.environ.get("ANTHROPIC_API_KEY"):
        sys.exit("Set ANTHROPIC_API_KEY, or pass --scripted.")
    if not a.profile.startswith("zp-test") and a.profile != zen.DEFAULT_PROFILE:
        sys.exit("Use a throwaway profile named zp-test..., never one you browse with.")
    ensure_cv()
    OUT.mkdir(exist_ok=True)
    profile = zen.profile_path(a.profile) or zen.create_profile(a.profile)
    # Plain-text JSON pages, so the httpbin check can parse the echo (test profile only).
    zen.ensure_prefs(profile, [zen.SAFE_PREF, zen.WELCOME_PREF, zen.DIALOG_PREF, zen.UPLOAD_PREF,
                               ("devtools.jsonview.enabled", "false")])  # fmt: skip
    started = zen.launch(a.profile, a.port, prefs=[zen.UPLOAD_PREF])
    try:
        names = a.tasks.split(",")
        for n in range(1, a.repeat + 1):
            for task in [t for t in TASKS if t.name in names]:
                await run_one(task, a, n)
    finally:
        if started and (pid := zen.holder(profile)):
            zen.quit_zen(pid, profile, timeout=120)
    report()
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
