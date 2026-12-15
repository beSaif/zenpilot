"""Browser operations over WebDriver BiDi: tabs, page reading and trusted input."""

import asyncio
import base64
import json
import os
import re
import time
from collections import Counter, deque
from collections.abc import Awaitable, Callable, Iterable
from contextlib import asynccontextmanager, suppress
from contextvars import ContextVar
from dataclasses import replace
from http.client import responses
from importlib.resources import files
from pathlib import PurePosixPath
from urllib.parse import unquote, urlsplit

import websockets

from . import handover
from .bidi import BiDi, BiDiError, ready, settle
from .gate import Gate, card
from .safety import Blocked, allow_hint, domain_of, load_state, save_state, untrusted
from .tree import (
    COUNT_MS,
    COUNT_TO,
    FIND_MS,
    MAX_ITEMS,
    WALKER_JS,
    Item,
    Ref,
    Refs,
    mark_unique,
    render,
    text_matches,
    unwrap,
)
from .zen import check_listener, frontmost, in_use, quit_keys

# BiDi errors that mean "this node or frame no longer exists".
STALE_ERRORS = {"no such node", "no such element", "stale element reference", "detached shadow root", "no such frame"}
ENTER, BACKSPACE, SHIFT = "\ue007", "\ue003", "\ue008"  # WebDriver key codes
# Shift+Enter makes a line break in chat composers too, where plain Enter would send.
SPECIAL_KEYS = {"\n": (SHIFT, ENTER), "\t": "\ue004"}
MODIFIERS = {
    "ctrl": "\ue009",
    "control": "\ue009",
    "shift": SHIFT,
    "alt": "\ue00a",
    "option": "\ue00a",
    "cmd": "\ue03d",
    "command": "\ue03d",
    "meta": "\ue03d",
}
PASTE_MODIFIERS = {"ctrl", "control", "cmd", "command", "meta"}
NAMED_KEYS = {
    "enter": ENTER,
    "return": ENTER,
    "tab": "\ue004",
    "escape": "\ue00c",
    "esc": "\ue00c",
    "backspace": BACKSPACE,
    "delete": "\ue017",
    "insert": "\ue016",
    "space": " ",
    "arrowup": "\ue013",
    "arrowdown": "\ue015",
    "arrowleft": "\ue012",
    "arrowright": "\ue014",
    "home": "\ue011",
    "end": "\ue010",
    "pageup": "\ue00e",
    "pagedown": "\ue00f",
    **{f"f{n}": chr(0xE031 + n - 1) for n in range(1, 13)},
}
WAIT_TEXT_JS = '(t) => (document.body?.innerText || "").includes(t)'
WAIT_VISIBLE_JS = "(el) => el.isConnected && el.getClientRects().length > 0"
WAIT_POLL_SECONDS = 0.25
READY_JS = "() => document.readyState"
HISTORY_STEPS = {"back": -1, "forward": 1}
# The tab ({"id", "context"}) an input action loaded a page in. Per call, since tool calls run
# at the same time: each MCP request runs in its own task, with its own copy.
landed: ContextVar[dict | None] = ContextVar("landed", default=None)
_pending: set[asyncio.Future] = set()  # activate commands whose reply nothing waits for
NETWORK_IDLE_MS = 500  # with no request in flight for this long, wait_for's network_idle holds
SETTLE_MS = 400  # a page whose URL and requests stayed still this long is done going somewhere
SETTLE_SECONDS = 3  # the longest a history step or a move within the page waits for that
# Firefox allows one BiDi session. Releasing it when idle lets Claude Desktop and
# several Claude Code sessions take turns. Zen renames every tab and node in a new
# session, so tabs get their old ids back by URL, and refs are found again by role and name.
IDLE_RELEASE_SECONDS = 120
# Processes also hand Zen over when one waits for it (handover.py); zenpilots from before that only
# let go after IDLE_RELEASE_SECONDS, and can't be asked to.
OLD_PEER = (
    "Zen already has an active automation session. Either another zenpilot (Claude Desktop or Claude Code) "
    "is using it, or a previous one was killed without ending its session; in that case Zen must be restarted. "
    "If it's an older zenpilot, it lets go after 2 minutes without a call: update zenpilot for Claude Code "
    "(or Claude Desktop) to hand over faster."
)
ORPHANED = (
    "Zen needs a restart before zenpilot can use it: it still holds an automation session that nothing is "
    f"connected to any more. Waiting won't help. Ask the user to quit Zen ({quit_keys()}) and retry."
)
# While zenpilot acts in a tab (navigate, back/forward/reload, a click, a key, a step), the navigation
# guard holds that tab's top-level navigations until the allowlist is checked, so an action, or a
# redirect it leads to, never sends a request (with the user's cookies) to a site that isn't allowed.
# An input action may open a tab, so for its length every tab's requests are held, to catch that tab's
# first. The guard is gone once the action ends: the user's own browsing is never held.
NEW_TAB_STOP_WAIT = 0.5  # how long an action waits to see whether a tab it opened was stopped
STOPPED_URL_CHARS = 200  # of the URL a stop note quotes: it's the page's, and can be any length
FRAME_DEPTH = 32  # frames nested deeper than this aren't placed in a tab: the gate holds what they send
_NO_OPENER_INFO = object()  # contextCreated without originalOpener: an older Zen
# After an idle release the badge says zenpilot let go, then goes by itself this much later. It
# can't be told to go: the session has ended by then. Without it, the badge just vanished, and
# the user, left with no Pause button, thought zenpilot was gone.
RELEASED_SECONDS = 10
WAITING_SECONDS = 8  # with no tool call for this long, the badge says Claude is idle, without the glow
STEPS = 5  # recent actions the badge lists when its text is clicked
READ_RETRIES = 3  # extra read_page attempts, 0.5s apart, while the page is near-empty
UNCHANGED = "\nThe page outline didn't change (yet)."
KEY_WAIT_SECONDS = 2  # how long ref_by_key waits for a control to show up, e.g. on a page still rendering
MAX_NEAR = 400  # find matches that get where they are added, about as many as fit in its result
NEAR_CHARS = 60  # of each match's where
CONSOLE_LIMIT = 200  # console entries kept per tab
CONSOLE_CHARS = 2000  # of one entry's text or URL; pages can log strings of any size
NETWORK_LIMIT = 500  # requests kept per tab
BODY_BYTES = 1_000_000  # Zen keeps response bodies up to this size for network_request
SECRET_HEADERS = {"cookie", "set-cookie", "authorization", "proxy-authorization"}  # never kept
MAX_ADDED, MAX_REMOVED = 30, 8  # lines of page changes shown after an action; more removed ones become a count
CONTEXT_CHARS = 40  # of the dialog or form name an added line is prefixed with
DIALOG_CHARS = 1000  # of a dialog's message, which the page chooses
DOWNLOAD_CHARS = 100  # of a download's file name, which the site chooses
DOWNLOAD_LIMIT = 50  # downloads remembered, to report when they finish
DOWNLOAD_WAIT = 3  # seconds an action waits for a download it started to finish
BLOCKED_DOWNLOAD = "a file from a site that isn't allowed"  # in place of the name that site chose
# Firefox 144 added downloadWillBegin and 145 downloadEnd; subscribing to an unknown event fails.
DOWNLOAD_EVENTS = ["browsingContext.downloadWillBegin", "browsingContext.downloadEnd"]
# A page that changes its URL in place (history.pushState, a #fragment) fires one of these, not a navigation.
MOVE_EVENTS = ["browsingContext.historyUpdated", "browsingContext.fragmentNavigated"]
# No middle button: on Linux it pastes the text the user last selected, and the page can read it.
BUTTONS = {"left": 0, "right": 2}
DRAG_STEPS = 4  # pointer moves between a drag's two ends
DRAG_STEP_MS = 50  # per move: Firefox fires dragenter and dragover only for moves that take a while
# Without this, Zen dismisses alert, confirm and prompt dialogs by itself, so clicking "Delete"
# behind a "Delete this?" confirm silently does nothing. Left open, they're answered with
# handle_dialog. beforeunload keeps its default (leave the page), so navigating never gets stuck.
CAPABILITIES = {
    "alwaysMatch": {"unhandledPromptBehavior": {"alert": "ignore", "confirm": "ignore", "prompt": "ignore"}}
}

# The badge (zenpilot's logo and name, so it isn't taken for Claude's own browser extension,
# with Pause and Stop buttons) and a glow and ring around the page in the logo's orange.
# It runs in a sandbox, so the page's scripts can't reach it or fake its buttons, and sits in
# a closed shadow root outside <body>, so read_page and get_text don't see it.
# The host gets the top z-index itself: as a fixed element it's a stacking context, so the
# z-indexes inside only order its own children, and a page's sticky header would cover the glow.
# state: "on", "waiting" (no tool call for a while), "paused", "pausing" and "stopping" (the user
# pressed the button during an action), "stopped", "needs" (an OS popup waits for the user),
# "released" (zenpilot let go of Zen when idle), "hidden" (for screenshots) or "off". text is the
# second line; steps the recent actions.
# "stopping" has no buttons: Stop is already pressed, and Dismiss comes once the step is done.
# "released" has none either, as nothing listens to them any more; it goes by itself after linger
# ms. A CSS animation hides it then too, in case the sandbox, and its timer, ended with the session.
# A button sends [name, where it was clicked] (null from the keyboard), so zenpilot can tell
# the user's click from its own synthetic one landing on the badge.
BADGE_JS = """(state, send, text, steps, linger) => {
  let b = globalThis.zenpilotBadge;
  clearTimeout(b?.timer);  // a badge that let go of Zen stays if Claude is back before it goes
  if (state === "off") { b?.host.remove(); globalThis.zenpilotBadge = null; return; }
  // Taken out of the page, say by document.open(), which also drops its listeners: build a new one.
  if (b && !b.host.isConnected) b = null;
  if (!b) {
    // One that an earlier session's sandbox left, still saying zenpilot let go, would show beside it.
    for (const old of document.querySelectorAll("zenpilot-badge")) old.remove();
    const host = document.createElement("zenpilot-badge");
    const root = host.attachShadow({mode: "closed"});
    // A constructed sheet, not a <style>: pages whose CSP allows no inline styles (Google's) would drop that.
    const sheet = new CSSStyleSheet();
    sheet.replaceSync(`
      :host { all: initial !important; display: block !important; position: fixed !important;
        z-index: 2147483647 !important; width: 0; height: 0; --accent: 232, 96, 60; }
      :host([hidden]) { display: none !important; }
      .pill { --word: #ffa585; position: fixed; left: 12px; bottom: 12px;
        z-index: 2147483647; box-sizing: border-box; max-width: min(380px, calc(100vw - 24px));
        padding: 6px 6px 6px 12px; border-radius: 18px; background: rgba(24, 24, 27, .96); color: #fff;
        box-shadow: 0 0 0 1px rgba(255, 255, 255, .14), 0 4px 16px rgba(0, 0, 0, .35);
        font: 400 12px/16px -apple-system, BlinkMacSystemFont, system-ui, sans-serif; }
      .row { display: flex; align-items: center; gap: 6px; }
      .info { flex: 1; min-width: 0; }
      .head { display: flex; align-items: center; gap: 5px; white-space: nowrap; }
      svg { width: 14px; height: 14px; flex: none; }
      b { font-weight: 700; }
      .word { color: var(--word); font-weight: 600; overflow: hidden; text-overflow: ellipsis; }
      .word::before { content: "\u00b7"; margin-right: 5px; color: rgba(255, 255, 255, .5); }
      button { all: unset; box-sizing: border-box; flex: none; height: 28px; padding: 0 11px;
        border-radius: 14px; cursor: pointer; font: 600 13px/28px -apple-system, BlinkMacSystemFont,
        system-ui, sans-serif; background: rgba(255, 255, 255, .16); color: #fff; }
      button:hover { background: rgba(255, 255, 255, .26); }
      button[hidden] { display: none; }
      button:focus-visible { outline: 2px solid #fff; outline-offset: 2px; }
      .stop { background: #c8461f; }
      .stop:hover { background: #a93a19; }
      button.text { display: block; max-width: 100%; height: auto; padding: 0; border-radius: 3px;
        background: none; font: inherit; color: rgba(255, 255, 255, .85); cursor: default;
        overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
      button.text.more { cursor: pointer; }
      button.text.more:hover { text-decoration: underline; }
      [data-state=paused] .text, [data-state=stopped] .text, [data-state=needs] .text,
        [data-state=waiting] .text, [data-state=released] .text { white-space: normal; }
      .steps { margin: 2px 0 6px; padding: 0 0 6px; list-style: none; border-bottom: 1px solid rgba(255, 255, 255, .14);
        color: rgba(255, 255, 255, .75); font-size: 11px; line-height: 15px; }
      .steps li { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
      .steps[hidden] { display: none; }
      .live { position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%); }
      .glow, .ring { position: fixed; inset: 0; pointer-events: none; z-index: 2147483646; }
      .glow { box-shadow: inset 0 0 6px 2px rgba(var(--accent), .8), inset 0 0 22px 5px rgba(var(--accent), .45),
          inset 0 0 56px 10px rgba(var(--accent), .2);
        animation: breathe 3s ease-in-out infinite; }
      /* Solid, between a dark and a light line, so it shows on white, dark and orange pages alike. */
      .ring { box-shadow: inset 0 0 0 1px rgba(0, 0, 0, .55), inset 0 0 0 4px rgb(var(--accent)),
          inset 0 0 0 5px rgba(255, 255, 255, .8); }
      [data-state=paused] ~ .glow { animation: none; opacity: .4; }
      [data-state=needs], [data-state=needs] ~ * { --accent: 245, 165, 36; --word: #fcd34d; }
      [data-state=needs] { box-shadow: 0 0 0 2px rgb(var(--accent)), 0 4px 16px rgba(0, 0, 0, .35); }
      [data-state=paused], [data-state=pausing], [data-state=stopping] { --word: #e4e4e7; }
      [data-state=stopped], [data-state=released] { --word: #d4d4d8; }
      [data-state=stopped] svg, [data-state=released] svg { filter: grayscale(1); opacity: .7; }
      [data-state=waiting] ~ .glow, [data-state=waiting] ~ .ring,
        [data-state=stopped] ~ .glow, [data-state=stopped] ~ .ring,
        [data-state=released] ~ .glow, [data-state=released] ~ .ring { display: none; }
      [data-state=released] { padding-right: 12px; animation: leave .3s ease-in var(--linger) forwards; }
      @keyframes breathe { 50% { opacity: .7; } }
      @keyframes leave { to { opacity: 0; visibility: hidden; } }
      @media (prefers-reduced-motion: reduce) { .glow { animation: none; } }
    `);
    root.adoptedStyleSheets = [sheet];
    root.innerHTML = `<div class="pill" role="region" aria-label="zenpilot">
      <ol class="steps" hidden></ol>
      <div class="row"><div class="info"><div class="head">LOGO<b>zenpilot</b><span class="word"></span></div>
        <button type="button" class="text"></button></div>
        <button type="button" data-send="pause" aria-label="Pause Claude">Pause</button>
        <button type="button" data-send="resume" aria-label="Resume Claude">Resume</button>
        <button type="button" data-send="stop" class="stop" aria-label="Stop Claude">Stop</button>
        <button type="button" data-send="dismiss" aria-label="Dismiss zenpilot">Dismiss</button></div>
      <span class="live" aria-live="polite"></span></div><div class="glow"></div><div class="ring"></div>`;
    const $ = (s) => root.querySelector(s);
    b = globalThis.zenpilotBadge = {host, pill: $(".pill"), word: $(".word"), text: $(".text"),
      steps: $(".steps"), live: $(".live"), buttons: root.querySelectorAll("[data-send]"), state: ""};
    // A mouse press doesn't take focus from the page, so Claude's next keys still go to its field.
    root.addEventListener("mousedown", (e) => e.preventDefault());
    root.addEventListener("click", (e) => {
      const button = e.target.closest?.("button");
      if (!e.isTrusted || !button) return;
      if (button === b.text) {
        if (!b.steps.children.length) return;
        b.steps.hidden = !b.steps.hidden;
        b.text.setAttribute("aria-expanded", String(!b.steps.hidden));
        return;
      }
      // At once for a click; for a key, zenpilot decides whether it was the user's and then hides it.
      if (button.dataset.send === "dismiss" && e.detail) { host.remove(); globalThis.zenpilotBadge = null; }
      b.send([button.dataset.send, e.detail ? [e.clientX, e.clientY, e.screenX, e.screenY] : null]);
    });
  }
  b.send = send;
  if (!b.host.isConnected) document.documentElement.append(b.host);
  b.host.hidden = state === "hidden";
  if (state === "hidden") return;
  const words = {on: "Working", waiting: "Idle", paused: "Paused", pausing: "Pausing", stopping: "Stopping",
    stopped: "Stopped", needs: "Needs you", released: "Idle"};
  const shown = {on: "pause stop", waiting: "pause stop", paused: "resume stop", pausing: "resume stop",
    needs: "stop", stopped: "dismiss"}[state]?.split(" ") || [];
  b.pill.dataset.state = state;
  b.word.textContent = words[state] || "";
  b.text.textContent = b.text.title = text || "";
  for (const button of b.buttons) button.hidden = !shown.includes(button.dataset.send);
  const li = (s) => Object.assign(document.createElement("li"), {textContent: s});
  // The newest step is often the second line already; list it only when it isn't.
  steps = (steps || []).filter((s, i, all) => i < all.length - 1 || s !== text);
  b.steps.replaceChildren(...steps.map(li));
  b.text.classList.toggle("more", b.steps.children.length > 0);
  // It only expands with steps to show.
  if (!b.steps.children.length) { b.steps.hidden = true; b.text.removeAttribute("aria-expanded"); }
  else b.text.setAttribute("aria-expanded", String(!b.steps.hidden));
  // Announce changes of state, not every action.
  if (state !== b.state) b.live.textContent = state === "on" ? "zenpilot is working" : words[state] + ". " + text;
  b.state = state;
  if (state === "released") {
    b.pill.style.setProperty("--linger", linger + "ms");
    b.timer = setTimeout(() => {
      b.host.remove();
      if (globalThis.zenpilotBadge === b) globalThis.zenpilotBadge = null;
    }, linger);
  }
}""".replace(
    "LOGO", (files("zenpilot") / "logo.svg").read_text().strip().replace("<svg ", '<svg aria-hidden="true" ', 1)
)

# Whether the page shows a captcha the user has to solve: "shown", "solved", or "" for no sign of one.
# Shown is a challenge page (Cloudflare's, Amazon's, PerimeterX's) or a captcha frame the user can see.
# reCAPTCHA's invisible badge and the challenge frames captchas load hidden don't count, so a page that
# only has a captcha "just in case" doesn't. Matched on the path too: reCAPTCHA is also on recaptcha.net.
CAPTCHA_JS = r"""() => {
  const pages = '#challenge-form, #challenge-stage, #px-captcha, form[action*="validateCaptcha"]';
  if (document.querySelector(pages)) return "shown";
  // A solved widget stays on the page, ticked: its answer goes in a field of the page's form.
  const answers = '[name="g-recaptcha-response"], [name="h-captcha-response"], [name="cf-turnstile-response"]';
  if ([...document.querySelectorAll(answers)].some(a => a.value)) return "solved";
  const src = new RegExp(["/recaptcha/(api2|enterprise)/(anchor|bframe)", "hcaptcha\\.com/",
    "challenges\\.cloudflare\\.com/", "arkoselabs\\.com/", "funcaptcha\\.com/", "captcha-delivery\\.com/"].join("|"));
  return [...document.querySelectorAll("iframe")].some(f => {
    if (!src.test(f.src) || f.src.includes("size=invisible")) return false;
    const r = f.getBoundingClientRect();  // hidden ones are often parked far above the page
    return r.width >= 30 && r.height >= 30 && r.bottom + scrollY > 0 && r.right + scrollX > 0 &&
      f.checkVisibility({visibilityProperty: true, opacityProperty: true});
  }) ? "shown" : "";
}"""
# Turnstile keeps its frame in a closed shadow root, out of the page's sight, so it's found in the frame tree.
TURNSTILE = "challenges.cloudflare.com/cdn-cgi/challenge-platform/"


def _frame_urls(contexts: list[dict]) -> list[str]:
    return [u for c in contexts for u in [c["url"], *_frame_urls(c.get("children") or [])]]


# Where a click on the element lands, as WebDriver aims it: the middle of the visible part of its
# first box. [x, y] in its frame's viewport, then on the screen (null if Zen doesn't say).

CLICK_POINT_JS = """(el) => {
  const r = el.getClientRects()[0];
  if (!r) return null;
  const x = Math.floor((Math.max(r.left, 0) + Math.min(r.right, innerWidth)) / 2);
  const y = Math.floor((Math.max(r.top, 0) + Math.min(r.bottom, innerHeight)) / 2);
  const sx = globalThis.mozInnerScreenX, sy = globalThis.mozInnerScreenY;
  return [x, y, typeof sx === "number" ? sx + x : null, typeof sy === "number" ? sy + y : null];
}"""
# Hides the badge while zenpilot clicks at a point under it, so the click reaches the page.
# screen: the point is on the screen, not in the viewport. The badge's next render shows it again.
CLEAR_BADGE_JS = """(x, y, screen) => {
  const b = globalThis.zenpilotBadge;
  if (!b || b.host.hidden || !b.host.isConnected) return false;
  if (screen) { x -= mozInnerScreenX; y -= mozInnerScreenY; }
  const r = b.pill.getBoundingClientRect();
  if (x < r.left - 2 || x > r.right + 2 || y < r.top - 2 || y > r.bottom + 2) return false;
  b.host.hidden = true;
  return true;
}"""

# The floating panel (extension/float.js) is a closed shadow host marked data-zenpilot-ui. It is
# hidden where an action would land, or everywhere for a screenshot, and shown again after. Hidden,
# never exempted from the click: a page element that fakes the marker only hides itself.
# screen: the point is on the screen, not in the viewport; no point hides all.
OWN_UI = "zenpilot-float"
HIDE_OWN_UI_JS = """(x, y, screen) => {
  const hide = (el) => { el.style.setProperty("visibility", "hidden", "important"); el.dataset.zenpilotHidden = ""; };
  if (x === null) {
    const all = document.querySelectorAll("[data-zenpilot-ui]");
    all.forEach(hide);
    return all.length > 0;
  }
  if (screen) { x -= mozInnerScreenX; y -= mozInnerScreenY; }
  let n = 0;
  for (let el = document.elementFromPoint(x, y); el?.matches("[data-zenpilot-ui]") && n < 5; n++) {
    hide(el);
    el = document.elementFromPoint(x, y);
  }
  return n > 0;
}"""
SHOW_OWN_UI_JS = """() => {
  for (const el of document.querySelectorAll("[data-zenpilot-hidden]")) {
    el.style.removeProperty("visibility");
    delete el.dataset.zenpilotHidden;
  }
}"""

# Show me mode: guide.js points a cursor at a control, highlights it and says what to do, then tells
# zenpilot over this channel what the user did. It runs in the sandbox, so the page can't fake it.
GUIDE_CHANNEL = "zenpilot-guide"
GUIDE_ENDS = {"done", "do", "skip", "stop", "gone"}  # what the user can do that ends the wait for a step
GUIDE_SETTLE = 0.8  # after the user's action, how long the page gets to react before its changes are read
GUIDE_WRONG = 5  # other places the user clicked, remembered per step


def _guide_js() -> str:
    return (files("zenpilot") / "guide.js").read_text()


def _obj(d: dict) -> dict:
    """A flat dict as a BiDi object argument."""
    return {"type": "object", "value": [[k, _arg(v)] for k, v in d.items()]}


SHOT_MAX = 1024  # default longer side of a screenshot, in pixels: about 870 tokens for a 16:10 viewport
# An element's size, or the viewport's without one, in CSS pixels, with the device pixel ratio. null if detached.
BOX_JS = """(el) => {
  if (el && !el.isConnected) return null;
  const r = el ? el.getBoundingClientRect() : {width: innerWidth, height: innerHeight};
  return [r.width, r.height, devicePixelRatio];
}"""
# Wait for a repaint after a pixel ratio change; background tabs don't run animation frames, so not forever.
REPAINT_JS = """() => new Promise((done) => {
  requestAnimationFrame(() => requestAnimationFrame(done));
  setTimeout(done, 200);
})"""

# Scrolls the element into view and reports anything covering its center.
PREPARE_JS = """(el) => {
  if (!el.isConnected) return ["stale", "", "", ""];
  el.scrollIntoView({block: "center", inline: "center", behavior: "instant"});
  const r = el.getBoundingClientRect();
  if (r.width === 0 || r.height === 0) return ["hidden", el.tagName, "", ""];
  const top = el.getRootNode().elementFromPoint?.(r.left + r.width / 2, r.top + r.height / 2);
  const ok = !top || el === top || el.contains(top) || top.contains(el) || top.control === el;
  const classes = typeof top?.className === "string" ? top.className.trim().split(/\\s+/).filter(Boolean) : [];
  const cover = ok ? "" : top.tagName.toLowerCase() + (top.id ? "#" + top.id : "") +
    (classes.length ? "." + classes.slice(0, 2).join(".") : "");
  return ["ok", el.tagName, cover, el.tagName === "INPUT" ? el.type : ""];
}"""

SELECT_CONTENT_JS = """(el) => {
  if (typeof el.select === "function" && el.type !== "file") el.select();
  else if (el.isContentEditable) getSelection().selectAllChildren(el);
}"""

# Inputs whose native UI can't be typed into like a text field: Firefox splits dates and
# times into segments, and color opens a dialog. These get their value set directly.
VALUE_INPUTS = {
    "date": "YYYY-MM-DD",
    "time": "HH:MM (24-hour)",
    "datetime-local": "YYYY-MM-DDTHH:MM",
    "month": "YYYY-MM",
    "week": "YYYY-Www",
    "color": "#rrggbb",
    "range": "a number",
}

# Uses the prototype's setter so frameworks like React notice the change.
SET_VALUE_JS = """(el, v) => {
  if (el.disabled || el.readOnly) return null;
  el.focus();
  const set = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set;
  const old = el.value;
  set.call(el, v);
  if (v && !el.value) {  // invalid for this type: the browser cleared it, so put the old value back
    set.call(el, old);
    return "";
  }
  el.dispatchEvent(new Event("input", {bubbles: true}));
  el.dispatchEvent(new Event("change", {bubbles: true}));
  return el.value;
}"""

# The text of one element, or else of the page's main part, from offset: [title, length, text, end].
# null if the element is gone, "hidden" if it isn't shown (its innerText would then be all of its
# text, shown or not). Offsets count UTF-16 units, as JS does, and don't split an emoji.
GET_TEXT_JS = """(max, offset, el) => {
  if (el && !el.isConnected) return null;
  if (el && !el.checkVisibility() && getComputedStyle(el).display !== "contents") return "hidden";
  const articles = document.querySelectorAll("article");
  const root = el || document.querySelector("main, [role=main]") ||
    (articles.length === 1 ? articles[0] : document.body);
  const text = (root?.innerText || "").replace(/[ \\t]+\\n/g, "\\n").replace(/\\n{3,}/g, "\\n\\n").trim();
  if (offset > 0 && /[\\uDC00-\\uDFFF]/.test(text[offset] || "")) offset++;  // not half an emoji
  let end = Math.min(offset + max, text.length);
  if (end > offset + 1 && end < text.length && /[\\uD800-\\uDBFF]/.test(text[end - 1])) end--;
  return [document.title, text.length, text.slice(offset, end), end];
}"""

# Where each control is, so same-named ones can be told apart: the rest of the text of its list
# item, table row or small card ["in", text], else the heading before it ["under", text], or null.
NEAR_JS = """(...els) => {
  const norm = (s) => (s || "").replace(/\\s+/g, " ").trim();
  const clip = (s) => (s.length > 60 ? s.slice(0, 59) + "…" : s);
  const parentOf = (el) => el.assignedSlot || el.parentElement || el.getRootNode().host || null;
  const ITEM = "li, tr, dd, article, [role=row], [role=listitem], [role=article]";
  // Past these an ancestor's text is about more than this control.
  const STOP = "body, main, nav, aside, header, footer, form, dialog, fieldset, section, ul, ol, table, " +
    ["main", "navigation", "complementary", "banner", "contentinfo", "form", "dialog", "region", "list",
     "table", "grid", "tree", "menu", "tablist"].map((r) => `[role=${r}]`).join(",");
  // Matches in one big container share its ancestors: read each one's text once.
  const texts = new Map();
  const textOf = (a) => {
    if (!texts.has(a)) texts.set(a, norm(a.innerText));
    return texts.get(a);
  };
  const rest = (a, el) => {
    let t = textOf(a);
    const labels = [...(el.labels || [])].map((l) => l.innerText);
    const own = [el.innerText, el.getAttribute("aria-label"), el.value, ...labels];
    for (const o of own.map(norm).filter(Boolean)) t = t.replace(o, " ");
    return norm(t);
  };
  // A toolbar's text is only its buttons' names: "in Delete" would say nothing about where Edit is.
  const CONTROL = "a[href], button, input, select, textarea, summary, [onclick], [contenteditable=''], " +
    "[contenteditable=true], " + ["button", "link", "checkbox", "radio", "switch", "tab", "menuitem", "option"]
      .map((r) => `[role=${r}]`).join(",");
  const ownText = (a) => {
    const w = document.createTreeWalker(a, NodeFilter.SHOW_TEXT);
    for (let n = w.nextNode(); n; n = w.nextNode()) {
      const p = n.parentElement;
      const c = p && n.data.trim() && p.closest(CONTROL);
      if (p && n.data.trim() && !(c && a.contains(c)) && p.checkVisibility()) return true;
    }
    return false;
  };
  const heads =[...document.querySelectorAll("h1,h2,h3,h4,h5,h6,[role=heading]")]
    .filter((h) => h.checkVisibility() && norm(h.innerText));
  const inDocument = (el) => {
    while (el.getRootNode() !== document && el.getRootNode().host) el = el.getRootNode().host;
    return el;
  };
  const heading = (el) => {
    const t = inDocument(el);
    let lo = 0, hi = heads.length;  // heads before lo come before t
    while (lo < hi) {
      const m = (lo + hi) >> 1;
      if (heads[m].compareDocumentPosition(t) & Node.DOCUMENT_POSITION_FOLLOWING) lo = m + 1;
      else hi = m;
    }
    for (let i = lo - 1; i >= 0; i--) if (!heads[i].contains(t)) return heads[i];
    return null;
  };
  const near = (el) => {
    let a = parentOf(el);
    for (let i = 0; a instanceof Element && i < 6 && !a.matches(STOP); i++, a = parentOf(a)) {
      const t = rest(a, el);
      if (t && (a.matches(ITEM) || (t.length <= 150 && ownText(a)))) return ["in", clip(t)];
      if (t.length > 150) break;
    }
    const h = heading(el);
    return h ? ["under", clip(norm(h.innerText))] : null;
  };
  return els.map((el) => (el instanceof Element ? near(el) : null));
}"""

# The option to pick in a <select>, an ARIA combobox's popup or a listbox: an exact match,
# else the only one starting with, else containing, the wanted text.
FIND_OPTION_JS = """(el, want) => {
  const norm = (s) => (s || "").replace(/\\s+/g, " ").trim();
  const label = (o) => norm(o.getAttribute("aria-label") || o.label || o.innerText || o.textContent);
  let opts;
  if (el.tagName === "SELECT") opts = [...el.options];
  else {
    const ids = [el, ...el.querySelectorAll("[role=combobox]")].flatMap((e) =>
      `${e.getAttribute("aria-controls") || ""} ${e.getAttribute("aria-owns") || ""}`.split(/\\s+/));
    const lists = [el, ...ids.filter(Boolean).map((id) => el.getRootNode().getElementById?.(id))].filter(Boolean);
    const shown = (o) => o.checkVisibility({ checkVisibilityCSS: true }) && o.getBoundingClientRect().height > 0;
    opts = lists.flatMap((l) => [...l.querySelectorAll("[role=option]")]).filter(shown);
    // A popup without aria-controls: the options on screen now are the open one's.
    if (!opts.length) opts = [...document.querySelectorAll("[role=option]")].filter(shown);
  }
  const w = norm(want).toLowerCase();
  const matches = [(l) => l === w, (l) => l.startsWith(w), (l) => l.includes(w)]
    .map((f) => opts.filter((o) => f(label(o).toLowerCase())))
    .find((m) => m.length);
  const names = (matches || opts).slice(0, 15).map(label);
  const status = !matches ? "none" : matches.length === 1 || label(matches[0]).toLowerCase() === w ? "ok" : "ambiguous";
  return [status, status === "ok" ? matches[0] : null, names, opts.length];
}"""

PICK_NATIVE_JS = """(el, opt) => {
  if (el.disabled) return false;
  el.focus();
  opt.selected = true;
  el.dispatchEvent(new Event("input", {bubbles: true}));
  el.dispatchEvent(new Event("change", {bubbles: true}));
  return true;
}"""

# What a combobox input shows beside it once chosen, while its own value is empty (react-select, as on
# Greenhouse): the text of the field around it, up to 3 levels and while it holds no other control,
# leaving out a placeholder. walker.js's beside() is the same.
BESIDE_JS = """(el) => {
  let field = null;
  for (let p = el.parentElement, i = 0; p && i < 3; p = p.parentElement, i++) {
    if (p.querySelectorAll("input:not([type=hidden]), select, textarea, button, [role=combobox]").length > 1) break;
    field = p;
  }
  const hint = el.getRootNode().getElementById?.(el.getAttribute("aria-describedby") || "");
  const parts = [], walker = field && document.createTreeWalker(field, NodeFilter.SHOW_TEXT);
  for (let t; walker && (t = walker.nextNode()); ) {
    const p = t.parentElement;
    if (!p.closest('[class*="placeholder" i]') && !hint?.contains(t) && p.checkVisibility()) parts.push(t.data);
  }
  const text = parts.join(" ").replace(/\\s+/g, " ").trim();
  return text.length <= 100 ? text : "";
}"""

# What a select, combobox or listbox shows as chosen, and whether its list is still open.
CHOSEN_JS = """(el) => {
  if (el.tagName === "SELECT") return [el.selectedOptions[0]?.text.trim() || "", false];
  const box = el.matches("input, textarea") ? el : el.querySelector("input, textarea");
  const shown = box?.value || (box?.getAttribute("role") === "combobox" ? (BESIDE)(box) : "");
  const chosen = box ? shown
    : el.getAttribute("role") === "listbox" ? el.querySelector("[aria-selected=true]")?.innerText : el.innerText;
  const open = [el, box].some((e) => e?.getAttribute("aria-expanded") === "true");
  return [(chosen || "").replace(/\\s+/g, " ").trim(), open];
}""".replace("BESIDE", BESIDE_JS)

# Whether a checkbox, radio or switch is checked, or null if it doesn't say. The ref may be
# the label or wrapper standing in for a hidden input.
CHECKED_JS = """(el) => {
  const box = el.matches("input") ? el : el.control || el.querySelector("input[type=checkbox], input[type=radio]");
  if (box) return box.checked;
  const aria = el.closest("[aria-checked]") || el.querySelector("[aria-checked]");
  return aria ? aria.getAttribute("aria-checked") === "true" : null;
}"""

# fill_form's fields by role: the rest (buttons, links, file inputs) aren't filled with a value.
TOGGLE_ROLES = {"checkbox", "radio", "switch", "menuitemcheckbox", "menuitemradio"}
CHOICE_ROLES = {"select", "listbox"}
TEXT_ROLES = {"textbox", "searchbox", "combobox", "spinbutton", "slider"}

# The file input a ref stands for: itself, one inside it, or its label's.
FILE_INPUT_JS = """(el) => {
  if (!el.isConnected) return ["stale"];
  const f = el.matches("input[type=file]") ? el
    : el.querySelector("input[type=file]") || el.control || el.closest("label")?.control;
  if (!f || f.type !== "file") return ["none"];
  return [f.disabled ? "disabled" : "ok", f, f.multiple];
}"""

FILE_NAMES_JS = "(f) => [...f.files].map((x) => x.name)"

RECT_JS = "(el) => JSON.stringify(el.getBoundingClientRect())"

TAB_STATE_JS = "() => [document.title, document.visibilityState, document.hasFocus()]"
# The text the user selected: in a text field (never a password), in a same-origin frame, or on the page.
SELECTION_JS = """() => {
  const pick = (win) => {
    const el = win.document.activeElement;
    if (el && (el.localName === "textarea" || (el.localName === "input" && el.type !== "password"))) {
      try { const s = el.value.slice(el.selectionStart, el.selectionEnd); if (s.trim()) return s; } catch {}
    }
    if (el && (el.localName === "iframe" || el.localName === "frame")) {
      try { const s = pick(el.contentWindow); if (s) return s; } catch {}
    }
    return String(win.getSelection() || "");
  };
  return [document.title, document.visibilityState, pick(window).trim()];
}"""
USED_TABS = 20  # used tabs remembered, to fall back on when the latest one closes

SCROLL_INFO_JS = """() => [innerWidth, innerHeight, scrollX, scrollY,
  document.documentElement.scrollWidth, document.documentElement.scrollHeight]"""

WHEEL_STEP = 200  # px per wheel tick, under the page Gecko clamps a tick to

# Scroll offsets of the window and el, or without el, everything under the viewport's center.
SCROLL_STATE_JS = """(el) => {
  const out = [scrollX, scrollY];
  if (el) return out.concat(el.scrollLeft, el.scrollTop).join(",");
  for (let e = document.elementFromPoint(innerWidth / 2, innerHeight / 2); e; e = e.parentElement)
    out.push(e.scrollLeft, e.scrollTop);
  return out.join(",");
}"""

# What has its own scrollbar for the element el in that direction: el or its nearest ancestor that
# does. Brought into view, and returned with the center of its visible part, where the wheel goes.
# null if only the page scrolls there.
SCROLLER_JS = """(el, dx, dy) => {
  const can = (e) => {
    const s = getComputedStyle(e);
    return (dy && /(auto|scroll)/.test(s.overflowY) && e.scrollHeight > e.clientHeight) ||
      (dx && /(auto|scroll)/.test(s.overflowX) && e.scrollWidth > e.clientWidth);
  };
  let s = el;
  while (s && s !== document.documentElement && s !== document.body && !can(s))
    s = s.parentElement || s.getRootNode().host;
  if (!s || s === document.documentElement || s === document.body) return null;
  s.scrollIntoView({block: "nearest", inline: "nearest", behavior: "instant"});
  const r = s.getBoundingClientRect();
  const x = (Math.max(r.left, 0) + Math.min(r.right, innerWidth)) / 2;
  const y = (Math.max(r.top, 0) + Math.min(r.bottom, innerHeight)) / 2;
  return [s, Math.floor(x), Math.floor(y)];
}"""

# Where an element with its own scrollbar is, like SCROLL_INFO_JS for the page.
SCROLLER_INFO_JS = "(e) => [e.clientWidth, e.clientHeight, e.scrollLeft, e.scrollTop, e.scrollWidth, e.scrollHeight]"

# Fallback for when wheel events don't scroll (Zen's window is hidden): scroll el, or the
# nearest scrollable ancestor of the viewport's center, like the wheel would.
SCROLL_JS_FALLBACK = """(dx, dy, el) => {
  if (el) return el.scrollBy({left: dx, top: dy, behavior: "instant"});
  let e = document.elementFromPoint(innerWidth / 2, innerHeight / 2);
  for (; e && e !== document.documentElement; e = e.parentElement) {
    const s = getComputedStyle(e);
    const canY = dy && /(auto|scroll)/.test(s.overflowY) && e.scrollHeight > e.clientHeight;
    const canX = dx && /(auto|scroll)/.test(s.overflowX) && e.scrollWidth > e.clientWidth;
    if (canY || canX) break;
  }
  const target = e && e !== document.documentElement ? e : document.scrollingElement;
  target.scrollBy({left: dx, top: dy, behavior: "instant"});
}"""

# Run in zenpilot's sandbox around a right click: keeps Zen's own context menu closed when the
# page shows none of its own, since a native menu would stay open over the user's window.
MENU_GUARD_JS = """() => {
  // A guard that a dialog kept MENU_RESULT_JS from removing would keep the user's own menus closed.
  if (globalThis.zenpilotMenu) removeEventListener("contextmenu", globalThis.zenpilotMenu.handler);
  const s = globalThis.zenpilotMenu = {own: null};
  s.handler = (e) => { s.own = e.defaultPrevented; if (!e.defaultPrevented) e.preventDefault(); };
  // Only for this click's menu, and gone soon even if a dialog keeps MENU_RESULT_JS from running:
  // page timers wait while a dialog is open, then run once it's answered.
  addEventListener("contextmenu", s.handler, {once: true});
  setTimeout(() => removeEventListener("contextmenu", s.handler), 2000);
}"""
MENU_RESULT_JS = """() => {
  const s = globalThis.zenpilotMenu;
  if (!s) return null;
  removeEventListener("contextmenu", s.handler);
  globalThis.zenpilotMenu = null;
  return s.own;
}"""

# Gets both ends of a drag on screen. Returns [status, how, source x, y, target x, y] with the
# centers: status "ok", "stale" or "apart" (they don't fit on screen together); how "html" for an
# element the page made draggable, whose HTML drag and drop Zen doesn't finish for a mouse drag.
DRAG_VIEW_JS = """(src, dst) => {
  if (!src.isConnected || !dst.isConnected) return ["stale"];
  const center = (el) => { const r = el.getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; };
  const shown = (el) => { const [x, y] = center(el); return x >= 0 && y >= 0 && x < innerWidth && y < innerHeight; };
  src.scrollIntoView({block: "center", inline: "center", behavior: "instant"});
  if (!shown(dst)) dst.scrollIntoView({block: "nearest", inline: "nearest", behavior: "instant"});
  if (!shown(src) || !shown(dst)) return ["apart"];
  let how = "mouse";
  for (let el = src; el; el = el.parentElement) if (el.getAttribute("draggable") === "true") how = "html";
  return ["ok", how, ...center(src), ...center(dst)];
}"""

# Counts the HTML drag events a mouse drag fires, in zenpilot's sandbox so the page can't see or fake it.
DRAG_PROBE_JS = """() => {
  const s = globalThis.zenpilotDrag = {dragstart: 0, drop: 0};
  s.count = (e) => { s[e.type]++; };
  addEventListener("dragstart", s.count, true);
  addEventListener("drop", s.count, true);
}"""
DRAG_PROBE_RESULT_JS = """() => {
  const s = globalThis.zenpilotDrag;
  if (!s) return [0, 0];
  removeEventListener("dragstart", s.count, true);
  removeEventListener("drop", s.count, true);
  globalThis.zenpilotDrag = null;
  return [s.dragstart, s.drop];
}"""

# HTML drag and drop as a browser does it, for when a mouse drag doesn't finish it. zenpilot's own
# fixed script, run in its sandbox so the page can't change it. Returns "dropped", "refused" (the
# target doesn't take drops), "canceled" (the page's dragstart said no) or "stale".
DRAG_EVENTS_JS = """(src, dst) => {
  if (!src.isConnected || !dst.isConnected) return "stale";
  const data = new DataTransfer();
  const at = (el) => {
    const r = el.getBoundingClientRect();
    return {clientX: r.left + r.width / 2, clientY: r.top + r.height / 2};
  };
  const fire = (el, type, pos) => el.dispatchEvent(
    new DragEvent(type, {bubbles: true, cancelable: true, composed: true, dataTransfer: data, ...pos}));
  const from = at(src), to = at(dst);
  if (!fire(src, "dragstart", from)) return "canceled";
  fire(src, "drag", from);
  fire(dst, "dragenter", to);
  const takes = !fire(dst, "dragover", to);  // a drop target cancels dragover
  fire(dst, takes ? "drop" : "dragleave", to);
  fire(src, "dragend", to);
  return takes ? "dropped" : "refused";
}"""


class BrowserError(Exception):
    """A failure with a message written for the model."""


class BrowserTimeout(BrowserError):
    pass


class StaleRef(BrowserError):
    """The ref's element is gone or hidden; it may be found again by role and name."""


class FilesRefused(BrowserError):
    """Zen can't create File objects for input.setFiles (zen.UPLOAD_PREF is off)."""


DIALOG_OPEN = "A dialog is open in this tab and blocks the page. Answer it with handle_dialog first."
# Firefox gives a dialog that quickly follows another a "Don't allow this site to prompt you again"
# checkbox. BiDi neither reports nor answers that kind, so the page waits for the user.
UNANSWERABLE = (
    "The page seems to have a dialog open that zenpilot can't answer (Firefox's kind with a \u201cDon't allow "
    "this site to prompt you again\u201d checkbox, shown when dialogs come quickly one after another). Ask the "
    "user to answer it in Zen, then retry."
)

NO_WINDOW = (
    "Zen is running but has no open window, so there's no tab to use or open. Ask the user to open "
    "a Zen window (click Zen in the Dock), then retry."
)


def _key_code(name: str) -> str:
    if name == "+":
        return "+"
    lower = name.lower()
    if lower in MODIFIERS:
        return MODIFIERS[lower]
    if lower in NAMED_KEYS:
        return NAMED_KEYS[lower]
    if len(name) == 1 and not "" <= name <= "":  # raw WebDriver codes would get past _is_paste
        return name
    # Never repeat the key: it may be typed text, and errors reach the audit log and session report.
    raise BrowserError(f"Unknown key ({len(name)} chars). Use names such as Enter, Tab, Escape, ArrowDown or ctrl+a.")


def _is_paste(parts: list[str]) -> bool:
    names = {p.lower() for p in parts}
    return bool("v" in names and names & PASTE_MODIFIERS) or {"shift", "insert"} <= names


def parse_keys(spec: str) -> list[str | tuple[str, ...]]:
    """Space-separated keys; "ctrl+a" is a chord, returned as a tuple of key codes."""
    keys: list[str | tuple[str, ...]] = []
    for token in spec.split():
        parts = ["+"] if token == "+" else token.split("+")
        if _is_paste(parts):
            raise BrowserError("Paste shortcuts aren't allowed: they'd put the user's clipboard into the page.")
        codes = tuple(_key_code(part) for part in parts)
        keys.append(codes[0] if len(codes) == 1 else codes)
    if not keys:
        raise BrowserError("No keys given. Use names such as Enter, Tab or ctrl+a.")
    return keys


def _arg(v) -> dict:
    if isinstance(v, dict):  # {"sharedId": ...}
        return v
    if v is None:
        return {"type": "null"}
    if isinstance(v, bool):
        return {"type": "boolean", "value": v}
    if isinstance(v, (int, float)):
        return {"type": "number", "value": v}
    if isinstance(v, list):
        return {"type": "array", "value": [_arg(x) for x in v]}
    return {"type": "string", "value": str(v)}


def _stale(key: str) -> BrowserError:
    return StaleRef(f"Ref {key} is stale: the page changed since read_page. Call read_page again for fresh refs.")


def _request_key(params: dict) -> str:
    """A request's id. Redirects reuse the BiDi id, so each later hop gets a suffix: 12-3.1."""
    hops = params.get("redirectCount", 0)
    return params["request"]["request"] + (f".{hops}" if hops else "")


def _headers(headers: list[dict] | None) -> list[tuple[str, str]]:
    """BiDi headers as (name, value), with cookies and credentials redacted."""
    out = []
    for h in headers or []:
        value = h.get("value") or {}
        if h["name"].lower() in SECRET_HEADERS:
            out.append((h["name"], "[redacted]"))
        else:
            out.append((h["name"], value.get("value", "") if value.get("type") == "string" else "[binary]"))
    return out


def _site(url: str) -> str:
    return urlsplit(url).hostname or ""


def _without_paths(nav: str) -> str:
    """A navigation note from _settle with each URL cut to its scheme and host.

    A GET form that submits on a change puts the values typed so far in the URL's query,
    and typed text stays out of errors.
    """
    notes = []
    for note in nav.split(". "):  # how _settle joins them; URLs have no spaces
        # A page that moves in place can put them in its URL too, with history.replaceState.
        prefix = next((p for p in ("Page navigated to ", "Page moved to ") if note.startswith(p)), "")
        if prefix:
            u = urlsplit(note.removeprefix(prefix))
            host = u.netloc.rpartition("@")[2]  # never a user:password@ part
            if host:
                note = prefix + f"{u.scheme}://{host}"
            elif u.scheme in ("about", "file"):
                note = prefix + u._replace(query="", fragment="").geturl()
            else:  # a data: URL holds the whole page
                note = prefix + f"a {u.scheme}: URL"
        notes.append(note)
    return ". ".join(notes)


def _contexts(items: list[Item]) -> dict[int, str]:
    """For each item (by index) inside a dialog or a named form, a prefix like 'in dialog "Confirm": '.

    A flat list of changes loses the outline's nesting, and an OK button means little without
    knowing it's a dialog's. The innermost dialog wins over a form; an unnamed one is named by
    its first heading. An unnamed form without a heading adds nothing worth the words.
    """
    out: dict[int, str] = {}
    stack: list[tuple[int, str, str]] = []  # (depth, kind, prefix) of the containers around the current item
    for i, it in enumerate(items):
        while stack and stack[-1][0] >= it.depth:
            stack.pop()
        dialogs = [p for _, kind, p in stack if kind != "form"]
        if inner := dialogs or [p for _, kind, p in stack if p]:
            out[i] = inner[-1]
        kind, _, name = it.line.partition(" ")
        if kind in ("dialog", "alertdialog", "form"):  # with a ref or not: read_page gives sections refs
            name = name or _heading(items, i)
            if len(name) > CONTEXT_CHARS + 2:
                name = name[: CONTEXT_CHARS + 1] + '\u2026"'
            prefix = f"in {kind} {name}".rstrip() + ": " if name or kind != "form" else ""
            stack.append((it.depth, kind, prefix))
    return out


def _heading(items: list[Item], i: int) -> str:
    """The text of the first heading inside the container at items[i], quoted, or ""."""
    for it in items[i + 1 :]:
        if it.depth <= items[i].depth:
            break
        if re.match(r'h[1-6] "', it.line):
            return it.line[3:]
    return ""


def _held_by(held: dict) -> str:
    return (
        f"{handover.name(held.get('kind'))} is using Zen. zenpilot hands Zen over once that task is done "
        f"(after {handover.RELEASE_IDLE_SECONDS} s without a call). Try again in a moment, or ask the user."
    )


def _taken_over(taker: dict) -> str:
    who = "in the zenpilot sidebar" if taker.get("kind") == "chat" else f"through {handover.name(taker.get('kind'))}"
    return f"The user is using zenpilot {who}, so Zen isn't free. Wait until they're done, or ask them."


def _download_name(name: str | None, url: str = "") -> str:
    """A download's file name, quoted and cut short: the site chooses it."""
    name = name or PurePosixPath(unquote(urlsplit(url).path)).name or "a file"
    name = " ".join(name.split())
    return "\u201c" + (name if len(name) <= DOWNLOAD_CHARS else name[: DOWNLOAD_CHARS - 1] + "\u2026") + "\u201d"


async def orphaned(port: int) -> bool:
    """Whether Zen holds a session that nobody is connected to, which only restarting Zen clears."""
    for _ in range(3):  # a session may be starting or ending right now
        if handover.holder(port) or await ready(port) or await asyncio.to_thread(in_use, port):
            return False
        await asyncio.sleep(0.2)
    return True


class Browser:
    def __init__(self):
        self._bidi: BiDi | None = None
        self._lock = asyncio.Lock()
        self._zen_pid: int | None = None  # on macOS, to tell whether Zen is in front
        self._next_tab = 1  # never reset (and shared through the state file), so old tab ids can't alias new tabs
        self._tab_ids: dict[str, str] = {}  # context -> "t1"
        self._contexts: dict[str, str] = {}  # "t1" -> context
        self._orphans: list[list[str]] = []  # [tab id, url] from the last session, matched on the next getTree
        self._state = ""  # state file with the tab ids, per port
        self._saved: dict = {}  # {"next": 5, "tabs": [[tab id, url], ...]} as last seen
        self._session = 0
        # Tabs zenpilot used, latest last. Calls without tab_id go to the latest one still open, not
        # to the tab the user is on: that can change mid-task, and finding it means probing every tab.
        self._used: list[str] = []
        self._busy = 0
        self._idle_timer: asyncio.TimerHandle | None = None
        self._waiting_timer: asyncio.TimerHandle | None = None
        self.refs = Refs()
        self._outlines: dict[str, list[str]] = {}  # context -> its lines at the latest read, to report changes
        self._badge_tab: str | None = None  # the tab context with the badge: the one Claude last worked in
        self._action = ""  # what the badge says Claude is doing
        self._steps: deque[str] = deque(maxlen=STEPS)  # recent actions, newest last
        self._new_step = False  # the next action words start a step, rather than finish the current one
        self._needs: str | None = None  # the badge asks the user to answer an OS popup
        self._waiting = False  # no tool call for WAITING_SECONDS
        self._marked_at = 0.0  # when the badge was last put on a tab, by a call that acts
        self._dismissed = False  # the user hid the Stopped badge
        self._settling = False  # the badge says Stopping or Pausing until the call ends
        self._holding = 0  # calls waiting for Resume, which aren't steps being done
        self._acted = 0.0  # when the last input action ended
        self._busy_input = False  # an input action is running
        self._cleared = False  # the badge was hidden for the last click, which it covered
        self._cleared_own = False  # the floating panel was hidden for the last click or hover, which it covered
        self._input: tuple[bool, list | None, bool] = (False, None, True)  # keys?, click point, in the top frame?
        self._tasks: set[asyncio.Task] = set()  # badge renders started by events
        # Show me mode: the step the page shows now ({id, fut, context, wrong}), and what the user did
        # in a step's page while no call was waiting for it (an MCP client's call ended first), by step id.
        self._guide: dict | None = None
        self.guide_shots = False  # the chat engine keeps a screenshot of each step, for a how-to
        self.guide_shot: bytes | None = None  # the latest step's, while guide_shots is on
        self._guided: dict[str, dict] = {}
        # The user pressed Stop or Pause, on any zenpilot's badge or in the sidebar: shared through
        # handover.control(), and read again at each call, every POLL_SECONDS while holding Zen and while paused.
        self._stopped = False
        self._paused = False
        # Who this process is, for the holder record and the messages of processes waiting for Zen.
        self.kind = handover.default_kind()
        self.profile: str | None = None  # set per call, for the holder record
        # The chat engine's say in when Zen is handed over: busy_hook() is True while it has a task (a turn,
        # a question or a pause), instead of the 30 s idle rule; held_hook() is True while an approval
        # holds a request, when Zen is never handed over, not even for a take-over.
        self.busy_hook: Callable[[], bool] | None = None
        self.held_hook: Callable[[], bool] | None = None
        # What the badge calls whoever drives zenpilot, and where the user talks to it.
        self.agent, self.app = "Claude", "the Claude app"
        self._port: int | None = None
        self._watcher: asyncio.Task | None = None  # _watch, while holding Zen
        self._idle_since = time.monotonic()  # when the last call ended
        self._no_reconnect_until = 0.0  # after handing Zen over, so the process waiting gets in first
        self.queue_wait: float | None = None  # how long connect waits in the queue; None: QUEUE_WAIT_SECONDS
        self._console: dict[str, deque] = {}  # context -> its latest console messages and errors
        self._dialogs: dict[str, dict] = {}  # context -> the dialog open in it (userPromptOpened's params)
        self._frame_tops: dict[str, str] = {}  # frame context -> its tab's, for the frames read_page read
        self._parents: dict[str, str] = {}  # frame context -> its parent's, for every frame: the gate's view
        self.allowed: Callable[[str], bool] = lambda url: False  # may a page's requests be recorded; set per call
        self._pages: dict[str, str] = {}  # tab context -> the URL of the page it shows
        self._network: dict[str, dict[str, dict]] = {}  # tab context -> its page's requests by id, oldest first
        self._collector: str | None = None  # Zen's store of response bodies for this session, if it has one
        self._move_events = False  # this Zen reports URL changes in place (MOVE_EVENTS)
        self.mocking = False  # allow_request_mocking; set per call
        self._routes: dict[str, tuple[str, str, dict]] = {}  # intercept id -> (tab context, BiDi reply, its params)
        # download id -> {"context", "name", "status": None/"complete"/"canceled", "told": what was reported}.
        # zenpilot only reports downloads; it never reads or moves the files.
        self._downloads: dict[str, dict] = {}
        # The navigation guard (_guarding), which exists only while an action runs.
        self._guarded: set[str] = set()  # the tab the action is in, and the tabs it opened
        self._guard_ids: set[str] = set()  # its intercept, while there is one
        self._guard_every_tab = False  # the intercept holds every tab: the action may open one
        self._stopped_navs: dict[str, str] = {}  # tab context -> the URL the guard last kept it from
        self._nav_stops: dict[str, list[asyncio.Future]] = {}  # tab context -> waiting for the guard to stop one
        # The effect gate (gate.py), on for the chat and when the config asks: an intercept on the agent's tabs
        # for the whole task, and a store of request bodies for its approval cards.
        self.gate: Gate | None = None
        self._gate_ids: set[str] = set()  # its intercept, while there is one
        self._gate_on: frozenset[str] = frozenset()  # the tab contexts it covers
        self._bodies: str | None = None  # the request body collector, once the gate asked for one

    # -- connection -------------------------------------------------------

    async def connect(self, port: int, wait: float | None = None) -> None:
        """Start a BiDi session, waiting in the queue up to wait seconds (queue_wait) while another holds Zen.

        Refused while another zenpilot has taken Zen over; a session this process holds is then let go,
        unless another of its calls is still running.
        """
        async with self._lock:
            taker = handover.taken_over(port)
            if self.connected and not (taker and self._busy <= 1):
                return
            if taker:
                if self.connected:
                    await self._let_go(taken=True)
                raise BrowserError(_taken_over(taker))
            if (left := self._no_reconnect_until - time.monotonic()) > 0:
                await asyncio.sleep(left)  # the process waiting for Zen goes first
            # Nothing is sent to a process that isn't the user's Zen.
            self._zen_pid = await asyncio.to_thread(check_listener, port)
            wait = wait if wait is not None else self.queue_wait or handover.QUEUE_WAIT_SECONDS
            bidi = await self._open(port, wait)
            with suppress(OSError):
                handover.claim(port, self.kind, self.profile)
            try:
                await bidi.send(
                    "session.subscribe",
                    {
                        "events": [
                            "browsingContext.navigationStarted",
                            "browsingContext.navigationCommitted",
                            "browsingContext.load",
                            "browsingContext.contextCreated",
                            "script.message",
                            "log.entryAdded",
                            "browsingContext.userPromptOpened",
                            "browsingContext.userPromptClosed",
                            "network.beforeRequestSent",
                            "network.responseCompleted",
                            "network.fetchError",
                        ]
                    },
                )
                try:
                    self._collector = (
                        await bidi.send(
                            "network.addDataCollector", {"dataTypes": ["response"], "maxEncodedDataSize": BODY_BYTES}
                        )
                    )["collector"]
                except BiDiError:  # an older Zen: requests are listed, without bodies
                    self._collector = None
                subscribed = 0
                for event in MOVE_EVENTS:
                    with suppress(BiDiError):  # an older Zen: _settle compares the URL before and after instead
                        await bidi.send("session.subscribe", {"events": [event]})
                        subscribed += 1
                self._move_events = subscribed == len(MOVE_EVENTS)
                for event in DOWNLOAD_EVENTS:
                    with suppress(BiDiError):  # an older Zen: downloads go unreported
                        await bidi.send("session.subscribe", {"events": [event]})
            except BaseException:
                await bidi.close()  # don't leave an orphaned session behind
                with suppress(OSError):
                    handover.unclaim(port)
                raise
            bidi.on("script.message", self._on_message)
            bidi.on("log.entryAdded", self._on_log)
            bidi.on("browsingContext.navigationCommitted", self._on_navigation)
            bidi.on("browsingContext.load", self._on_load)
            bidi.on("browsingContext.userPromptOpened", lambda p: self._dialogs.update({p["context"]: p}))
            bidi.on("browsingContext.userPromptClosed", lambda p: self._dialogs.pop(p.get("context"), None))
            bidi.on("browsingContext.contextCreated", self._on_created)
            bidi.on("network.beforeRequestSent", self._on_request)
            bidi.on("network.responseCompleted", self._on_response)
            bidi.on("network.fetchError", self._on_response)
            bidi.on("browsingContext.downloadWillBegin", self._on_download)
            bidi.on("browsingContext.downloadEnd", self._on_download)
            self._bidi, self._port = bidi, port
            self._idle_since = time.monotonic()
            self._watcher = asyncio.get_running_loop().create_task(self._watch(port))

    async def _open(self, port: int, wait: float) -> BiDi:
        """A new session. While another process holds Zen, wait in its queue; past wait, say who holds it."""
        deadline, joined = time.monotonic() + wait, False
        try:
            while True:
                if not joined or handover.my_turn(port):
                    self._new_session(port)
                    bidi = BiDi(f"ws://127.0.0.1:{port}/session")
                    try:
                        await bidi.connect(CAPABILITIES)
                        return bidi
                    except (OSError, websockets.InvalidHandshake) as e:
                        raise BrowserError(
                            f"Can't reach Zen's remote agent on 127.0.0.1:{port} ({e}). "
                            "Ask the user to run `zenpilot launch`, or `zenpilot doctor` to see what's wrong."
                        ) from None
                    except BiDiError as e:
                        if e.error != "session not created":
                            raise
                        if await orphaned(port):
                            raise BrowserError(ORPHANED) from None
                held = handover.holder(port)
                if (held and held["pid"] == os.getpid()) or time.monotonic() >= deadline:
                    raise BrowserError(_held_by(held) if held and held["pid"] != os.getpid() else OLD_PEER)
                if not joined:
                    handover.join(port, self.kind)
                    joined = True
                await asyncio.sleep(0.2)
        finally:
            if joined:
                handover.leave(port)

    async def _watch(self, port: int) -> None:
        """While this process holds Zen: take up Stop and Pause from the others, and let go when it should."""
        while self.connected:
            await asyncio.sleep(handover.POLL_SECONDS)
            try:
                self.sync_control()
                taken, idle = handover.taken_over(port), time.monotonic() - self._idle_since
                if self._busy or (self.held_hook and self.held_hook()):
                    continue
                free = not self.busy_hook() if self.busy_hook else idle >= handover.RELEASE_IDLE_SECONDS
                if taken or (free and (handover.others_waiting(port) or idle >= IDLE_RELEASE_SECONDS)):
                    async with self._lock:
                        await self._let_go(taken=bool(taken))
            except (OSError, BrowserError, BiDiError):  # STATE_DIR unreadable, or Zen went: try again next time
                continue

    async def take_over(self, port: int, wait: float = 60) -> None:
        """Take Zen from whoever holds it on port, until end_take_over(): it finishes its current call and lets go.

        Meanwhile the other processes' calls are refused, saying who took over.
        """
        handover.take_over(port, self.kind)
        try:
            await self.connect(port, wait)
        except BaseException:
            handover.end_take_over()
            raise

    def end_take_over(self) -> None:
        with suppress(OSError):
            handover.end_take_over()

    def _new_session(self, port: int) -> None:
        """Forget this session's context ids; tabs are matched to their ids on the next getTree."""
        # Another zenpilot may have used Zen since; its view of the tabs is the latest.
        self._state = f"tabs-{port}"
        self._saved = load_state(self._state) or self._saved
        self._orphans = list(self._saved.get("tabs", []))
        self._next_tab = max(self._next_tab, self._saved.get("next", 1))
        self._tab_ids.clear()
        self._contexts.clear()
        self._outlines.clear()
        self._badge_tab = None
        self._dialogs.clear()
        self._frame_tops.clear()
        self._parents.clear()
        self._routes.clear()  # Zen drops a session's intercepts when it ends
        self._guard_ids.clear()
        self._gate_ids.clear()
        self._gate_on, self._bodies = frozenset(), None
        self._gate_navs: dict[str, asyncio.Future] = {}  # tab context -> an action waiting for its page to load
        self._downloads.clear()
        self._session += 1

    @property
    def connected(self) -> bool:
        return bool(self._bidi and self._bidi.connected)

    @property
    def badge_tab(self) -> str | None:
        """The tab context showing the badge, if any."""
        return self._badge_tab

    async def close(self) -> None:
        if self._watcher and self._watcher is not asyncio.current_task():
            self._watcher.cancel()
        self._watcher = None
        if self._port is not None:
            with suppress(OSError):
                handover.unclaim(self._port)
        if self._bidi:
            try:
                if self._bidi.connected:
                    if self._badge_tab:
                        await self._badge(self._badge_tab, "off")
                    with suppress(BrowserError, BiDiError, ConnectionError, TimeoutError):
                        await self.tabs(probe=False)  # save the tabs' latest URLs, to match them by next time
            finally:
                await self._bidi.close()
        await settle()
        self._console.clear()  # the next session only sees messages logged from now on
        self._network.clear()
        self._pages.clear()

    @asynccontextmanager
    async def session(self, port: int):
        """Hold the BiDi session for one tool call; release it after a quiet period."""
        for timer in (self._idle_timer, self._waiting_timer):
            if timer:
                timer.cancel()
        self._busy += 1
        self._waiting, self._new_step = False, True
        try:
            self.sync_control()
            await self.connect(port)
            yield
        finally:
            self._busy -= 1
            self._idle_since = time.monotonic()
            if self._settling and self._busy <= self._holding:  # "Stopping after this step" becomes Stopped
                self._settling = False
                await self._show()
            loop = asyncio.get_running_loop()
            self._idle_timer = loop.call_later(IDLE_RELEASE_SECONDS, lambda: loop.create_task(self._release_if_idle()))
            self._waiting_timer = loop.call_later(WAITING_SECONDS, lambda: loop.create_task(self._show_waiting()))

    async def _show_waiting(self) -> None:
        """Between calls, Claude may be asking the user something in its own app; say so on the badge."""
        if self._busy == 0 and self.connected:
            self._waiting = True
            await self._show()

    async def hold_while_paused(self, seconds: float) -> bool:
        """Wait while the user has zenpilot paused. False if they didn't resume (or stop) in time."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + seconds
        self._holding += 1
        if self.paused and not self.stopped:  # the badge says Paused while this waits
            if self._busy <= self._holding:  # unless another call is still doing a step
                self._settling = False
            await self._show()
        try:
            while self.paused and not self.stopped:
                if loop.time() >= deadline:
                    return False
                await asyncio.sleep(WAIT_POLL_SECONDS)
                self.sync_control()  # Resume may be pressed in another process, or in the sidebar
            return True
        finally:
            self._holding -= 1

    async def _release_if_idle(self) -> None:
        async with self._lock:
            if not (self.busy_hook and self.busy_hook()):
                await self._let_go()

    async def _let_go(self, taken: bool = False) -> None:
        """End the session if no call runs and no approval holds a request; the badge says zenpilot let go.

        Called with self._lock held. After a hand-over (one waits, or took over), Zen isn't taken
        back for NO_RECONNECT_SECONDS, so the one waiting gets in first.
        """
        if self._busy > (1 if taken else 0) or (self.held_hook and self.held_hook()):
            return
        handing = taken or (self._port is not None and handover.others_waiting(self._port))
        if self._badge_tab and self.connected and self._look()[0] != "off":
            await self._badge(self._badge_tab, "released", self._released())
            self._badge_tab = None  # so close() leaves it to go by itself
        await self.close()
        if handing:
            self._no_reconnect_until = time.monotonic() + handover.NO_RECONNECT_SECONDS

    def _released(self) -> str:
        """The badge's last words before an idle release. Pause and Stop outlive it, as this object does."""
        if self.stopped:
            return self._say("zenpilot let go of Zen. It stays stopped when Claude comes back.")
        if self.paused:
            return self._say("zenpilot let go of Zen. It stays paused when Claude comes back.")
        return self._say("zenpilot let go of Zen. It comes back when Claude acts again.")

    def _say(self, text: str) -> str:
        """A text for the user, naming whoever drives zenpilot (Claude, by default) and where to talk to it."""
        return text.replace("the Claude app", self.app).replace("Claude", self.agent)

    # -- Stop and Pause, shared by every zenpilot ---------------------------

    @property
    def stopped(self) -> bool:
        return self._stopped

    @stopped.setter
    def stopped(self, value: bool) -> None:
        self._set_control(value, self._paused)

    @property
    def paused(self) -> bool:
        return self._paused

    @paused.setter
    def paused(self, value: bool) -> None:
        self._set_control(self._stopped, value)

    def _set_control(self, stopped: bool, paused: bool) -> None:
        changed = (stopped, paused) != (self._stopped, self._paused)
        self._stopped, self._paused = stopped, paused
        if changed:
            with suppress(OSError):  # this process still has it, as before Stop was shared
                handover.update_control(stopped=stopped, paused=paused)

    def sync_control(self) -> None:
        """Take up a Stop, Pause or Resume pressed in another zenpilot, or in the sidebar."""
        try:
            shared = handover.control()
        except OSError:
            return
        stopped, paused = shared["stopped"], shared["paused"]
        if (stopped, paused) == (self._stopped, self._paused):
            return
        running = self._busy > self._holding  # a step is being done: the badge says Stopping or Pausing
        if stopped and not self._stopped:
            self._dismissed, self._settling = False, running
        elif paused and not self._paused and not stopped:
            self._settling = running
        elif not (stopped or paused):
            self._settling = False
        self._stopped, self._paused = stopped, paused
        self._show_soon()

    def press_button(self, button: str) -> bool:
        """Stop, Pause, Resume or Dismiss, as if the user pressed it on the badge. False if it does nothing now.

        Stop, Pause and Resume reach every zenpilot. The sidebar's buttons come through here.
        """
        self.sync_control()
        stopped, paused = self._stopped, self._paused
        running = self._busy > self._holding  # a step is being done, not waiting for Resume
        if button == "stop":
            stopped, paused, self._dismissed, self._settling = True, False, False, running
        elif button == "pause" and not stopped:
            paused, self._settling = True, running
        elif button == "resume":
            paused, self._settling = False, False
        elif button == "dismiss" and stopped:
            self._dismissed = True
        else:
            return False
        self._set_control(stopped, paused)
        self._show_soon()
        return True

    async def call(self, method: str, params: dict | None = None, timeout: float = 30) -> dict:
        try:
            return await self._bidi.send(method, params, timeout)
        except ConnectionError:
            raise BrowserError(
                "Lost the connection to Zen. Retry; if it persists, check that Zen is running."
            ) from None
        except TimeoutError:
            raise BrowserTimeout(f"Zen did not answer {method} within {timeout:g}s.") from None

    async def run(self, context: str, fn: str, *args, timeout: float = 15, sandbox: str | None = None):
        """Call a JS function in a browsing context (or a sandbox in it) and return its unwrapped result."""
        r = await self.call(
            "script.callFunction",
            {
                "functionDeclaration": fn,
                "target": {"context": context} | ({"sandbox": sandbox} if sandbox else {}),
                "arguments": [_arg(a) for a in args],
                "awaitPromise": True,
                "resultOwnership": "none",
                "serializationOptions": {"maxDomDepth": 0},
            },
            timeout,
        )
        if r["type"] == "exception":
            raise BrowserError(f"Script error in page: {r['exceptionDetails'].get('text', '')}")
        return unwrap(r["result"])

    # -- badge --------------------------------------------------------------

    async def _badge(self, context: str, state: str, action: str | None = None) -> None:
        """Show, change or remove the badge. It's only a sign for the user, so failures are ignored."""
        try:
            await self.call(
                "script.callFunction",
                {
                    "functionDeclaration": BADGE_JS,
                    "target": {"context": context, "sandbox": "zenpilot"},
                    "arguments": [
                        _arg(state),
                        {"type": "channel", "value": {"channel": "zenpilot"}},
                        _arg(action),
                        _arg(list(self._steps)),
                        _arg(RELEASED_SECONDS * 1000),
                    ],
                    "awaitPromise": False,
                    "resultOwnership": "none",
                },
                timeout=3,
            )
        except (BrowserError, BiDiError):
            pass

    def _look(self) -> tuple[str, str]:
        """The badge's state and second line, from what the user pressed and what Claude is doing."""
        if self._needs is not None:
            return "needs", self._needs
        if self.stopped:
            if self._settling:
                return "stopping", "Stopping after this step\u2026"
            told = self._say("Tell Claude what to do next in the Claude app.")
            return ("off" if self._dismissed else "stopped"), told
        if self.paused:
            if self._settling:
                return "pausing", "Pausing after this step\u2026"
            return "paused", self._say("Claude waits until you resume.")
        if self._waiting:
            return "waiting", self._say("If Claude asked you something, answer in the Claude app.")
        return "on", self._action or "Using this tab"

    async def _show(self) -> None:
        """Bring the badge up to date in the tab that has it."""
        if self._badge_tab and self.connected:
            await self._badge(self._badge_tab, *self._look())

    def _show_soon(self) -> None:
        task = asyncio.get_running_loop().create_task(self._show())
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    # -- Show me mode -----------------------------------------------------

    def _on_guide(self, data) -> None:
        """What the user did with the step guide.js shows: ["guide", {id, event, ...}]."""
        if not (isinstance(data, list) and len(data) == 2 and data[0] == "guide" and isinstance(data[1], dict)):
            return
        event, g = data[1], self._guide
        if not g or event.get("id") != g["id"]:
            return
        if event.get("event") == "wrong":
            if len(g["wrong"]) < GUIDE_WRONG:
                g["wrong"].append(event)
        elif event.get("event") in GUIDE_ENDS and not g["fut"].done():
            g["fut"].set_result(event)

    async def guide(self, key: str | None, tab: dict, step: dict, wait: float) -> tuple[dict | None, Ref, list]:
        """Show a step on the page and wait up to wait seconds for the user to do it.

        Returns (what they did, or None if they didn't in time; the ref, or the tab's for a step with no
        control; the other places they clicked first). A step still waiting stays on the page, and the
        same step shown again picks up what the user did meanwhile.
        """
        if key:
            ref, _, _ = await self._target(key, self._prepare)  # scrolls it into view
            el = {"sharedId": ref.shared_id}
        else:
            ref, el = Ref(tab["id"], tab["context"], ""), None
        top = self.top_context(ref)
        loop = asyncio.get_running_loop()
        old = self._guide
        if old and old["id"] == step["id"] and old["context"] == ref.context and not old.get("told"):
            g = old  # the same step again: the user may have done it meanwhile
        else:
            if old and old["context"] != ref.context:
                await self.guide_off(old["context"])
            g = self._guide = {"id": step["id"], "fut": loop.create_future(), "context": ref.context, "wrong": []}
            g |= {"ref": ref, "step": step}  # for a harness playing the user
        started = self._bidi.expect("browsingContext.navigationStarted", lambda p: p["context"] == top)
        loaded = self._bidi.expect("browsingContext.load", lambda p: p["context"] == top)
        channel = {"type": "channel", "value": {"channel": GUIDE_CHANNEL}}
        hidden = False
        try:
            if not g["fut"].done():
                shown = await self.run(ref.context, _guide_js(), "show", channel, el, _obj(step), sandbox="zenpilot")
                if shown == "gone":
                    raise _stale(key or "")
                self.guide_shot = None
                if self.guide_shots:
                    self._tasks.add(task := loop.create_task(self._guide_snap(top)))
                    task.add_done_callback(self._tasks.discard)
            deadline = loop.time() + wait
            while not g["fut"].done() and (left := deadline - loop.time()) > 0:
                await asyncio.wait({g["fut"], started}, timeout=min(0.5, left))
                if started.done() and not g["fut"].done():  # a link they clicked, or Back: the page is going
                    g["fut"].set_result({"id": step["id"], "event": "done", "how": "navigated"})
                self.sync_control()
                if self.stopped and not g["fut"].done():
                    g["fut"].set_result({"id": step["id"], "event": "stop", "how": "stop"})
                    await self.guide_off(ref.context)  # Stop in the sidebar: the step goes at once
                elif self.paused != hidden:  # Pause hides the step until Resume
                    hidden = self.paused
                    with suppress(BrowserError, BiDiError):
                        cmd = "hide" if hidden else "show"
                        await self.run(ref.context, _guide_js(), cmd, channel, el, _obj(step), sandbox="zenpilot")
            if not g["fut"].done():
                return None, ref, g["wrong"]
            g["told"] = True
            event = g["fut"].result()
            if started.done() or event.get("how") == "navigated":
                with suppress(TimeoutError):
                    await asyncio.wait_for(asyncio.shield(loaded), 15)
                if loaded.done():
                    landed.set({"id": ref.tab, "context": top})
            elif event.get("event") in ("done", "skip"):
                await asyncio.sleep(GUIDE_SETTLE)
            return event, ref, g["wrong"]
        finally:
            started.cancel()
            loaded.cancel()

    async def _guide_snap(self, top: str) -> None:
        """A screenshot of the step once the cursor got there, for the how-to the lesson can be saved as."""
        await asyncio.sleep(1.2)
        with suppress(BrowserError, BiDiError, KeyError, ValueError):
            shot = await self.call("browsingContext.captureScreenshot", {"context": top}, timeout=5)
            self.guide_shot = base64.b64decode(shot["data"])

    async def guide_off(self, context: str | None = None) -> None:
        """Take the guide off the page: the given frame's, or the one showing a step."""
        context = context or (self._guide or {}).get("context")
        if context is None:
            return
        if self._guide and self._guide["context"] == context:
            self._guide = None
        with suppress(BrowserError, BiDiError):
            await self._sandboxed(context, _guide_js(), "off", None, None, None)

    # -- navigation guard -------------------------------------------------

    @asynccontextmanager
    async def _guarding(self, context: str, every_tab: bool = False):
        """Hold the tab's top-level navigations until the allowlist is checked, while zenpilot acts in it.

        The intercept exists only for the length of the action, never between calls or while the user
        has paused zenpilot, so the user's own browsing is never held. every_tab holds every tab's
        requests for the action, so a tab it opens is caught from its first request.
        Raises BrowserError if Zen can't hold them, rather than let the action run unguarded.
        """
        if self.paused:  # the user has the tab
            yield
            return
        self._guarded = {context}
        self._guard_every_tab = every_tab
        params: dict = {"phases": ["beforeRequestSent"]}
        if not every_tab:
            params["contexts"] = [context]
        try:
            self._guard_ids.add((await self.call("network.addIntercept", params))["intercept"])
        except BiDiError as e:
            self._guarded, self._guard_every_tab = set(), False
            raise BrowserError(
                f"Zen couldn't hold this tab's navigations for zenpilot to check their sites ({e}), so zenpilot "
                "won't act in it. Update Zen and retry."
            ) from None
        try:
            yield
        finally:
            # Tabs stay guarded until the intercept is gone, so a request it still holds is checked.
            for intercept in list(self._guard_ids):
                with suppress(BrowserError, BiDiError):  # the session is gone, which drops it too
                    await self.call("network.removeIntercept", {"intercept": intercept})
                self._guard_ids.discard(intercept)
            self._guarded, self._guard_every_tab = set(), False

    def _guard_stops(self, params: dict) -> bool:
        """Whether a request the guard holds is a guarded tab's navigation to a site that isn't allowed.

        Each redirect is a request of its own, so every site a navigation passes through is checked.
        Frames are left alone: zenpilot only reads the ones on allowed sites.
        """
        held = any(i in self._guard_ids for i in params.get("intercepts") or [])
        url = params["request"]["url"]
        return (
            held
            and bool(params.get("navigation"))
            and params.get("context") in self._guarded
            and urlsplit(url).scheme in ("http", "https")  # data: and blob: (a download, say) reach no site
            and not self.allowed(url)
        )

    def _stop_navigation(self, context: str, url: str) -> None:
        self._stopped_navs[context] = url
        for fut in self._nav_stops.pop(context, []):
            if not fut.done():
                fut.set_result(url)

    def _expect_stop(self, context: str) -> asyncio.Future:
        """Future resolving with the URL of the next navigation the guard stops in the tab."""
        fut = asyncio.get_running_loop().create_future()
        waiting = [f for f in self._nav_stops.get(context, []) if not f.done()]  # earlier calls cancel theirs
        self._nav_stops[context] = [*waiting, fut]
        return fut

    def _stopped_note(self, url: str) -> str:
        site = domain_of(url) or "a site"
        shown = url if len(url) <= STOPPED_URL_CHARS else url[: STOPPED_URL_CHARS - 1] + "…"
        return (
            f"zenpilot stopped the tab from going to {site}, which isn't on the allowlist, so no request was "
            f"sent to it. If the user wants you there, navigate to it, which asks them; or ask them to "
            f"{allow_hint(site)}. Where the page tried to go:\n" + untrusted(shown, shown)
        )

    async def mark(self, context: str, action: str | None = None) -> None:
        """Show the badge on the tab zenpilot uses, saying what it's doing (None keeps the last words).

        Only that tab has the badge, so tabs Claude left show no stale words.
        """
        if action is not None:
            self._action = action
        if action:
            if self._new_step or not self._steps:
                self._steps.append(action)
            else:  # the same call: "Clicking" becomes "Clicked"
                self._steps[-1] = action
            self._new_step = False
        if self._badge_tab not in (None, context):
            await self._badge(self._badge_tab, "off")
        self._badge_tab, self._marked_at = context, time.monotonic()
        await self._badge(context, *self._look())

    async def unmark(self, done: bool = False) -> None:
        """Take the badge off when Claude only reads, or is done: it stands for acting in the tab.

        Reads between two actions leave it, or it would blink. So does anything it has to tell the user.
        """
        if not (self._badge_tab and self.connected) or self._look()[0] not in ("on", "waiting"):
            return
        if not done and (self._busy > 1 or time.monotonic() - self._marked_at < WAITING_SECONDS):
            return
        context, self._badge_tab = self._badge_tab, None
        await self._badge(context, "off")

    async def show_needs(self, text: str | None) -> None:
        """Ask the user, on the badge, to answer an OS popup; None goes back to the state before."""
        self._needs = text
        await self._show()

    def _own(self, button: object, at: list | None) -> bool:
        """Whether a badge click came from zenpilot's own input action landing on it, not the user."""
        if not (self._busy_input or time.monotonic() - self._acted < 1):
            return False
        keys, point, top = self._input
        if at is None:  # Enter or Space on a focused button: zenpilot's if it was pressing keys
            # Whose Enter it was can't be told, so Stop and Pause count anyway: a wrong Stop only
            # makes Claude ask the user, while a dropped one ignores them. Claude can't Resume itself.
            return keys and button not in ("stop", "pause")
        if not (point and isinstance(at, list) and len(at) == 4):
            return False
        # The badge is in the top frame: compare viewport points there, screen points from a frame.
        pairs = zip(at[:2], point[:2], strict=True) if top else zip(at[2:], point[2:], strict=True)
        return all(isinstance(a, int | float) and p is not None and abs(a - p) <= 2 for a, p in pairs)

    def _on_message(self, params: dict) -> None:
        if params.get("channel") == GUIDE_CHANNEL:
            self._on_guide(unwrap(params["data"]))
            return
        if params.get("channel") != "zenpilot":
            return
        data = unwrap(params["data"])
        if not (isinstance(data, list) and len(data) == 2) or self._own(*data):
            return
        self.press_button(data[0])

    def _on_load(self, params: dict) -> None:
        """A page that loads in Claude's tab, say after the user clicked a link, gets the badge back."""
        if params.get("context") == self._badge_tab:
            self._show_soon()

    def _on_log(self, params: dict) -> None:
        context = (params.get("source") or {}).get("context")
        if not context:
            return
        frames = (params.get("stackTrace") or {}).get("callFrames") or [{}]
        entry = {
            "level": params.get("level", ""),
            "type": params.get("type", ""),
            "text": str(params.get("text") or "")[:CONSOLE_CHARS],
            "url": (frames[0].get("url") or "")[:CONSOLE_CHARS],
            "line": frames[0].get("lineNumber"),
            "time": params.get("timestamp"),
        }
        self._console.setdefault(context, deque(maxlen=CONSOLE_LIMIT)).append(entry)

    def _on_navigation(self, params: dict) -> None:
        """Each page starts with empty lists, so one site's logs never show up under the next site's name."""
        context = params.get("context")
        self._console.pop(context, None)
        # A frame's dialogs count for its tab again only once read_page has checked its new site.
        self._frame_tops.pop(context, None)
        if context in self._pages:
            self._pages[context] = url = params.get("url") or ""
            # Of the old requests, only the one that loaded the new page belongs to it.
            old = self._network.pop(context, {})
            if self.allowed(url):
                nav = params.get("navigation")
                self._network[context] = {k: e for k, e in old.items() if nav and e["navigation"] == nav}

    def console(self, tab: dict, level: str | None = None, limit: int = 50, clear: bool = False) -> list[dict]:
        """The tab's latest entries, oldest first, optionally one level only. clear empties its buffer."""
        entries = self._console.get(tab["context"], deque())
        picked = [e for e in entries if level is None or e["level"] == level][-limit:]
        if clear:
            self._console.pop(tab["context"], None)
        return picked

    def _on_created(self, params: dict) -> None:
        if params.get("parent") is not None:
            self._parents[params["context"]] = params["parent"]
        else:
            self._pages[params["context"]] = params.get("url") or ""
            # A tab an action's tab opens is guarded from its first request: this handler runs before that
            # request's event, and during an input action the guard holds every tab. Without originalOpener
            # (an older Zen), any tab opened during the action counts as opened by it.
            opener = params.get("originalOpener", _NO_OPENER_INFO)
            if self._guard_every_tab and (opener in self._guarded or opener is _NO_OPENER_INFO):
                self._guarded.add(params["context"])
            if self.gate and (opener in self.gate.tabs or params["context"] in self._guarded):
                self.gate.tabs.add(params["context"])

    def _on_request(self, params: dict) -> None:
        """Record a tab's request if its page is allowlisted. A page load counts for the page it loads."""
        context, req = params.get("context"), params["request"]
        if params.get("isBlocked"):  # by a route; Zen holds it until it's answered
            # Decided now, while the guard that held it is still up, not when the task runs.
            asyncio.get_running_loop().create_task(self._answer(params, self._guard_stops(params)))
        if context not in self._pages:  # a frame's, or a tab not seen yet
            return
        page = req["url"] if params.get("navigation") else self._pages[context]
        if not self.allowed(page):
            return
        entries = self._network.setdefault(context, {})
        key = _request_key(params)
        entries[key] = {
            "id": key,
            "request": req["request"],
            "navigation": params.get("navigation"),
            "page": page,
            "method": req.get("method", ""),
            "url": req["url"],
            "type": req.get("destination") or req.get("initiatorType") or "other",
            "time": params.get("timestamp", 0),
            "headers": _headers(req.get("headers")),
            "status": None,
            "status_text": "",
            "protocol": "",
            "mime": "",
            "response_headers": [],
            "size": None,
            "ms": None,
            "error": None,
        }
        if len(entries) > NETWORK_LIMIT:
            del entries[next(iter(entries))]

    def _on_response(self, params: dict) -> None:
        """A recorded request finished: responseCompleted, or fetchError."""
        entry = self._network.get(params.get("context"), {}).get(_request_key(params))
        if entry is None:
            return
        entry["ms"] = max(0, params.get("timestamp", entry["time"]) - entry["time"])
        if res := params.get("response"):
            entry.update(
                status=res.get("status"),
                status_text=res.get("statusText", ""),
                protocol=res.get("protocol", ""),
                mime=res.get("mimeType", ""),
                response_headers=_headers(res.get("headers")),
                size=res.get("bodySize"),
            )
        else:
            entry["error"] = params.get("errorText") or "failed"

    def _on_download(self, params: dict) -> None:
        """downloadWillBegin or downloadEnd. Older Zens send no download id, so the navigation or URL stands in."""
        context, url = params.get("context"), params.get("url") or ""
        key = params.get("download") or f"{context} {params.get('navigation') or url}"
        if "status" in params:  # downloadEnd: only for a download that was recorded when it began
            if (entry := self._downloads.get(key)) is None:
                return
        else:
            # Decided now, while the tab is still on the site that started it: a download from a
            # site that isn't allowed is never reported, even once the tab is back on an allowed one.
            # A frame counts only if read_page checked its site and it hasn't navigated since.
            top = context if context in self._pages else self._frame_tops.get(context)
            if not top or not self.allowed(self._pages.get(top, "")):
                return
            # A new start, also for the same URL again on Zens without download ids; newest last,
            # so the limit drops the oldest.
            self._downloads.pop(key, None)
            entry = self._downloads[key] = {"context": context, "status": None, "told": None}
        # A link on an allowed page can fetch a file straight from a site that isn't allowed, and the
        # tab stays on the page. Still say a download started, so Claude doesn't click again, but
        # nothing that site chose: not the name it suggests, nor the name the file was saved under.
        if urlsplit(url).scheme in ("http", "https") and not self.allowed(url):
            entry["name"] = BLOCKED_DOWNLOAD
        if entry.get("name") != BLOCKED_DOWNLOAD:
            if "suggestedFilename" in params or "name" not in entry:
                entry["name"] = _download_name(params.get("suggestedFilename"), url)
            if path := params.get("filepath"):  # the name it was saved under, e.g. "report(1).csv"; never the folder
                entry["name"] = _download_name(path.replace("\\", "/").rsplit("/", 1)[-1])
        if status := params.get("status"):
            entry["status"] = status
        if len(self._downloads) > DOWNLOAD_LIMIT:
            del self._downloads[next(iter(self._downloads))]

    def _in_tab(self, context: str | None, top: str) -> bool:
        """The context is the tab, or a frame of it whose site read_page checked."""
        return context == top or self._frame_tops.get(context) == top

    def _download_note(self, top: str) -> str:
        """What happened to the tab's downloads since the last report, or ""."""
        if not self.allowed(self._pages.get(top, "")):  # the tab moved on to a site that isn't allowed
            return ""
        notes = []
        for d in self._downloads.values():
            if not self._in_tab(d["context"], top) or d["told"] == (d["status"] or "started"):
                continue
            if d["status"] == "complete":
                notes.append(f"Download finished: {d['name']} (in your Downloads folder)")
            elif d["status"] == "canceled":
                notes.append(f"Download canceled: {d['name']}")
            else:
                notes.append(f"Download started: {d['name']} (still downloading)")
            d["told"] = d["status"] or "started"
        if not notes:
            return ""
        # The site chooses the names. Callers end the sentence with a period, so drop the fence's own.
        return "Downloads:\n" + untrusted("\n".join(notes), self._pages.get(top, "")).removesuffix(".")

    def requests(self, tab: dict, url_pattern: str | None = None, limit: int = 50, clear: bool = False) -> list[dict]:
        """The tab's latest requests, oldest first, optionally only those whose URL contains url_pattern."""
        entries = self._network.get(tab["context"], {}).values()
        picked = [e for e in entries if url_pattern is None or url_pattern in e["url"]][-limit:]
        if clear:
            self._network.pop(tab["context"], None)
        return picked

    def network_quiet_ms(self, tab: dict) -> float:
        """How long since the tab's last recorded request ended, in ms: 0 while one is in flight.

        Only recorded requests count: one cleared by read_network_requests or dropped past NETWORK_LIMIT
        while still in flight is forgotten, and an empty record reads as quiet since forever.
        """
        latest: dict[str, dict] = {}  # request id -> its last redirect hop; earlier hops may never finish
        for e in self._network.get(tab["context"], {}).values():
            latest[e["request"]] = e
        if any(e["status"] is None and e["error"] is None for e in latest.values()):
            return 0
        # BiDi timestamps are milliseconds since the epoch, on this computer's clock.
        ended = max((e["time"] + (e["ms"] or 0) for e in latest.values()), default=0)
        return max(0, time.time() * 1000 - ended)

    def request(self, tab: dict, request_id: str) -> dict | None:
        return self._network.get(tab["context"], {}).get(request_id.strip())

    async def response_body(self, entry: dict) -> tuple[bytes | None, str]:
        """The request's response body, kept by Zen, or None and why not."""
        if self._collector is None:
            return None, "this Zen can't keep response bodies (it lacks network.addDataCollector)"
        params = {"dataType": "response", "collector": self._collector, "request": entry["request"]}
        try:
            data = (await self.call("network.getData", params))["bytes"]
        except BiDiError as e:
            return None, f"Zen didn't keep it ({e}); it keeps bodies up to {BODY_BYTES} bytes"
        if data.get("type") == "base64":
            return base64.b64decode(data["value"]), ""
        return data.get("value", "").encode(), ""

    async def route(self, tab: dict, url: str, action: str, status: int, body: str, content_type: str) -> str:
        """Make the tab's requests to url fail or get a stub response until unroute. Returns the route id."""
        reply = ("network.failRequest", {})
        if action == "respond":
            reply = (
                "network.provideResponse",
                {
                    "statusCode": status,
                    "reasonPhrase": responses.get(status, ""),
                    "headers": [{"name": "Content-Type", "value": {"type": "string", "value": content_type}}],
                    "body": {"type": "string", "value": body},
                },
            )
        intercept = {
            "phases": ["beforeRequestSent"],
            "urlPatterns": [{"type": "string", "pattern": url}],
            "contexts": [tab["context"]],
        }
        route_id = (await self.call("network.addIntercept", intercept))["intercept"]
        self._routes[route_id] = (tab["context"], *reply)
        return route_id

    async def unroute(self, route_id: str) -> bool:
        if self._routes.pop(route_id.strip(), None) is None:
            return False
        await self.call("network.removeIntercept", {"intercept": route_id.strip()})
        return True

    async def _answer(self, params: dict, stop: bool | None = None) -> None:
        """Answer a request an intercept holds.

        The guard fails a guarded tab's navigation to a site that isn't allowed. A route fails or stubs
        its requests, and lets them through if its tab's page isn't allowlisted. Any other goes on.
        """
        req = params["request"]
        stopping = self._guard_stops(params) if stop is None else stop
        if stopping:
            self._stop_navigation(params["context"], req["url"])
        elif held := await self._gate_holds(params):
            self.gate.stop(card("send", req.get("method", ""), req["url"], *held))
            if params.get("navigation") and (fut := self._gate_navs.get(params["context"])) and not fut.done():
                fut.set_result(None)  # that page won't load: the action needn't wait for it
            stopping = True
        if stopping:
            try:
                await self.call("network.failRequest", {"request": req["request"]})
            except (BrowserError, BiDiError):
                pass  # the session is gone, which drops the request's tab from zenpilot's hands too
            return
        route = next((self._routes[i] for i in params.get("intercepts") or [] if i in self._routes), None)
        method, reply = "network.continueRequest", {}
        page = req["url"] if params.get("navigation") else self._pages.get(route and route[0], "")
        if route and self.mocking and self.allowed(page):
            _, method, reply = route
        try:
            await self.call(method, {"request": req["request"]} | reply)
        except (BrowserError, BiDiError):
            with suppress(BrowserError, BiDiError):  # if this fails too, the session is gone, which releases it
                await self.call("network.continueRequest", {"request": req["request"]})

    async def _gate_holds(self, params: dict) -> tuple[str, str | None] | None:
        """Why the effect gate stops a request of the agent's tabs, with its body; None lets it go.

        Never while the user has zenpilot paused: then the tab is theirs.
        """
        gate = self.gate
        if not gate or self.paused or not gate.in_window():
            return None
        top, req = await self._top_of(params.get("context")), params["request"]
        method, body = req.get("method", "GET"), None
        # A frame Zen can't place may be in the agent's tab: what it sends is held.
        unplaced = top is None and bool(gate.tabs) and method.upper() not in ("GET", "HEAD", "OPTIONS")
        if not (unplaced or top in gate.tabs or top in self._guarded):
            return None
        if method.upper() not in ("GET", "HEAD") and self._bodies:
            with suppress(BrowserError, BiDiError, KeyError):
                data = (
                    await self.call(
                        "network.getData",
                        {"dataType": "request", "collector": self._bodies, "request": req["request"]},
                        timeout=5,
                    )
                )["bytes"]
                raw = base64.b64decode(data["value"]) if data.get("type") == "base64" else data["value"].encode()
                body = raw.decode("utf-8", "replace")
        if unplaced:
            return "it comes from a frame zenpilot couldn't place in a tab", body
        initiator = req.get("initiatorType") or req.get("destination") or ""
        page = self._pages.get(top, "")
        reason = gate.reason(method, req["url"], page, bool(params.get("navigation")), body, initiator)
        return (reason, body) if reason else None

    async def _top_of(self, context: str | None) -> str | None:
        """The tab a context is in: itself, or the tab of a frame at any depth. None if Zen can't say."""
        for _ in range(FRAME_DEPTH):
            if context in self._pages:
                return context
            if (parent := self._parents.get(context)) is None:  # a frame from before this session
                try:
                    reply = await self.call("browsingContext.getTree", {"root": context, "maxDepth": 0}, timeout=5)
                    parent = reply["contexts"][0].get("parent")
                except (BrowserError, BiDiError, KeyError, IndexError, TypeError):
                    return None
                if parent is None:  # a tab no event named yet
                    return context
                self._parents[context] = parent
            context = parent
        return None

    async def gate_tabs(self) -> None:
        """Hold the requests of the tabs the effect gate covers, and only theirs, until it's off.

        Called at each call, as the agent's tabs change. Never raises: without its intercept the gate still
        sees requests while an action's navigation guard holds them.
        """
        want = frozenset(c for c in (self.gate.tabs if self.gate else ()) if c in self._tab_ids)
        if not self.connected or want == self._gate_on:
            return
        old, self._gate_on = set(self._gate_ids), want
        try:
            if want:
                if self._bodies is None:
                    with suppress(BiDiError):  # an older Zen: cards show what zenpilot typed instead of the body
                        reply = await self.call(
                            "network.addDataCollector", {"dataTypes": ["request"], "maxEncodedDataSize": 100_000}
                        )
                        self._bodies = reply["collector"]
                params = {"phases": ["beforeRequestSent"], "contexts": sorted(want)}
                self._gate_ids.add((await self.call("network.addIntercept", params))["intercept"])
        except (BrowserError, BiDiError):
            self._gate_on = frozenset()
        for intercept in old:
            with suppress(BrowserError, BiDiError):
                await self.call("network.removeIntercept", {"intercept": intercept})
            self._gate_ids.discard(intercept)

    def _tab_dialogs(self, top: str) -> list[str]:
        """Contexts with a dialog open in the tab: itself, or a frame read_page read (Zen names the frame)."""
        return [c for c in self._dialogs if top in (c, self._frame_tops.get(c))]

    def _forget_dialogs(self, top: str) -> None:
        for c in self._tab_dialogs(top):
            del self._dialogs[c]

    async def dialog_note(self, context: str) -> str:
        """What to tell Claude about a dialog open in the tab, or ""."""
        if not (open_ := self._tab_dialogs(context)):
            return ""
        d = self._dialogs[open_[0]]
        kind = d.get("type", "")
        how = "accept with text to type in, or dismiss" if kind == "prompt" else "accept or dismiss"
        return (
            f"The page opened a dialog ({kind}), which blocks it until answered. Answer it with handle_dialog "
            f"({how}). Its message:\n"
            + untrusted(str(d.get("message") or "")[:DIALOG_CHARS], await self.url_of(context))
        )

    async def answer_dialog(self, tab: dict, accept: bool, text: str | None) -> str:
        """Accept or dismiss the tab's dialog. Reports a navigation, or what changed on the page."""
        context = tab["context"]
        kind = next((self._dialogs[c].get("type") for c in self._tab_dialogs(context)), None)
        params = {"context": context, "accept": accept} | ({"userText": text} if text is not None else {})

        async def answer():
            try:
                await self.call("browsingContext.handleUserPrompt", params)
            except BiDiError as e:
                if e.error == "no such alert":
                    self._forget_dialogs(context)
                    raise BrowserError(f"No dialog is open in {tab['id']}.") from None
                if e.error == "unsupported operation":
                    raise BrowserError(UNANSWERABLE) from None
                raise
            self._forget_dialogs(context)  # userPromptClosed may come after the reply

        ref = Ref(tab["id"], context, "")  # the tab itself, like press
        result = f"{'Accepted' if accept else 'Dismissed'} the {kind + ' ' if kind else ''}dialog in {tab['id']}."
        if nav := await self._settle(ref, answer):
            return f"{result} {nav}."
        return result + await self._changes(ref)

    # -- tabs ---------------------------------------------------------------

    def _tab_id(self, context: str, tab: str | None = None) -> str:
        if context not in self._tab_ids:
            if tab is None:
                tab = f"t{self._next_tab}"
                self._next_tab += 1
            self._tab_ids[context] = tab
            self._contexts[tab] = context
        return self._tab_ids[context]

    def _adopt(self, contexts: list[dict]) -> None:
        """Give tabs from before a reconnect their old ids: same URL first, then same site, in tab order."""
        orphans, self._orphans = self._orphans, []
        for same in (lambda a, b: a == b, lambda a, b: _site(a) != "" and _site(a) == _site(b)):
            for c in contexts:
                match = c["context"] not in self._tab_ids and next((o for o in orphans if same(o[1], c["url"])), None)
                if match:
                    orphans.remove(match)
                    self._tab_id(c["context"], match[0])

    def use(self, tab_id: str) -> None:
        """Make a tab the default for calls without tab_id."""
        if tab_id in self._used:
            self._used.remove(tab_id)
        self._used = [*self._used, tab_id][-USED_TABS:]

    def default(self, open_ids: Iterable[str]) -> str | None:
        """The tab calls without tab_id go to: the one zenpilot used last that's still open."""
        open_ids = set(open_ids)
        return next((t for t in reversed(self._used) if t in open_ids), None)

    async def tabs(self, probe: bool = True) -> list[dict]:
        """Top-level tabs. With probe, also fetch titles and work out the active tab."""
        contexts = (await self.call("browsingContext.getTree", {"maxDepth": 0}))["contexts"]
        if self._orphans:
            self._adopt(contexts)
        tabs = [
            {
                "id": self._tab_id(c["context"]),
                "context": c["context"],
                "url": c["url"],
                "window": c.get("clientWindow"),
                "title": "",
                "active": False,
            }
            for c in contexts
        ]
        live = {t["context"] for t in tabs}
        for t in tabs:  # tabs from before this session, which no event has named yet
            self._pages.setdefault(t["context"], t["url"])
        for ctx in [c for c in self._tab_ids if c not in live]:
            self.refs.drop_tab(self._tab_ids[ctx])
            del self._contexts[self._tab_ids.pop(ctx)]
        state = {"next": self._next_tab, "tabs": [[t["id"], t["url"]] for t in tabs]}
        if state != self._saved:
            self._saved = state
            try:
                save_state(self._state, state)
            except OSError:
                pass  # ids still survive reconnects, just not restarts
        if probe and tabs:
            await self._probe(tabs)
        return tabs

    async def _probe(self, tabs: list[dict]) -> None:
        """Fetch the tabs' titles and mark the one the user is on as active."""

        async def state(tab):
            try:
                return await self.run(tab["context"], TAB_STATE_JS, timeout=3)
            except (BrowserError, BiDiError):
                return ["", "hidden", False]

        states = await asyncio.gather(*(state(t) for t in tabs))
        windows = (await self.call("browser.getClientWindows"))["clientWindows"]
        focused_window = next((w["clientWindow"] for w in windows if w.get("active")), None)

        default = self.default(t["id"] for t in tabs)

        # Zen has no "selected tab" API. Focus and visibility identify it while the window
        # is on screen; when it's covered they go stale, so the tab zenpilot last used breaks ties.
        def rank(t, state):
            _, visibility, focus = state
            visible = visibility == "visible"
            in_focused_window = visible and t["window"] == focused_window
            return 4 * focus + 2 * visible + in_focused_window + 2.5 * (t["id"] == default)

        for t, state in zip(tabs, states, strict=True):
            t["title"] = state[0] or ""
        max(zip(tabs, states, strict=True), key=lambda ts: rank(*ts))[0]["active"] = True

    async def selection(self) -> dict | None:
        """The text the user selected in a tab they can see, {text, title, url}, or None.

        A covered tab keeps its old selection, so only visible tabs count; the focused window's first.
        """
        tabs = await self.tabs(probe=False)

        async def read(tab):
            try:
                return await self.run(tab["context"], SELECTION_JS, timeout=2, sandbox="zenpilot")
            except (BrowserError, BiDiError):
                return ["", "hidden", ""]

        states = await asyncio.gather(*(read(t) for t in tabs))
        found = [(t, s) for t, s in zip(tabs, states, strict=True) if s[1] == "visible" and s[2]]
        if len(found) > 1:
            windows = (await self.call("browser.getClientWindows"))["clientWindows"]
            focused = next((w["clientWindow"] for w in windows if w.get("active")), None)
            found.sort(key=lambda ts: ts[0]["window"] != focused)
        if not found:
            return None
        tab, (title, _, text) = found[0]
        return {"text": text, "title": title or "", "url": tab["url"]}

    async def in_view(self) -> list[dict]:
        """The tabs the user can see, [{id, title, url}]: the focused window's (two in a split view), else any."""
        tabs = await self.tabs(probe=False)

        async def read(tab):
            try:
                return await self.run(tab["context"], TAB_STATE_JS, timeout=2, sandbox="zenpilot")
            except (BrowserError, BiDiError):
                return ["", "hidden", False]

        states = await asyncio.gather(*(read(t) for t in tabs))
        seen = [(t, s[0]) for t, s in zip(tabs, states, strict=True) if s[1] == "visible"]
        windows = (await self.call("browser.getClientWindows"))["clientWindows"]
        focused = next((w["clientWindow"] for w in windows if w.get("active")), None)
        seen = [ts for ts in seen if ts[0]["window"] == focused] or seen
        return [{"id": t["id"], "title": title or "", "url": t["url"]} for t, title in seen]

    def last_url(self) -> str:
        """The URL of the page in the tab zenpilot used last, as last seen, or ""."""
        return next((self._pages.get(self._contexts[t], "") for t in reversed(self._used) if t in self._contexts), "")

    async def tab(self, tab_id: str | None) -> dict:
        """A tab by id, or with None the default: the tab zenpilot used last, else the user's."""
        tabs = await self.tabs(probe=False)
        if tab_id is None:
            if not tabs:
                raise BrowserError(NO_WINDOW)
            if default := self.default(t["id"] for t in tabs):
                return next(t for t in tabs if t["id"] == default)
            await self._probe(tabs)  # nothing used yet, or all of it closed
            return next(t for t in tabs if t["active"])
        tab = next((t for t in tabs if t["id"] == tab_id.strip().lower()), None)
        if tab is None:
            raise BrowserError(f"Unknown tab id '{tab_id}': that tab was closed. Call list_tabs for current ids.")
        return tab

    async def url_of(self, context: str) -> str:
        return (await self.call("browsingContext.getTree", {"root": context, "maxDepth": 0}))["contexts"][0]["url"]

    async def new_tab(self) -> str:
        # A foreground create waits for the tab to become visible, which never happens
        # while Zen's window is covered. Create in the background, then activate.
        try:
            context = (await self.call("browsingContext.create", {"type": "tab", "background": True}))["context"]
        except BiDiError as e:
            if "getTabBrowser" in e.message:  # Firefox's remote agent fails like this with no browser window
                raise BrowserError(NO_WINDOW) from None
            raise
        tab = self._tab_id(context)
        await self.activate({"id": tab, "context": context})
        return tab

    async def activate(self, tab: dict, front: bool = False) -> None:
        """Make tab the default, and select it in Zen if Zen is in front or `front` asks to bring it there."""
        self.use(tab["id"])
        if not (front or frontmost(self._zen_pid)):
            return  # Firefox focuses the window to select a tab, which on macOS raises Zen over the user's app
        # Selects the tab at once, but the reply waits on window focus and visibility changes
        # that a covered window never delivers, so nothing waits for it. Errors are dropped too.
        sent = asyncio.ensure_future(self.call("browsingContext.activate", {"context": tab["context"]}, timeout=10))
        _pending.add(sent)  # the loop keeps only a weak reference to a task
        sent.add_done_callback(lambda t: _pending.discard(t) or t.cancelled() or t.exception())
        await asyncio.sleep(0)  # sent now, before the commands that follow it

    async def close_tab(self, tab: dict) -> str:
        """Close a tab. Returns where calls without tab_id go now if it was the default, else ""."""
        was_default = self.default(self._contexts) == tab["id"]
        await self.call("browsingContext.close", {"context": tab["context"]})
        if tab["context"] == self._badge_tab:
            self._badge_tab = None
        self.refs.drop_tab(tab["id"])
        self._forget_dialogs(tab["context"])
        self._used = [t for t in self._used if t != tab["id"]]
        if not was_default:
            return ""
        if default := self.default(t["id"] for t in await self.tabs(probe=False)):
            return f"Calls without tab_id now go to {default}."
        return "Calls without tab_id now go to the tab the user is on."

    async def navigate(self, tab: dict, url: str) -> tuple[str, bool]:
        """Navigate and wait for load. Returns (final url, still_loading)."""
        self.refs.drop_tab(tab["id"])
        self.use(tab["id"])
        self._stopped_navs.pop(tab["context"], None)
        # url was checked; the sites it redirects to are checked as they come.
        async with self._guarding(tab["context"]):
            try:
                await self.call("browsingContext.navigate", {"context": tab["context"], "url": url, "wait": "complete"})
                loading = False
            except BrowserTimeout:
                loading = True
            except BiDiError as e:
                if stopped := self._stopped_navs.pop(tab["context"], None):
                    raise self._redirect_blocked(stopped) from None
                raise BrowserError(f"Navigation to {url} failed: {e.message or e.error}") from None
        if stopped := self._stopped_navs.pop(tab["context"], None):
            raise self._redirect_blocked(stopped)
        return await self.url_of(tab["context"]), loading

    def _redirect_blocked(self, url: str) -> Blocked:
        """A navigation the guard stopped on its way, for the server to ask the user to allow its site."""
        site = domain_of(url)
        return Blocked(
            f"The page redirected to {site}, which isn't on the zenpilot allowlist, so zenpilot stopped it before "
            f"any request went there. If they want you to use it, ask the user to {allow_hint(site)}.",
            site or None,
            url,
        )

    async def go(self, tab: dict, where: str) -> tuple[str, bool]:
        """Go "back" or "forward" in the tab's history, or "reload" it, and wait until the page settles.

        Returns (url, still_loading), like navigate.
        """
        self.refs.drop_tab(tab["id"])
        self.use(tab["id"])
        context = tab["context"]
        self._stopped_navs.pop(context, None)
        async with self._guarding(context):  # the page it goes to may be on a site that's no longer allowed
            try:
                if where == "reload":
                    await self._reload(tab)
                    loading = False
                else:
                    deadline = time.monotonic() + 30  # for the step and the load together, like navigate's
                    delta = HISTORY_STEPS[where]
                    await self.call("browsingContext.traverseHistory", {"context": context, "delta": delta})
                    loading = not await self._loaded(context, deadline - time.monotonic())
            except BrowserTimeout:
                loading = True
            except BiDiError as e:
                if e.error == "no such history entry":
                    raise BrowserError(f"There's no page to go {where} to in {tab['id']}.") from None
                if not (stopped := self._stopped_navs.pop(context, None)):
                    what = "reload" if where == "reload" else f"go {where}"
                    raise BrowserError(f"Couldn't {what}: {e.message or e.error}") from None
                raise BrowserError(self._stopped_note(stopped)) from None
        if stopped := self._stopped_navs.pop(context, None):
            # Not retried on the user's say-so, as a redirect is: going back again would go further back.
            raise BrowserError(self._stopped_note(stopped))
        if loading:
            return await self.url_of(context), True
        # The page the outline describes, and the one a reload right after this reloads.
        return await self._still(tab), False

    async def _reload(self, tab: dict) -> None:
        """Reload the tab and wait for the load. Once more if another load in the tab cut it short."""
        params = {"context": tab["context"], "wait": "complete"}
        before = await self.url_of(tab["context"])
        try:
            await self.call("browsingContext.reload", params)
        except BiDiError as e:
            # A single-page site still fetching the page it went to, say, or its script loading another page.
            if "NS_BINDING_ABORTED" not in f"{e.error} {e.message}":
                raise
            # Only the page Claude asked to reload: if the site took the tab elsewhere, it stays there.
            if await self._still(tab) == before:
                await self.call("browsingContext.reload", params)

    async def _still(self, tab: dict, timeout: float = SETTLE_SECONDS) -> str:
        """Wait until the tab's URL hasn't changed and no request was in flight for SETTLE_MS. Returns its URL.

        A single-page site (GitHub, say) goes back, forward or to another page without a new document:
        readyState stays "complete" while it fetches and renders the page, and may set the URL as it goes.
        Gives up after timeout, as a page can keep a request open, and at a dialog, which holds the page.
        """
        context = tab["context"]
        start = time.monotonic()
        url, since = await self.url_of(context), start
        while not self._tab_dialogs(context):
            now = time.monotonic()
            if now - since >= SETTLE_MS / 1000 and self.network_quiet_ms(tab) >= SETTLE_MS:
                break
            if now - start >= timeout:
                break
            await asyncio.sleep(0.1)
            if (later := await self.url_of(context)) != url:
                url, since = later, time.monotonic()
        return url

    async def _loaded(self, context: str, timeout: float = 30) -> bool:
        """Wait for the tab's page to finish loading, since traverseHistory returns once the step is taken."""
        deadline = time.monotonic() + timeout
        while not self._tab_dialogs(context):  # a dialog holds the load until it's answered
            try:
                if await self.run(context, READY_JS, timeout=2) == "complete":
                    return True
            except (BrowserTimeout, BiDiError):  # between two documents
                pass
            if time.monotonic() >= deadline:
                break
            await asyncio.sleep(0.1)
        return False

    # -- page content -----------------------------------------------------

    async def _walk(
        self,
        context: str,
        root: dict | None = None,
        count_to: int = 0,
        max_items: int = MAX_ITEMS,
        budget: int = COUNT_MS,
        search: bool = False,
    ) -> tuple[list[tuple[Item, dict | None]], int, list[tuple[int, Item]], bool]:
        """One frame's outline, or root's: (item, child frame or None) pairs, how many lines it has
        (counted up to count_to, or for budget ms past the first MAX_ITEMS), the sections that start
        past the pairs, with their line numbers, and whether the walk stopped before the page's end.
        search, for find, adds footnote markers and the longer text of text lines."""
        out, total, later, stopped = await self.run(
            context, WALKER_JS, max_items, root, count_to, budget, min(max_items, MAX_ITEMS), search, timeout=20
        )
        items = [
            (Item(d, line, context, node and node["sharedId"], key, size=size, text=text or "", note=bool(note)), frame)
            for d, line, node, frame, key, size, text, note in out
        ]
        sections = [
            (n, Item(d, line, context, node["sharedId"], key, size=size)) for d, line, node, key, size, n in later
        ]
        return items, total, sections, bool(stopped)

    async def _frame_check(self, key: str, ref: Ref, frame_allowed: Callable[[str], str | None]) -> None:
        """Refuse a ref in a frame whose site isn't allowed now: it may have been when the ref was read."""
        if ref.context != self.top_context(ref) and (reason := frame_allowed(await self.url_of(ref.context))):
            raise BrowserError(f"Ref {key} is in a frame that can't be read: {reason}.")

    async def _section(self, key: str, ref: Ref, frame_allowed: Callable[[str], str | None]):
        """_walk from the ref's element."""
        try:
            await self._frame_check(key, ref, frame_allowed)
            walked = await self._walk(ref.context, {"sharedId": ref.shared_id}, COUNT_TO)
        except BiDiError as e:
            if e.error in STALE_ERRORS:
                raise _stale(key) from None
            raise
        if not walked[0]:  # gone from the page, or hidden
            raise StaleRef(f"Ref {key} is no longer visible. Call read_page again.")
        return walked

    async def read_page(
        self, tab: dict, frame_allowed: Callable[[str], str | None], query: str = "", key: str | None = None
    ) -> str:
        """Outline of the page, or of the ref key's element. frame_allowed(url) gives a reason to skip a frame.

        With a query, the interactive lines containing it, with where each is, then the lines of text
        that do, or "" if none do. A footnote marker like [12] matches by its name only.
        """
        items: list[Item] = []
        later: list[tuple[int, Item]] = []
        truncated, total, stopped = False, 0, False

        async def collect(context: str, base: int, walked=None):
            nonlocal truncated, total, stopped
            if walked is None:
                # find looks further than read_page shows, so it reaches what a cut outline left out.
                if query:
                    walked = await self._walk(
                        context, count_to=COUNT_TO, max_items=COUNT_TO, budget=FIND_MS, search=True
                    )
                else:
                    walked = await self._walk(context, count_to=COUNT_TO)
                # Without its notes, a search's outline is read_page's, which actions report changes against.
                self._outlines[context] = [item.line for item, _ in walked[0] if not item.note][:MAX_ITEMS]
            out, lines, sections, cut = walked
            stopped |= cut
            truncated |= cut or lines > len(out)
            total += lines
            later.extend((n, replace(it, depth=it.depth + base)) for n, it in sections)
            for item, frame in out:
                item.depth += base
                items.append(item)
                if not frame:
                    continue
                try:
                    url = await self.url_of(frame["context"])
                    if reason := frame_allowed(url):
                        item.line += f" [skipped: {reason}]"
                    else:
                        self._frame_tops[frame["context"]] = tab["context"]
                        await collect(frame["context"], item.depth + 1)
                except (BrowserError, BiDiError):
                    item.line += " [not readable]"

        found = ""
        if key:
            # Only this part of the page: the tab's other refs stay, and so does the outline
            # that actions report changes against.
            ref, walked, found = await self._target(key, lambda k, r: self._section(k, r, frame_allowed))
            await collect(ref.context, 0, walked)
        else:
            self.refs.drop_tab(tab["id"])
            await collect(tab["context"], 0)
        # Single-page apps often render after the load event: give a near-empty page a moment.
        for _ in range(0 if key else READ_RETRIES):
            if len(items) > 2:
                break
            await asyncio.sleep(0.5)
            items.clear()
            later.clear()
            truncated, total, stopped = False, 0, False
            await collect(tab["context"], 0)
        mark_unique(items, tab["context"])
        if key and ref.context == tab["context"]:
            # Unique in the section isn't unique on the page. Refs are found again by a walk of the
            # whole page, so only those it finds as the same element can be.
            page: dict[str, list[str | None]] = {}
            for it, _ in (await self._walk(tab["context"]))[0]:
                page.setdefault(it.key, []).append(it.shared_id)
            for it in items:
                it.unique = it.unique and page.get(it.key) == [it.shared_id]
        url = await self.url_of(tab["context"])  # where the refs were read, to find them again there only
        if query:
            want = query.lower()
            # A note's line ends in where it points, which every note on the page shares, e.g. #cite_note-.
            controls = [
                replace(it, depth=0)
                for it in items
                if it.shared_id and not it.size and want in ((it.key or "") if it.note else it.line).lower()
            ]
            texts, count = text_matches(items, query)
            if not controls and not texts:
                return ""
            await self._near(controls)
            out = render(controls + texts, self.refs, tab["id"], truncated, url, self._session, total, matches=True)
            if count > len(texts):
                out += f"\n[{count - len(texts)} more lines of text match. To narrow, use more of it, or get_text]"
            return out
        outline = render(items, self.refs, tab["id"], truncated, url, self._session, total, later, stopped=stopped)
        return f"{found.strip()}\n{outline}" if found else outline

    async def _near(self, items: list[Item]) -> None:
        """Add where each control is to its line, e.g. 'button "Add to cart" — in "Blue mug, 12 CHF"'."""
        by_context: dict[str, list[Item]] = {}
        for it in items[:MAX_NEAR]:
            by_context.setdefault(it.context, []).append(it)
        for context, group in by_context.items():
            try:
                near = await self.run(context, NEAR_JS, *[{"sharedId": it.shared_id} for it in group])
            except (BrowserError, BiDiError):
                continue  # the lines are still usable without it
            for it, n in zip(group, near if isinstance(near, list) else [], strict=False):
                if isinstance(n, list) and len(n) == 2 and isinstance(n[1], str) and n[1]:
                    where = "in" if n[0] == "in" else "under"
                    it.line += f" — {where} {json.dumps(n[1][:NEAR_CHARS], ensure_ascii=False)}"

    async def get_text(
        self,
        tab: dict,
        frame_allowed: Callable[[str], str | None],
        max_chars: int,
        offset: int = 0,
        key: str | None = None,
    ) -> tuple[str, str]:
        """The page's main text, or the ref key's element's, from offset. Returns (title, text).

        frame_allowed(url) gives a reason not to read a ref in a frame.
        """
        found = ""
        if key:

            async def read(key: str, ref: Ref) -> list:
                try:
                    await self._frame_check(key, ref, frame_allowed)
                    got = await self.run(ref.context, GET_TEXT_JS, max_chars, offset, {"sharedId": ref.shared_id})
                except BiDiError as e:
                    if e.error in STALE_ERRORS:
                        raise _stale(key) from None
                    raise
                if got is None:
                    raise _stale(key)
                if got == "hidden":
                    raise StaleRef(f"Ref {key} is no longer visible. Call read_page again.")
                return got

            _, (title, length, text, end), found = await self._target(key, read)
        else:
            title, length, text, end = await self.run(tab["context"], GET_TEXT_JS, max_chars, offset, None)
        if offset and not text:
            text = f"[no text past offset {offset}; the text has {length} characters]"
        elif end < length:
            more = f"ref={key}, " if key else ""
            text += f"\n[more: get_text({more}offset={end}); {length} characters in all]"
        text = text or "[no text]"
        return title, f"{found.strip()}\n{text}" if found else text

    async def screenshot(self, tab: dict, key: str | None = None, max_size: int = SHOT_MAX) -> tuple[bytes, str]:
        """JPEG of the tab's viewport, or of the ref's element, its longer side at most max_size pixels.

        Returns (image, note): the note says when the ref was found again or the image was scaled down.
        """
        params = {"format": {"type": "image/jpeg", "quality": 0.8}}
        note = ""
        if key:
            ref, (w, h, dpr), note = await self._target(key, self._box)
            context, top = ref.context, self.top_context(ref)
            params |= {"origin": "document", "clip": {"type": "element", "element": {"sharedId": ref.shared_id}}}
        else:
            context = top = tab["context"]
            w, h, dpr = await self.run(context, BOX_JS, None)
        # A lower device pixel ratio renders fewer pixels for the same CSS layout, so the page doesn't reflow.
        scale = min(1.0, max_size / (max(w, h) * dpr))
        badged = top == self._badge_tab  # reading doesn't put the badge up, so a screenshot doesn't either
        if badged:
            await self._badge(top, "hidden")
        await self._hide_own_ui_at(top)
        try:
            if scale < 1:
                await self.call("browsingContext.setViewport", {"context": top, "devicePixelRatio": dpr * scale})
                await self.run(top, REPAINT_JS)
            r = await self.call("browsingContext.captureScreenshot", {"context": context, **params})
        finally:
            if scale < 1:
                try:
                    await self.call("browsingContext.setViewport", {"context": top, "devicePixelRatio": None})
                except (BrowserError, BiDiError):
                    pass
            await self._show_own_ui(top)
            if badged:
                await self._show()
        if scale < 1:
            note += f" Scaled down to {max_size} pixels on its longer side; raise max_size if details are too small."
        return base64.b64decode(r["data"]), note.strip()

    async def _box(self, key: str, ref: Ref) -> list:
        """The ref's element's size in CSS pixels and the page's device pixel ratio."""
        try:
            box = await self.run(ref.context, BOX_JS, {"sharedId": ref.shared_id})
        except BiDiError as e:
            if e.error in STALE_ERRORS:
                raise _stale(key) from None
            raise
        if box is None:
            raise _stale(key)
        if not (box[0] and box[1]):
            raise StaleRef(f"Ref {key} is no longer visible. Call read_page again.")
        return box

    # -- input ----------------------------------------------------------------

    def ref(self, key: str) -> Ref:
        ref = self.refs.get(key)
        if ref is None:
            raise BrowserError(
                f"Unknown ref '{key}'. Refs come from the latest read_page of a tab and expire "
                "when read_page runs again or the page navigates. Call read_page again."
            )
        return ref

    def ref_key(self, key: str) -> str | None:
        """The ref's role and name, for the audit log."""
        ref = self.refs.get(key)
        return ref.key if ref else None

    def top_context(self, ref: Ref) -> str:
        return self._contexts.get(ref.tab, ref.context)

    async def ref_url(self, key: str) -> str:
        """URL of the tab a ref belongs to."""
        ref = self.ref(key)
        if ref.tab not in self._contexts:
            await self.tabs(probe=False)  # first call after a reconnect: match tabs to their ids
        try:
            return await self.url_of(self._contexts[ref.tab])
        except (KeyError, BiDiError):
            raise BrowserError(f"The tab ref {key} belonged to is gone. Call list_tabs, then read_page.") from None

    async def _found_again(self, key: str, ref: Ref) -> Ref | None:
        """Find a ref's element again by its role and name, if it's the only one on the same page."""
        if ref.tab not in self._contexts:
            await self.tabs(probe=False)
        context = self._contexts.get(ref.tab)
        if not ref.url or not context or (await self.url_of(context)).split("#")[0] != ref.url.split("#")[0]:
            return None
        same = await self._with_key(context, ref.key)
        if len(same) != 1:
            return None
        ref = replace(ref, context=context, shared_id=same[0].shared_id, session=self._session)
        self.refs.replace(key, ref)
        return ref

    async def _with_key(self, context: str, key: str) -> list[Item]:
        """The frame's controls whose role and name is key."""
        same = [it for it, _ in (await self._walk(context))[0] if it.key == key]
        if not same:  # maybe a footnote marker, which only find lists
            same = [it for it, _ in (await self._walk(context, search=True))[0] if it.key == key]
        return same

    async def ref_by_key(self, tab: dict, key: str, wait: float = KEY_WAIT_SECONDS) -> str:
        """A ref for the one control in the tab's page whose role and name is key, e.g. 'button "Apply"'.

        Waits up to wait seconds for it to show up. Controls in frames aren't looked at.
        """
        key = key.strip()
        for i in range(int(wait / 0.25) + 1):
            if i:
                await asyncio.sleep(0.25)
            if same := await self._with_key(tab["context"], key):
                break
        if not same:
            raise BrowserError(
                f"Nothing on the page is {key}. Give a role and name exactly as read_page shows them, "
                'like button "Apply", or a ref.'
            )
        if len(same) > 1:
            raise BrowserError(f"{len(same)} controls on the page are {key}. Use a ref: find lists them with refs.")
        url = await self.url_of(tab["context"])  # where it was found, so it can be found again there
        return self.refs.add(Ref(tab["id"], tab["context"], same[0].shared_id, key, url, self._session))

    async def _target[T](self, key: str, check: Callable[[str, Ref], Awaitable[T]]) -> tuple[Ref, T, str]:
        """The ref's element, found again by role and name if needed. Returns (ref, check's result, note)."""
        ref = self.ref(key)
        self.use(ref.tab)  # acting on a ref uses its tab, so press_key and the like go there next
        if ref.session == self._session:
            try:
                return ref, await check(key, ref), ""
            except StaleRef:
                if not (ref := await self._found_again(key, ref)):
                    raise
        elif not (ref := await self._found_again(key, ref)):
            raise BrowserError(
                f"Ref {key} is from before zenpilot reconnected to Zen and can't be found again "
                "by role and name. Call read_page again."
            )
        return ref, await check(key, ref), f" ({key} was found again as {ref.key})"

    async def _prepare(self, key: str, ref: Ref) -> tuple[str, str, str]:
        """Scroll the node into view. Returns (tagName, input type or "", covering element or "")."""
        try:
            status, tag, cover, kind = await self.run(ref.context, PREPARE_JS, {"sharedId": ref.shared_id})
        except BiDiError as e:
            if e.error in STALE_ERRORS:
                raise _stale(key) from None
            raise
        if status == "stale":
            raise _stale(key)
        if status == "hidden":
            raise StaleRef(f"Ref {key} is no longer visible. Call read_page again.")
        return tag, kind, cover

    async def _actions(self, ref: Ref, actions: list[dict], point: list | None = None) -> None:
        """Perform input actions; point is where a click lands (CLICK_POINT_JS), to know it on the badge."""
        top = self.top_context(ref)
        if self._tab_dialogs(top):
            raise BrowserError(DIALOG_OPEN)
        self._input = (any(a["type"] == "key" for a in actions), point, ref.context == top)
        self._busy_input = True
        # A dialog holds the actions' reply until it's answered, so stop waiting when one opens.
        opened = self._bidi.expect("browsingContext.userPromptOpened", lambda p: p["context"] in (top, ref.context))
        act = asyncio.ensure_future(self.call("input.performActions", {"context": ref.context, "actions": actions}))
        try:
            await asyncio.wait({act, opened}, return_when=asyncio.FIRST_COMPLETED)
            if act.done():
                try:
                    act.result()
                except BrowserTimeout:
                    raise BrowserTimeout(UNANSWERABLE) from None
        finally:
            if not act.done():  # it ends when the dialog is answered; nobody waits for it now
                act.add_done_callback(lambda t: t.cancelled() or t.exception())
            opened.cancel()
            self._busy_input, self._acted = False, time.monotonic()

    async def _click(self, ref: Ref, button: int = 0, double: bool = False) -> None:
        origin = {"type": "element", "element": {"sharedId": ref.shared_id}}
        press = [{"type": "pointerDown", "button": button}, {"type": "pointerUp", "button": button}]
        point = await self._click_point(ref)
        self._cleared = cleared = await self._clear_badge(ref, point)
        self._cleared_own = own = await self._hide_own_ui(ref, point)
        try:
            await self._actions(
                ref,
                [
                    {
                        "type": "pointer",
                        "id": "mouse",
                        "parameters": {"pointerType": "mouse"},
                        # Two presses in a row at one spot are a double click, as for a person.
                        "actions": [{"type": "pointerMove", "x": 0, "y": 0, "origin": origin}, *press * (1 + double)],
                    }
                ],
                point,
            )
        finally:
            if cleared:
                await self._show()
            if own:
                await self._show_own_ui(self.top_context(ref))

    async def _sandboxed(self, context: str, fn: str, *args):
        """Call a JS function in zenpilot's sandbox, where the page's scripts can't change what it sees."""
        r = await self.call(
            "script.callFunction",
            {
                "functionDeclaration": fn,
                "target": {"context": context, "sandbox": "zenpilot"},
                "arguments": [_arg(a) for a in args],
                "awaitPromise": False,
                "resultOwnership": "none",
            },
            timeout=3,
        )
        return unwrap(r["result"]) if r.get("type") == "success" else None

    async def captcha(self, context: str) -> bool:
        """Whether the tab shows a captcha the user has to solve. False when that can't be told."""
        try:
            if seen := await self._sandboxed(context, CAPTCHA_JS):
                return seen == "shown"
            frames = (await self.call("browsingContext.getTree", {"root": context}))["contexts"][0]["children"]
            return any(TURNSTILE in url for url in _frame_urls(frames or []))
        except (BrowserError, BiDiError):
            return False

    async def _click_point(self, ref: Ref) -> list | None:
        """Where a click on the ref lands, or None if that can't be told."""
        try:
            return await self._sandboxed(ref.context, CLICK_POINT_JS, {"sharedId": ref.shared_id})
        except (BrowserError, BiDiError):
            return None

    async def _clear_badge(self, ref: Ref, point: list | None) -> bool:
        """Hide the badge if the click would land on it, so it reaches the page. True if it was hidden."""
        top = self.top_context(ref)
        if not point or top != self._badge_tab:
            return False
        x, y, screen = (point[0], point[1], False) if ref.context == top else (point[2], point[3], True)
        if x is None or y is None:
            return False
        try:
            return bool(await self._sandboxed(top, CLEAR_BADGE_JS, x, y, screen))
        except (BrowserError, BiDiError):
            return False

    async def _hide_own_ui(self, ref: Ref, point: list | None = None) -> bool:
        """Hide the floating panel where the action at point lands, or everywhere with no point.

        True if anything was hidden; _show_own_ui puts it back.
        """
        top = self.top_context(ref)
        if not point:
            return await self._hide_own_ui_at(top)
        x, y, screen = (point[0], point[1], False) if ref.context == top else (point[2], point[3], True)
        return x is not None and y is not None and await self._hide_own_ui_at(top, x, y, screen)

    async def _hide_own_ui_at(
        self, context: str, x: float | None = None, y: float | None = None, screen: bool = False
    ) -> bool:
        try:
            return bool(await self._sandboxed(context, HIDE_OWN_UI_JS, x, y, screen))
        except (BrowserError, BiDiError):
            return False

    async def _show_own_ui(self, context: str) -> None:
        with suppress(BrowserError, BiDiError):  # the page may have navigated away, taking the panel with it
            await self._sandboxed(context, SHOW_OWN_UI_JS)

    async def _keys(self, ref: Ref, keys: list[str | tuple[str, ...]]) -> None:
        """Press keys in order; a tuple is a chord, e.g. (SHIFT, ENTER)."""
        for i in range(0, len(keys), 100):
            chunk = []
            for k in keys[i : i + 100]:
                k = k if isinstance(k, tuple) else (k,)
                chunk += [{"type": "keyDown", "value": c} for c in k]
                chunk += [{"type": "keyUp", "value": c} for c in reversed(k)]
            await self._actions(ref, [{"type": "key", "id": "keyboard", "actions": chunk}])

    async def _settle(self, ref: Ref, action, moves: bool = True) -> str:
        """Run an input action; if it starts a navigation or opens a tab, wait and report it.

        With moves, a page that changes its URL in place counts as a navigation too: a single-page
        site's link (GitHub's Issues tab, say) goes to the new page in the same document.
        """
        top = self.top_context(ref)
        before = await self.url_of(top) if moves else ""
        gate = self.gate
        if gate:  # what this action sends, in the next WINDOW_SECONDS too, goes through the effect gate
            gate.tabs.add(top)
            await self.gate_tabs()
            gate.acting = True
        try:
            return await self._settle_guarded(ref, action, top, before, moves)
        finally:
            if gate:
                gate.acting, gate.acted = False, time.monotonic()

    async def _settle_guarded(self, ref: Ref, action, top: str, before: str, moves: bool) -> str:
        # While the action runs, a navigation it starts, and a tab it opens, are held until checked.
        async with self._guarding(top, every_tab=True):
            stopped = self._expect_stop(top)
            started = self._bidi.expect("browsingContext.navigationStarted", lambda p: p["context"] == top)
            loaded = self._bidi.expect("browsingContext.load", lambda p: p["context"] == top)
            created = self._bidi.expect("browsingContext.contextCreated", lambda p: p.get("parent") is None)
            # A download link starts a navigation that never loads, so a download ends the wait too.
            began = self._bidi.expect(
                "browsingContext.downloadWillBegin", lambda p: self._in_tab(p.get("context"), top)
            )
            moved = [self._bidi.expect(m, lambda p: p.get("context") == top) for m in MOVE_EVENTS]
            gated = self._gate_navs[top] = asyncio.get_running_loop().create_future()
            try:
                await action()
                await asyncio.wait({started, created, began, stopped}, timeout=0.4)
                notes = []
                if started.done() and not started.exception() and not stopped.done():
                    await asyncio.wait({loaded, began, stopped, gated}, timeout=15, return_when=asyncio.FIRST_COMPLETED)
                if stopped.done():  # the navigation's first request, or a redirect, went to a site that isn't allowed
                    notes.append(self._stopped_note(stopped.result()))
                elif started.done() and not started.exception():
                    if loaded.done() and not loaded.exception():
                        notes.append(f"Page navigated to {await self.url_of(top)}")
                        landed.set({"id": ref.tab, "context": top})
                    elif not began.done() and not gated.done():  # gated: approval redoes the action
                        notes.append("A navigation started and is still loading")
                elif moves and not began.done() and await self._moved(top, before, moved):
                    # Like a load: the outline then shows the page it went to, not the old one's changes.
                    tab = {"id": ref.tab, "context": top}
                    notes.append(f"Page moved to {await self._still(tab)}")
                    landed.set(tab)
                if created.done() and not created.exception():
                    # The page opened it from zenpilot's action, so it's where the task goes on.
                    new = created.result()["context"]
                    tab = self._tab_id(new)
                    self.use(tab)
                    notes.append(f"A new tab {tab} opened; calls without tab_id now go to it")
                    if new in self._guarded:  # its first request comes soon after; say if the guard stopped it
                        if new not in self._stopped_navs:
                            with suppress(TimeoutError):
                                await asyncio.wait_for(asyncio.shield(self._expect_stop(new)), NEW_TAB_STOP_WAIT)
                        if url := self._stopped_navs.pop(new, None):
                            notes.append(f"In {tab}, " + self._stopped_note(url))
                if began.done() and not began.exception():
                    await self._wait_downloads(top)
                if downloads := self._download_note(top):
                    notes.append(downloads)
                return ". ".join(notes)
            finally:
                self._gate_navs.pop(top, None)
                for fut in (started, loaded, created, began, stopped, gated, *moved):
                    fut.cancel()

    async def _moved(self, top: str, before: str, events: list[asyncio.Future]) -> bool:
        """Whether the tab's URL changed in place since before, by MOVE_EVENTS or else by comparing it."""
        if self._move_events and not any(f.done() and not f.exception() for f in events):
            return False
        # A pushState that keeps the URL (a page saving its state, say) isn't a move.
        return await self.url_of(top) != before

    async def _wait_downloads(self, top: str) -> None:
        """Give the tab's new downloads a moment to finish, so a small file is reported done."""
        for _ in range(int(DOWNLOAD_WAIT / 0.1)):
            new = (d for d in self._downloads.values() if d["told"] is None and d["status"] is None)
            if not any(self._in_tab(d["context"], top) for d in new):
                return
            await asyncio.sleep(0.1)

    async def _changes(self, ref: Ref) -> str:
        """What changed in the ref's frame since it was last read, with refs for new controls."""
        if note := await self.dialog_note(self.top_context(ref)):
            return "\n" + note
        old = self._outlines.get(ref.context)
        if old is None:
            return ""
        try:
            # The frame may be on a site that isn't allowed now: _settle doesn't see a frame navigate,
            # nor a navigation that starts late. Checked on both sides, as the walk takes a while.
            before = await self.url_of(ref.context)
            items = [item for item, _ in (await self._walk(ref.context))[0]]
            url = await self.url_of(ref.context)
        except (BrowserError, BiDiError):
            return ""
        if not (self.allowed(before) and self.allowed(url)):
            self._outlines.pop(ref.context, None)
            what = "page" if ref.context == self.top_context(ref) else "frame"
            site = _site(url if self.allowed(before) else before) or "a site"
            return f"\nThe {what} is now on {site}, which isn't allowed, so its changes aren't shown."
        self._outlines[ref.context] = [it.line for it in items]
        mark_unique(items, self.top_context(ref))
        left, now = Counter(old), Counter(it.line for it in items)
        added = []
        for i, it in enumerate(items):
            if left[it.line]:
                left[it.line] -= 1
            else:
                added.append(i)
        removed = []
        for line in old:
            if now[line]:
                now[line] -= 1
            else:
                removed.append(line)
        if not added and not removed:
            return UNCHANGED
        lines = []
        where = _contexts(items)
        for i in added[:MAX_ADDED]:
            it, line = items[i], items[i].line
            if it.shared_id:
                new = Ref(ref.tab, it.context, it.shared_id, it.key or "", url if it.unique else "", self._session)
                line = f"{self.refs.add(new)} {line}"
            lines.append(f"+ {where.get(i, '')}{line}")
        if len(added) > MAX_ADDED:
            lines.append(f"[{len(added) - MAX_ADDED} more lines appeared; read_page shows the whole page]")
        # A long list of what went away (the old page of a wizard, say) says little; what's new matters.
        if len(removed) > MAX_REMOVED:
            lines.append(f"- [{len(removed)} lines went away]")
        else:
            lines += [f"- {line}" for line in removed]
        return "\nPage changes:\n" + untrusted("\n".join(lines), url)

    async def changes(self, tab: dict, keys: Iterable[str] = ()) -> str:
        """What changed on the tab's page since it was last read, and in the frames of the refs keys."""
        top = Ref(tab["id"], tab["context"], "")
        if self._tab_dialogs(tab["context"]):
            return await self._changes(top)  # the dialog: reading a frame would wait for its answer
        frames = {top.context: top} | {r.context: r for k in keys if (r := self.refs.get(k))}
        found = [c for r in frames.values() if (c := await self._changes(r))]
        changed = [c for c in found if c != UNCHANGED]
        return "".join(changed) if changed else "".join(found[:1])  # "didn't change" once, not per frame

    async def click(self, key: str, double: bool = False, button: str = "left", changes: bool = True) -> str:
        """Click the ref's element. changes=False leaves out what changed on the page, for steps to report once."""
        if button not in BUTTONS:
            raise BrowserError(f"button must be 'left' or 'right', not {button!r}.")
        ref, (_, _, cover), note = await self._target(key, self._prepare)
        verb = ("double-" if double else "") + ("" if button == "left" else f"{button}-") + "clicked"
        verb = verb.capitalize()  # "Clicked", "Double-clicked", "Right-clicked"
        result = f"{verb} {key}{note}."
        right = button == "right"
        if right:
            if self._tab_dialogs(self.top_context(ref)):  # checked here too, so the guard isn't left behind
                raise BrowserError(DIALOG_OPEN)
            await self.run(ref.context, MENU_GUARD_JS, sandbox="zenpilot")
        try:
            nav = await self._settle(ref, lambda: self._click(ref, BUTTONS[button], double))
        finally:
            own_menu = None
            if right and not self._tab_dialogs(self.top_context(ref)):  # a dialog blocks scripts
                with suppress(BrowserError, BiDiError):  # the page may have navigated away
                    own_menu = await self.run(ref.context, MENU_RESULT_JS, sandbox="zenpilot")
        # The badge or the floating panel got out of the way.
        if cover and not (cover == "zenpilot-badge" and self._cleared) and not (cover == OWN_UI and self._cleared_own):
            result += f" Note: its center was covered by <{cover}>, which received the click."
        if own_menu is False:
            result += " The page has no menu of its own there, so Zen's menu was kept closed."
        if nav:
            return result + f" {nav}."
        return result + (await self._changes(ref) if changes else "")

    async def drag(self, from_key: str, to_key: str) -> str:
        """Drag one element onto another: a mouse drag, or HTML drag and drop events where that won't do."""
        src, _, note = await self._target(from_key, self._box)
        dst, _, to_note = await self._target(to_key, self._box)
        if src.context != dst.context:
            raise BrowserError(f"{from_key} and {to_key} are in different tabs or frames. Drag within one page.")
        view = await self.run(src.context, DRAG_VIEW_JS, {"sharedId": src.shared_id}, {"sharedId": dst.shared_id})
        if view[0] == "stale":
            raise BrowserError(f"{from_key} or {to_key} is stale: the page changed. Call read_page again.")
        if view[0] == "apart":
            raise BrowserError(
                f"{from_key} and {to_key} don't fit on screen together, so they can't be dragged in one move. "
                "Make the viewport taller with resize_window, or move it in steps."
            )
        how, sx, sy, tx, ty = view[1:]
        top, el = self.top_context(src), {"sharedId": src.shared_id}
        method = how

        async def act():
            nonlocal method
            if how == "mouse":
                await self.run(src.context, DRAG_PROBE_JS, sandbox="zenpilot")
                try:
                    await self._actions(src, [self._drag_moves(src, dst, (sx, sy), (tx, ty))])
                except Exception:
                    if not self._tab_dialogs(top):  # take the probe off the page; a dialog blocks scripts
                        with suppress(BrowserError, BiDiError):
                            await self.run(src.context, DRAG_PROBE_RESULT_JS, sandbox="zenpilot")
                    raise
                if self._tab_dialogs(top):
                    return
                started, dropped = 0, 0
                with suppress(BrowserError, BiDiError):  # the drop navigated or removed the frame: it worked
                    started, dropped = await self.run(src.context, DRAG_PROBE_RESULT_JS, sandbox="zenpilot")
                if not started or dropped:
                    return
            # The page uses HTML drag and drop, which Zen doesn't finish for a mouse drag.
            method = await self._drag_events(src, el, {"sharedId": dst.shared_id})

        own = await self._hide_own_ui(src)  # the drag's path may cross it anywhere
        try:
            nav = await self._settle(src, act)
        finally:
            if own:
                await self._show_own_ui(top)
        result = {
            "mouse": f"Dragged {from_key}{note} to {to_key}{to_note} with the mouse.",
            "dropped": f"Dragged {from_key}{note} to {to_key}{to_note} with HTML drag and drop events from "
            "zenpilot's own script, as Zen's mouse drag doesn't finish those.",
            "refused": f"Sent HTML drag and drop events from {from_key}{note} to {to_key}{to_note}, but {to_key} "
            "doesn't take drops. Try the element around it, or the list or area it's in.",
            "canceled": f"The page wouldn't let {from_key}{note} be dragged (it canceled the drag).",
            "stale": f"{from_key} or {to_key} went away during the drag. Call read_page again.",
            "dialog": f"Started dragging {from_key}{note} to {to_key}{to_note}, but the page opened a dialog.",
        }[method]
        if nav:
            return result + f" {nav}."
        return result + await self._changes(src)

    def _drag_moves(self, src: Ref, dst: Ref, start: tuple[float, float], end: tuple[float, float]) -> dict:
        """Press on the source, move to the target in steps that take a while, release there."""

        def on(r: Ref) -> dict:
            return {"type": "element", "element": {"sharedId": r.shared_id}}

        moves = [{"type": "pointerMove", "x": 0, "y": 0, "origin": on(src)}, {"type": "pointerDown", "button": 0}]
        for i in range(1, DRAG_STEPS + 1):
            f = i / (DRAG_STEPS + 1)
            x, y = start[0] + (end[0] - start[0]) * f, start[1] + (end[1] - start[1]) * f
            moves.append({"type": "pointerMove", "x": int(x), "y": int(y), "duration": DRAG_STEP_MS})
        moves += [
            {"type": "pointerMove", "x": 0, "y": 0, "origin": on(dst), "duration": DRAG_STEP_MS},
            {"type": "pause", "duration": 100},  # drop targets often highlight before they take a drop
            {"type": "pointerUp", "button": 0},
        ]
        return {"type": "pointer", "id": "mouse", "parameters": {"pointerType": "mouse"}, "actions": moves}

    async def _drag_events(self, ref: Ref, src: dict, dst: dict) -> str:
        """Run DRAG_EVENTS_JS. A dialog the page opens on drop holds the script, so stop waiting then."""
        top = self.top_context(ref)
        opened = self._bidi.expect("browsingContext.userPromptOpened", lambda p: p["context"] in (top, ref.context))
        run = asyncio.ensure_future(self.run(ref.context, DRAG_EVENTS_JS, src, dst, sandbox="zenpilot"))
        self._busy_input = True
        try:
            await asyncio.wait({run, opened}, return_when=asyncio.FIRST_COMPLETED)
            return run.result() if run.done() else "dialog"
        finally:
            if not run.done():  # it ends when the dialog is answered; nobody waits for it now
                run.add_done_callback(lambda t: t.cancelled() or t.exception())
            opened.cancel()
            self._busy_input, self._acted = False, time.monotonic()

    async def type(self, key: str, text: str, submit: bool, changes: bool = True) -> str:
        ref, result = await self._type(key, text)
        if submit and (nav := await self._settle(ref, lambda: self._keys(ref, [ENTER]))):
            return result + f" Pressed Enter. {nav}."
        if submit:
            result += " Pressed Enter."
        await asyncio.sleep(0.3)  # suggestion lists and validation messages show up as you type
        return result + (await self._changes(ref) if changes else "")

    async def _type(self, key: str, text: str) -> tuple[Ref, str]:
        """Replace the field's content with text. Errors never repeat the text: it's the user's."""
        ref, (tag, kind, _), note = await self._target(key, self._prepare)
        if kind in VALUE_INPUTS:
            value = await self.run(ref.context, SET_VALUE_JS, {"sharedId": ref.shared_id}, text)
            if value is None:
                raise BrowserError(f"Ref {key} is disabled or read-only.")
            if text and not value:
                raise BrowserError(f"That isn't a valid {kind} value for {key}. Use the format {VALUE_INPUTS[kind]}.")
            result = f"Set {key}{note} to {value!r}."
        else:
            if tag == "SELECT":
                # Clicking would open the native popup; focus and type to pick an option instead.
                await self.run(ref.context, "(el) => el.focus()", {"sharedId": ref.shared_id})
            else:
                await self._click(ref)
                await self.run(ref.context, SELECT_CONTENT_JS, {"sharedId": ref.shared_id})
            await self._keys(ref, [SPECIAL_KEYS.get(ch, ch) for ch in text] or [BACKSPACE])
            result = f"Typed {len(text)} characters into {key}{note}."
            if ref.key.startswith("combobox"):
                result += " If it offers a list, use select to pick an option; typing alone may not choose it."
        return ref, result

    async def hover(self, key: str) -> str:
        ref, (_, _, cover), note = await self._target(key, self._prepare)
        origin = {"type": "element", "element": {"sharedId": ref.shared_id}}
        own = await self._hide_own_ui(ref, await self._click_point(ref))
        try:
            await self._actions(
                ref,
                [
                    {
                        "type": "pointer",
                        "id": "mouse",
                        "parameters": {"pointerType": "mouse"},
                        "actions": [{"type": "pointerMove", "x": 0, "y": 0, "origin": origin}],
                    }
                ],
            )
            await asyncio.sleep(0.3)  # menus and tooltips take a moment to open
            result = f"Hovered {key}{note}."
            if cover and not (cover == OWN_UI and own):
                result += f" Note: its center was covered by <{cover}>, which got the pointer."
            return result + await self._changes(ref)
        finally:  # back over the pointer, the panel may close what the hover opened
            if own:
                await self._show_own_ui(self.top_context(ref))

    async def press(self, tab: dict, spec: str, changes: bool = True) -> str:
        """Press keys in the tab's focused element. Reports a navigation, or what changed on the page."""
        keys = parse_keys(spec)
        ref = Ref(tab["id"], tab["context"], "")  # the tab itself: keys go to whatever has focus
        if nav := await self._settle(ref, lambda: self._keys(ref, keys)):
            return f"Pressed {spec}. {nav}."
        return f"Pressed {spec}." + (await self._changes(ref) if changes else "")

    async def wait_for(
        self,
        tab: dict,
        *,
        text: str | None,
        key: str | None,
        url_contains: str | None,
        timeout_ms: int,
        allowed,
        text_gone: str | None = None,
        network_idle: bool = False,
    ) -> bool:
        """Poll until every given condition holds, checking the site on every poll. Returns False on timeout."""
        ref = self.ref(key) if key is not None else None
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout_ms / 1000
        while True:
            if self.stopped:
                raise BrowserError(
                    "The user pressed Stop on zenpilot's badge in Zen, so the wait ended. Ask them how to go on."
                )
            if (
                await self._conditions_hold(tab, text, ref, url_contains, allowed)
                and (text_gone is None or not await self.run(tab["context"], WAIT_TEXT_JS, text_gone))
                and (not network_idle or self.network_quiet_ms(tab) >= NETWORK_IDLE_MS)
            ):
                return True
            left = deadline - loop.time()
            if left <= 0:
                return False
            await asyncio.sleep(min(WAIT_POLL_SECONDS, left))

    async def _conditions_hold(
        self, tab: dict, text: str | None, ref: Ref | None, url_contains: str | None, allowed
    ) -> bool:
        url = await self.url_of(tab["context"])
        allowed(url)  # raises Blocked if a redirect left the allowlist
        if url_contains is not None and url_contains not in url:
            return False
        if text is not None and not await self.run(tab["context"], WAIT_TEXT_JS, text):
            return False
        if ref is not None:
            try:
                if not await self.run(ref.context, WAIT_VISIBLE_JS, {"sharedId": ref.shared_id}):
                    return False
            except BiDiError:  # the node is gone
                return False
        return True

    async def _find_option(self, ref: Ref, option: str, wait: float) -> tuple[str, dict | None, list[str], int]:
        """Look for the option, for up to wait seconds while the list opens or filters."""
        for i in range(int(wait / 0.25) + 1):
            if i:
                await asyncio.sleep(0.25)
            found = await self.run(ref.context, FIND_OPTION_JS, {"sharedId": ref.shared_id}, option)
            if found[0] != "none":
                break
        return found

    async def select(self, key: str, option: str, changes: bool = True) -> str:
        ref, result, nav = await self._choose(key, option, repr(option))
        if nav:
            return result + f" {nav}."
        return result + (await self._changes(ref) if changes else "")

    async def _choose(self, key: str, option: str, said: str, quote_matches: bool = True) -> tuple[Ref, str, str]:
        """Pick the option. Returns (ref, result, navigation note or ""). Errors name the option as said.

        Without quote_matches, an error doesn't list the options that matched: each contains the option given.
        """
        ref, (tag, _, _), note = await self._target(key, self._prepare)
        el = {"sharedId": ref.shared_id}
        found = await self._find_option(ref, option, 0)
        if tag != "SELECT" and found[0] == "none":
            await self._click(ref)  # opens it
            found = await self._find_option(ref, option, 1)
            if found[0] == "none" and tag in ("INPUT", "TEXTAREA"):
                await self.run(ref.context, SELECT_CONTENT_JS, el)  # type to filter, as a person would
                await self._keys(ref, list(option))
                found = await self._find_option(ref, option, 3)
        status, opt, names, total = found
        if status == "none":
            listed = f" Its options include: {', '.join(map(repr, names))}." if names else " No options showed up."
            raise BrowserError(f"No option matching {said} in {key}.{listed}")
        if status == "ambiguous" and not quote_matches:
            raise BrowserError(
                f"{said} matches several options in {key}. Give the option's exact text; "
                f"read_page(ref={key}) or find lists them."
            )
        if status == "ambiguous":
            raise BrowserError(f"{said} matches several options in {key}: {', '.join(map(repr, names))}. Be exact.")
        nav = ""
        if tag == "SELECT":
            if not await self.run(ref.context, PICK_NATIVE_JS, el, opt):
                raise BrowserError(f"Ref {key} is disabled.")
        else:
            opt_ref = replace(ref, shared_id=opt["sharedId"])
            await self._wait_still(key, opt_ref)  # a click on a popup that's still animating open can miss
            nav = await self._settle(ref, lambda: self._click(opt_ref))
            if not nav and self._tab_dialogs(self.top_context(ref)):
                # Reading the page would wait for the dialog's answer.
                return ref, f"Clicked the option {names[0]!r} in {key}{note}.", ""
        chosen, open_ = await self._chosen(ref)
        # Typeahead fills a combobox's text before anything is chosen, so it only counts once the list closes.
        if not open_ and (names[0].lower() in chosen.lower() or (chosen and chosen.lower() in names[0].lower())):
            result = f"Selected {names[0]!r} in {key}{note}."
        else:
            shown = chosen if len(chosen) <= 80 else chosen[:79] + "…"  # a combobox's whole text, page-set
            state = "its list is still open" if open_ else f"it shows {shown!r}"
            result = (
                f"Clicked the option {names[0]!r} in {key}{note}, but {state}, so the choice may not have been "
                "committed. Check with read_page or screenshot."
            )
        return ref, result, nav

    async def _wait_still(self, key: str, ref: Ref) -> None:
        """Scroll an option into view once, then wait (up to 2s) until it stops moving."""
        await self._prepare(key, ref)
        last = None
        for _ in range(10):
            rect = await self.run(ref.context, RECT_JS, {"sharedId": ref.shared_id})
            if rect == last:
                return
            last = rect
            await asyncio.sleep(0.2)

    async def _chosen(self, ref: Ref) -> tuple[str, bool]:
        """What the dropdown shows as chosen, once its list closes (waiting up to 2s), and whether it's open."""
        for _ in range(8):
            await asyncio.sleep(0.25)
            chosen, open_ = await self.run(ref.context, CHOSEN_JS, {"sharedId": ref.shared_id})
            if not open_:
                break
        return chosen, open_

    async def _check(self, key: str, want: bool) -> tuple[Ref, str, str]:
        """Check or uncheck a checkbox, radio or switch by clicking it, if it isn't already.

        Returns (ref, result, navigation note or ""): some pages submit or reload when one changes.
        """
        ref, (_, _, cover), note = await self._target(key, self._prepare)
        el = {"sharedId": ref.shared_id}
        state = await self.run(ref.context, CHECKED_JS, el)
        if state is None:
            raise BrowserError(f"Ref {key} doesn't say whether it's checked. Use click for it.")
        if state == want:
            return ref, f"{key}{note} was already {'checked' if want else 'unchecked'}.", ""
        if not want and ref.key.startswith(("radio", "menuitemradio")):
            raise BrowserError(f"Radio {key} can't be unchecked by clicking it. Check another option in its group.")
        if nav := await self._settle(ref, lambda: self._click(ref)):
            return ref, f"Clicked {key}{note}.", nav  # the element is gone with the old page
        if self._tab_dialogs(self.top_context(ref)):
            return ref, f"Clicked {key}{note}.", ""  # reading the page would wait for the dialog's answer
        for _ in range(5):  # frameworks may update it a moment later
            await asyncio.sleep(0.1)
            if (state := await self.run(ref.context, CHECKED_JS, el)) == want:
                return ref, f"{'Checked' if want else 'Unchecked'} {key}{note}.", ""
        covered = f" Its center was covered by <{cover}>, which received the click." if cover else ""
        raise BrowserError(f"Clicked {key}{note}, but it's still {'checked' if state else 'unchecked'}.{covered}")

    def _halted(self) -> str:
        """Why an action that takes several steps should stop now, or ""."""
        if self.stopped:
            return "The user pressed Stop on zenpilot's badge in Zen. Ask them how to go on."
        if self.paused:  # the badge's Pause
            return "The user paused zenpilot in Zen. Ask them how to go on."
        return ""

    async def _is_text(self, key: str) -> bool:
        """Whether the ref's element is an <input> or <textarea>, which take typing."""
        _, (tag, _, _), _ = await self._target(key, self._prepare)
        return tag in ("INPUT", "TEXTAREA")

    async def fill_form(self, fields: list[tuple[str, str]], submit: str | None = None) -> str:
        """Fill (ref, value) fields in order, click submit if given, then report the page changes once.

        Values are what the user would type, so no message here repeats one.
        """
        plan = []
        for i, (key, value) in enumerate(fields, 1):
            role = self.ref(key).key.partition(" ")[0]
            if role in TOGGLE_ROLES and value.strip().lower() not in ("true", "false"):
                raise BrowserError(f'Field {i} ({key}) is a {role}: give "true" or "false". Nothing was filled.')
            if role not in TOGGLE_ROLES | CHOICE_ROLES | TEXT_ROLES:
                use = "upload" if role == "file" else "click"
                raise BrowserError(
                    f"Field {i} ({key}) is a {role or 'page element'}, not a field to fill: use {use} for it. "
                    "Nothing was filled."
                )
            plan.append((key, value, role))
        if submit is not None:
            self.ref(submit)  # an unknown ref fails now, before anything is filled
        done: list[str] = []
        lines: list[str] = []

        def progress(i: int) -> str:
            rest = [k for k, _, _ in plan[i:]] + ([submit] if submit else [])
            return f"Filled: {', '.join(done) or 'none'}. Not done: {', '.join(rest) or 'none'}."

        ref = None
        for i, (key, value, role) in enumerate(plan):
            if why := self._halted():
                raise BrowserError(f"{why} {progress(i)}")
            nav = ""
            try:
                if role in TOGGLE_ROLES:
                    ref, result, nav = await self._check(key, value.strip().lower() == "true")
                elif role in CHOICE_ROLES or (role == "combobox" and not await self._is_text(key)):
                    # A custom dropdown (a div with role combobox) takes no typing: pick its option.
                    ref, result, nav = await self._choose(key, value, "the value given", quote_matches=False)
                else:
                    ref, result = await self._type(key, value)
            except (BrowserError, BiDiError) as e:
                raise BrowserError(f"Field {i + 1} of {len(plan)} ({key}) failed: {e} {progress(i)}") from None
            done.append(key)
            lines.append(result)
            dialog = not nav and self._tab_dialogs(self.top_context(ref))
            if (nav or dialog) and (i + 1 < len(plan) or submit):
                # Not result: it can quote the option the value matched.
                then = "the page opened a dialog" if dialog else _without_paths(nav)
                then = then[0].lower() + then[1:]
                raise BrowserError(
                    f"Field {i + 1} of {len(plan)} ({key}) was filled, then {then}, so filling stopped there. "
                    + ("Answer it with handle_dialog. " if dialog else "")
                    + progress(i + 1)
                )
            if nav:
                return "\n".join(lines) + f" {nav}."
        if submit is not None:
            if why := self._halted():
                raise BrowserError(f"{why} {progress(len(plan))}")
            try:
                ref, (_, _, cover), note = await self._target(submit, self._prepare)
            except BrowserError as e:
                raise BrowserError(f"Couldn't click {submit}: {e} {progress(len(plan))}") from None
            sref = ref
            lines.append(f"Clicked {submit}{note}.")
            if cover:
                lines[-1] += f" Note: its center was covered by <{cover}>, which received the click."
            try:
                nav = await self._settle(sref, lambda: self._click(sref))
            except (BrowserError, BiDiError) as e:
                # It may have been clicked all the same, so it isn't listed as not done.
                raise BrowserError(f"Clicking {submit} failed: {e} Filled: {', '.join(done)}.") from None
            if nav:
                return "\n".join(lines) + f" {nav}."
        await asyncio.sleep(0.3)  # validation messages and dependent fields show up after input
        return "\n".join(lines) + await self._changes(ref)

    async def _file_input(self, key: str, ref: Ref) -> dict:
        status, *rest = await self.run(ref.context, FILE_INPUT_JS, {"sharedId": ref.shared_id})
        if status == "stale":
            raise _stale(key)
        if status == "none":
            raise BrowserError(f"Ref {key} isn't a file input, and has none inside it or in its label.")
        if status == "disabled":
            raise BrowserError(f"The file input {key} is disabled.")
        return {"input": rest[0], "multiple": rest[1]}

    async def upload(self, key: str, files: list[str]) -> str:
        ref, f, note = await self._target(key, self._file_input)
        if len(files) > 1 and not f["multiple"]:
            raise BrowserError(f"The file input {key} takes one file.")
        try:
            await self.call("input.setFiles", {"context": ref.context, "element": f["input"], "files": files})
        except BiDiError as e:
            if "InvalidStateError" in e.message:
                raise FilesRefused(e.message) from None
            raise
        names = await self.run(ref.context, FILE_NAMES_JS, f["input"])
        if len(names) != len(files):
            raise BrowserError(f"Zen didn't take the files: {key} now holds {names or 'none'}.")
        return f"Attached {', '.join(names)} to {key}{note}."

    async def scroll(self, tab: dict, direction: str | None, amount: int, key: str | None = None) -> str:
        """Scroll the page, or with a ref, bring its element into view or scroll inside it.

        Reports where it ended up and what changed, so an endless list's new items show up.
        """
        if key is None:
            ref, note = Ref(tab["id"], tab["context"], ""), ""  # the tab itself, like press
        else:
            # Not _prepare, which scrolls: bringing an item of a list into view would scroll the list back to it.
            ref, _, note = await self._target(key, self._box)
        top = self.top_context(ref)
        before = await self.url_of(top)
        # A page can navigate on scroll, e.g. to the next article. Then the old page's changes mean nothing,
        # and the new page may be on a site the user declined, so the navigation is reported instead. Watched
        # until the changes are read, past _settle's short wait. A navigation event, not a new URL: endless
        # lists often change the URL with history.pushState as they go.
        started = self._bidi.expect("browsingContext.navigationStarted", lambda p: p["context"] == top)
        try:
            return await self._scroll(tab, ref, note, direction, amount, key, before, started)
        finally:
            started.cancel()

    async def _scroll(
        self,
        tab: dict,
        ref: Ref,
        note: str,
        direction: str | None,
        amount: int,
        key: str | None,
        before: str,
        started: asyncio.Future,
    ) -> str:
        """scroll's work, with started resolving if the tab navigates meanwhile."""
        scroller = None
        # moves=False: an endless list's pushState isn't a new page, and its new items are the news.
        if direction is None and key is not None:
            done = f"Scrolled {key}{note} into view"
            nav = await self._settle(ref, lambda: self._prepare(key, ref), moves=False)
        else:
            direction = direction or "down"
            dx, dy = {"down": (0, 1), "up": (0, -1), "right": (1, 0), "left": (-1, 0)}[direction]
            if key is not None:
                scroller = await self.run(ref.context, SCROLLER_JS, {"sharedId": ref.shared_id}, dx, dy)
            done = f"Scrolled {direction}{f' in {key}{note}' if scroller else ''}"
            own = await self._hide_own_ui(ref)  # the wheel turns at the viewport's center, maybe over it
            try:
                nav = await self._settle(
                    ref, lambda: self._wheel(ref.context, scroller, dx * amount, dy * amount), moves=False
                )
            finally:
                if own:
                    await self._show_own_ui(self.top_context(ref))
        if nav:
            return f"{done}. {nav}."
        if direction is None:
            await asyncio.sleep(0.3)  # what came into view may start loading more
        await self._fetched(tab)
        if started.done() and not started.exception():
            url = await self.url_of(self.top_context(ref))
            if url.split("#")[0] != before.split("#")[0]:
                return f"{done}. Page navigated to {url}."
            return f"{done}. A navigation to {started.result()['url']} started and is still loading."
        if direction is None:
            return f"{done}." + await self._changes(ref)
        if scroller:
            w, h, x, y, sw, sh = await self.run(ref.context, SCROLLER_INFO_JS, scroller[0])
            result = f"Scrolled {direction} in {key}{note}: its scroll area is now at"
        else:
            w, h, x, y, sw, sh = await self.run(ref.context, SCROLL_INFO_JS)
            result = f"Scrolled {direction}."
            if key:
                result += f" Nothing around {key}{note} has its own scrollbar, so the page scrolled."
            result += " Viewport now at"
        result += f" y={y:.0f} of {sh:.0f} (height {h:.0f}), x={x:.0f} of {sw:.0f}."
        return result + await self._changes(ref)

    async def _fetched(self, tab: dict) -> None:
        """Wait (up to 2s) until no request has been in flight for 300ms, so an endless list's new items are in."""
        for _ in range(20):
            if self.network_quiet_ms(tab) >= 300:
                return
            await asyncio.sleep(0.1)

    async def _wheel(self, ctx: str, scroller: list | None, dx: int, dy: int) -> None:
        """Turn the mouse wheel by dx and dy pixels over SCROLLER_JS's [element, x, y], or the viewport's center."""
        el = scroller and scroller[0]
        before = await self.run(ctx, SCROLL_STATE_JS, el)
        if scroller:
            at = {"x": scroller[1], "y": scroller[2]}
        else:
            w, h, *_ = await self.run(ctx, SCROLL_INFO_JS)
            at = {"x": int(w // 2), "y": int(h // 2)}
        # Gecko clamps one wheel event to about a page of its scroll target, so send
        # the amount as several small ticks.
        amount, sx, sy = max(abs(dx), abs(dy)), (dx > 0) - (dx < 0), (dy > 0) - (dy < 0)
        steps = [WHEEL_STEP] * (amount // WHEEL_STEP) + [amount % WHEEL_STEP] * (amount % WHEEL_STEP > 0)
        ticks = [{"type": "scroll", **at, "deltaX": sx * step, "deltaY": sy * step} for step in steps]
        await self.call(
            "input.performActions",
            {"context": ctx, "actions": [{"type": "wheel", "id": "wheel", "actions": ticks}]},
        )
        # Smooth scrolling takes a while: wait until the position settles (up to 2s),
        # or give up after 0.4s if nothing moved at all.
        state = before
        for i in range(20):
            await asyncio.sleep(0.1)
            now = await self.run(ctx, SCROLL_STATE_JS, el)
            if now == state and (now != before or i >= 3):
                break
            state = now
        if state == before:
            await self.run(ctx, SCROLL_JS_FALLBACK, dx, dy, el)

    async def set_viewport(self, tab: dict, width: int | None, height: int | None) -> tuple[int, int]:
        """Set the tab's viewport in CSS pixels, or reset it with None. Returns the page's new inner size."""
        viewport = None if width is None else {"width": width, "height": height}
        await self.call("browsingContext.setViewport", {"context": tab["context"], "viewport": viewport})
        w, h, *_ = await self.run(tab["context"], SCROLL_INFO_JS)
        return w, h
