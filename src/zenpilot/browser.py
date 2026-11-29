"""Browser operations over WebDriver BiDi: tabs, page reading and trusted input."""

import asyncio
import base64
import re
import time
from collections import Counter, deque
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager, suppress
from dataclasses import replace
from http.client import responses
from importlib.resources import files
from urllib.parse import urlsplit

import websockets

from .bidi import BiDi, BiDiError
from .safety import load_state, save_state, untrusted
from .tree import MAX_ITEMS, WALKER_JS, Item, Ref, Refs, mark_unique, render, unwrap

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
NETWORK_IDLE_MS = 500  # with no request in flight for this long, wait_for's network_idle holds
# Firefox allows one BiDi session. Releasing it when idle lets Claude Desktop and
# several Claude Code sessions take turns. Zen renames every tab and node in a new
# session, so tabs get their old ids back by URL, and refs are found again by role and name.
IDLE_RELEASE_SECONDS = 120
WAITING_SECONDS = 8  # with no tool call for this long, the badge says Claude may be waiting for the user
READ_RETRIES = 3  # extra read_page attempts, 0.5s apart, while the page is near-empty
CONSOLE_LIMIT = 200  # console entries kept per tab
CONSOLE_CHARS = 2000  # of one entry's text or URL; pages can log strings of any size
NETWORK_LIMIT = 500  # requests kept per tab
BODY_BYTES = 1_000_000  # Zen keeps response bodies up to this size for network_request
SECRET_HEADERS = {"cookie", "set-cookie", "authorization", "proxy-authorization"}  # never kept
MAX_ADDED, MAX_REMOVED = 30, 8  # lines of page changes shown after an action; more removed ones become a count
CONTEXT_CHARS = 40  # of the dialog or form name an added line is prefixed with
DIALOG_CHARS = 1000  # of a dialog's message, which the page chooses
# Without this, Zen dismisses alert, confirm and prompt dialogs by itself, so clicking "Delete"
# behind a "Delete this?" confirm silently does nothing. Left open, they're answered with
# handle_dialog. beforeunload keeps its default (leave the page), so navigating never gets stuck.
CAPABILITIES = {
    "alwaysMatch": {"unhandledPromptBehavior": {"alert": "ignore", "confirm": "ignore", "prompt": "ignore"}}
}

# The badge (zenpilot's logo and name, so it isn't taken for Claude's own browser extension,
# and a Stop button) and a glow around the page in the logo's orange.
# It runs in a sandbox, so the page's scripts can't reach it or fake its button, and sits in
# a closed shadow root outside <body>, so read_page and get_text don't see it.
# The host gets the top z-index itself: as a fixed element it's a stacking context, so the
# z-indexes inside only order its own children, and a page's sticky header would cover the glow.
# state: "on", "waiting" (no tool call for a while), "stopped", "hidden" (for screenshots) or "off".
BADGE_JS = """(state, send, action) => {
  let b = globalThis.zenpilotBadge;
  if (state === "off") { b?.host.remove(); globalThis.zenpilotBadge = null; return; }
  if (!b) {
    const host = document.createElement("zenpilot-badge");
    const root = host.attachShadow({mode: "closed"});
    root.innerHTML = `<style>
      :host { all: initial !important; display: block !important; position: fixed !important;
        z-index: 2147483647 !important; width: 0; height: 0; }
      :host([hidden]) { display: none !important; }
      .edge { position: fixed; inset: 0; pointer-events: none; z-index: 2147483646;
        box-shadow: inset 0 0 4px 1px rgba(232, 96, 60, .9), inset 0 0 16px 3px rgba(232, 96, 60, .5),
          inset 0 0 44px 8px rgba(232, 96, 60, .22);
        animation: breathe 3s ease-in-out infinite; }
      .pill { position: fixed; left: 12px; bottom: 12px; z-index: 2147483647; display: flex;
        align-items: center; gap: 8px; padding: 5px 5px 5px 11px; border-radius: 999px;
        background: rgba(30, 30, 32, .94); color: #fff; box-shadow: 0 2px 12px rgba(0, 0, 0, .3);
        font: 500 12px/1.2 -apple-system, BlinkMacSystemFont, system-ui, sans-serif; }
      svg { width: 16px; height: 16px; flex: none; margin-left: -3px; }
      b { font-weight: 700; }
      .text { opacity: .8; max-width: 320px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
      .text:empty { display: none; }
      .stopped { padding-right: 12px; }
      .stopped svg { filter: grayscale(1); opacity: .7; }
      .stopped ~ .edge, .stopped button { display: none; }
      .waiting ~ .edge { animation: none; opacity: .45; }
      button { all: unset; cursor: pointer; padding: 4px 10px; border-radius: 999px;
        background: rgba(255, 255, 255, .14); font-weight: 600; }
      button:hover { background: rgba(255, 255, 255, .24); }
      button:focus-visible { outline: 2px solid #e8603c; }
      @keyframes breathe { 50% { opacity: .8; } }
      @media (prefers-reduced-motion: reduce) { .edge { animation: none; } }
    </style><div class="pill" role="status">LOGO<b>zenpilot</b><span class="text" aria-live="polite"></span>
      <button type="button">Stop</button></div><div class="edge"></div>`;
    b = globalThis.zenpilotBadge = {host, pill: root.querySelector(".pill"), text: root.querySelector(".text")};
    root.querySelector("button").addEventListener("click", (e) => {
      if (e.isTrusted) b.send("stop");
    });
  }
  b.send = send;
  if (!b.host.isConnected) document.documentElement.append(b.host);
  b.host.hidden = state === "hidden";
  if (state === "hidden") return;
  b.pill.classList.toggle("stopped", state === "stopped");
  b.pill.classList.toggle("waiting", state === "waiting");
  if (state === "stopped") b.text.textContent = "Stopped";
  else if (state === "waiting") b.text.textContent = "Claude may be waiting for you";
  else if (action != null) b.text.textContent = action;
}""".replace("LOGO", (files("zenpilot") / "logo.svg").read_text().strip())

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

GET_TEXT_JS = """(max) => {
  const articles = document.querySelectorAll("article");
  const root = document.querySelector("main, [role=main]") || (articles.length === 1 ? articles[0] : document.body);
  const text = (root?.innerText || "").replace(/[ \\t]+\\n/g, "\\n").replace(/\\n{3,}/g, "\\n\\n").trim();
  return [document.title, text.length, text.slice(0, max)];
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

# What a select, combobox or listbox shows as chosen, and whether its list is still open.
CHOSEN_JS = """(el) => {
  if (el.tagName === "SELECT") return [el.selectedOptions[0]?.text.trim() || "", false];
  const box = el.matches("input, textarea") ? el : el.querySelector("input, textarea");
  const chosen = box ? box.value
    : el.getAttribute("role") === "listbox" ? el.querySelector("[aria-selected=true]")?.innerText : el.innerText;
  const open = [el, box].some((e) => e?.getAttribute("aria-expanded") === "true");
  return [(chosen || "").replace(/\\s+/g, " ").trim(), open];
}"""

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
    prefix = "Page navigated to "
    notes = []
    for note in nav.split(". "):  # how _settle joins them; URLs have no spaces
        if note.startswith(prefix):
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
        if kind in ("dialog", "alertdialog", "form") and not it.shared_id:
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


class Browser:
    def __init__(self):
        self._bidi: BiDi | None = None
        self._lock = asyncio.Lock()
        self._next_tab = 1  # never reset (and shared through the state file), so old tab ids can't alias new tabs
        self._tab_ids: dict[str, str] = {}  # context -> "t1"
        self._contexts: dict[str, str] = {}  # "t1" -> context
        self._orphans: list[list[str]] = []  # [tab id, url] from the last session, matched on the next getTree
        self._state = ""  # state file with the tab ids, per port
        self._saved: dict = {}  # {"next": 5, "tabs": [[tab id, url], ...]} as last seen
        self._session = 0
        self._last_used: str | None = None  # tab zenpilot last opened, switched to or navigated
        self._busy = 0
        self._idle_timer: asyncio.TimerHandle | None = None
        self._waiting_timer: asyncio.TimerHandle | None = None
        self.refs = Refs()
        self._outlines: dict[str, list[str]] = {}  # context -> its lines at the latest read, to report changes
        self._badges: set[str] = set()  # contexts showing the badge
        self._acted = 0.0  # when the last input action ended
        self._busy_input = False  # an input action is running
        self.stopped = False  # the user pressed Stop on the badge
        self._console: dict[str, deque] = {}  # context -> its latest console messages and errors
        self._dialogs: dict[str, dict] = {}  # context -> the dialog open in it (userPromptOpened's params)
        self._frame_tops: dict[str, str] = {}  # frame context -> its tab's, for the frames read_page read
        self.allowed: Callable[[str], bool] = lambda url: False  # may a page's requests be recorded; set per call
        self._pages: dict[str, str] = {}  # tab context -> the URL of the page it shows
        self._network: dict[str, dict[str, dict]] = {}  # tab context -> its page's requests by id, oldest first
        self._collector: str | None = None  # Zen's store of response bodies for this session, if it has one
        self.mocking = False  # allow_request_mocking; set per call
        self._routes: dict[str, tuple[str, str, dict]] = {}  # intercept id -> (tab context, BiDi reply, its params)

    # -- connection -------------------------------------------------------

    async def connect(self, port: int) -> None:
        async with self._lock:
            if self._bidi and self._bidi.connected:
                return
            self._new_session(port)
            bidi = BiDi(f"ws://127.0.0.1:{port}/session")
            try:
                await bidi.connect(CAPABILITIES)
            except (OSError, websockets.InvalidHandshake) as e:
                raise BrowserError(
                    f"Can't reach Zen's remote agent on 127.0.0.1:{port} ({e}). "
                    "Ask the user to run `zenpilot launch`, or `zenpilot doctor` to see what's wrong."
                ) from None
            except BiDiError as e:
                if e.error == "session not created":
                    raise BrowserError(
                        "Zen already has an active automation session. Either another zenpilot "
                        "(Claude Desktop or Claude Code) is using it, or a previous one was killed "
                        "without ending its session; in that case Zen must be restarted."
                    ) from None
                raise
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
            except BaseException:
                await bidi.close()  # don't leave an orphaned session behind
                raise
            bidi.on("script.message", self._on_message)
            bidi.on("log.entryAdded", self._on_log)
            bidi.on("browsingContext.navigationCommitted", self._on_navigation)
            bidi.on("browsingContext.userPromptOpened", lambda p: self._dialogs.update({p["context"]: p}))
            bidi.on("browsingContext.userPromptClosed", lambda p: self._dialogs.pop(p.get("context"), None))
            bidi.on("browsingContext.contextCreated", self._on_created)
            bidi.on("network.beforeRequestSent", self._on_request)
            bidi.on("network.responseCompleted", self._on_response)
            bidi.on("network.fetchError", self._on_response)
            self._bidi = bidi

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
        self._badges.clear()
        self._dialogs.clear()
        self._frame_tops.clear()
        self._routes.clear()  # Zen drops a session's intercepts when it ends
        self._session += 1

    @property
    def connected(self) -> bool:
        return bool(self._bidi and self._bidi.connected)

    async def close(self) -> None:
        if self._bidi:
            if self._bidi.connected:
                for context in list(self._badges):
                    await self._badge(context, "off")
                try:
                    await self.tabs(probe=False)  # save the tabs' latest URLs, to match them by next time
                except (BrowserError, BiDiError):
                    pass
            await self._bidi.close()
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
        try:
            await self.connect(port)
            yield
        finally:
            self._busy -= 1
            loop = asyncio.get_running_loop()
            self._idle_timer = loop.call_later(IDLE_RELEASE_SECONDS, lambda: loop.create_task(self._release_if_idle()))
            self._waiting_timer = loop.call_later(WAITING_SECONDS, lambda: loop.create_task(self._show_waiting()))

    async def _show_waiting(self) -> None:
        """Between calls, Claude may be asking the user something in its own app; say so on the badge."""
        if self._busy == 0 and not self.stopped and self.connected:
            for context in list(self._badges):
                await self._badge(context, "waiting")

    async def _release_if_idle(self) -> None:
        async with self._lock:
            if self._busy == 0:
                await self.close()

    async def call(self, method: str, params: dict | None = None, timeout: float = 30) -> dict:
        try:
            return await self._bidi.send(method, params, timeout)
        except ConnectionError:
            raise BrowserError(
                "Lost the connection to Zen. Retry; if it persists, check that Zen is running."
            ) from None
        except TimeoutError:
            raise BrowserTimeout(f"Zen did not answer {method} within {timeout:g}s.") from None

    async def run(self, context: str, fn: str, *args, timeout: float = 15):
        """Call a JS function in a browsing context and return its unwrapped result."""
        r = await self.call(
            "script.callFunction",
            {
                "functionDeclaration": fn,
                "target": {"context": context},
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
                    "arguments": [_arg(state), {"type": "channel", "value": {"channel": "zenpilot"}}, _arg(action)],
                    "awaitPromise": False,
                    "resultOwnership": "none",
                },
                timeout=3,
            )
        except (BrowserError, BiDiError):
            pass
        if state == "off":
            self._badges.discard(context)
        else:
            self._badges.add(context)

    async def mark(self, context: str, action: str | None = None) -> None:
        """Show the badge on a tab zenpilot uses, saying what it's doing (None keeps the last words)."""
        await self._badge(context, "stopped" if self.stopped else "on", action)

    def _on_message(self, params: dict) -> None:
        if params.get("channel") != "zenpilot" or unwrap(params["data"]) != "stop":
            return
        # zenpilot's own click can land on the badge when it covers the target; that's not the user.
        if self._busy_input or time.monotonic() - self._acted < 1:
            return
        self.stopped = True
        for context in list(self._badges):
            asyncio.get_running_loop().create_task(self._badge(context, "stopped"))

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
        if params.get("parent") is None:
            self._pages[params["context"]] = params.get("url") or ""

    def _on_request(self, params: dict) -> None:
        """Record a tab's request if its page is allowlisted. A page load counts for the page it loads."""
        context, req = params.get("context"), params["request"]
        if params.get("isBlocked"):  # by a route; Zen holds it until it's answered
            asyncio.get_running_loop().create_task(self._answer(params))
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

    async def _answer(self, params: dict) -> None:
        """Fail or stub a request a route blocked, or let it through if its tab's page isn't allowlisted."""
        req = params["request"]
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
        if not probe or not tabs:
            return tabs

        async def state(tab):
            try:
                return await self.run(tab["context"], TAB_STATE_JS, timeout=3)
            except (BrowserError, BiDiError):
                return ["", "hidden", False]

        states = await asyncio.gather(*(state(t) for t in tabs))
        windows = (await self.call("browser.getClientWindows"))["clientWindows"]
        focused_window = next((w["clientWindow"] for w in windows if w.get("active")), None)

        # Zen has no "selected tab" API. Focus and visibility identify it while the window
        # is on screen; when it's covered they go stale, so the tab zenpilot last used breaks ties.
        def rank(t, state):
            _, visibility, focus = state
            visible = visibility == "visible"
            in_focused_window = visible and t["window"] == focused_window
            return 4 * focus + 2 * visible + in_focused_window + 2.5 * (t["id"] == self._last_used)

        for t, state in zip(tabs, states, strict=True):
            t["title"] = state[0] or ""
        max(zip(tabs, states, strict=True), key=lambda ts: rank(*ts))[0]["active"] = True
        return tabs

    async def tab(self, tab_id: str | None) -> dict:
        tabs = await self.tabs(probe=tab_id is None)
        if tab_id is None:
            if not tabs:
                raise BrowserError(NO_WINDOW)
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

    async def activate(self, tab: dict) -> None:
        self._last_used = tab["id"]
        try:
            # Selects the tab at once, but the reply waits on window focus and
            # visibility changes that a covered window never delivers.
            await self.call("browsingContext.activate", {"context": tab["context"]}, timeout=1)
        except BrowserTimeout:
            pass

    async def close_tab(self, tab: dict) -> None:
        await self.call("browsingContext.close", {"context": tab["context"]})
        self.refs.drop_tab(tab["id"])
        self._forget_dialogs(tab["context"])

    async def navigate(self, tab: dict, url: str) -> tuple[str, bool]:
        """Navigate and wait for load. Returns (final url, still_loading)."""
        self.refs.drop_tab(tab["id"])
        self._last_used = tab["id"]
        try:
            await self.call("browsingContext.navigate", {"context": tab["context"], "url": url, "wait": "complete"})
            loading = False
        except BrowserTimeout:
            loading = True
        except BiDiError as e:
            raise BrowserError(f"Navigation to {url} failed: {e.message or e.error}") from None
        return await self.url_of(tab["context"]), loading

    # -- page content -----------------------------------------------------

    async def _walk(self, context: str) -> tuple[list[tuple[Item, dict | None]], bool]:
        """One frame's outline: (item, child frame or None) pairs, and whether it was cut short."""
        out, truncated = await self.run(context, WALKER_JS, MAX_ITEMS, timeout=20)
        items = [(Item(d, line, context, node and node["sharedId"], key), frame) for d, line, node, frame, key in out]
        return items, truncated

    async def read_page(self, tab: dict, frame_allowed: Callable[[str], str | None], query: str = "") -> str:
        """Outline of the page; frame_allowed(url) returns a reason string to skip a frame.

        With a query, only the interactive lines containing it, or "" if none do.
        """
        self.refs.drop_tab(tab["id"])
        items: list[Item] = []
        truncated = False

        async def collect(context: str, base: int):
            nonlocal truncated
            out, trunc = await self._walk(context)
            self._outlines[context] = [item.line for item, _ in out]
            truncated |= trunc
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

        await collect(tab["context"], 0)
        # Single-page apps often render after the load event: give a near-empty page a moment.
        for _ in range(READ_RETRIES):
            if len(items) > 2:
                break
            await asyncio.sleep(0.5)
            items.clear()
            truncated = False
            await collect(tab["context"], 0)
        mark_unique(items, tab["context"])
        if query:
            items = [replace(it, depth=0) for it in items if it.shared_id and query.lower() in it.line.lower()]
            if not items:
                return ""
        url = await self.url_of(tab["context"])  # where the refs were read, to find them again there only
        return render(items, self.refs, tab["id"], truncated, url, self._session)

    async def get_text(self, tab: dict, max_chars: int) -> tuple[str, str]:
        title, length, text = await self.run(tab["context"], GET_TEXT_JS, max_chars)
        if length > max_chars:
            text += f"\n[truncated: showing {max_chars} of {length} characters]"
        return title, text or "[no text]"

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
        await self._badge(top, "hidden")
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
            await self.mark(top)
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
        same = [it for it, _ in (await self._walk(context))[0] if it.key == ref.key]
        if len(same) != 1:
            return None
        ref = replace(ref, context=context, shared_id=same[0].shared_id, session=self._session)
        self.refs.replace(key, ref)
        return ref

    async def _target[T](self, key: str, check: Callable[[str, Ref], Awaitable[T]]) -> tuple[Ref, T, str]:
        """The ref's element, found again by role and name if needed. Returns (ref, check's result, note)."""
        ref = self.ref(key)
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

    async def _actions(self, ref: Ref, actions: list[dict]) -> None:
        top = self.top_context(ref)
        if self._tab_dialogs(top):
            raise BrowserError(DIALOG_OPEN)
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

    async def _click(self, ref: Ref) -> None:
        origin = {"type": "element", "element": {"sharedId": ref.shared_id}}
        await self._actions(
            ref,
            [
                {
                    "type": "pointer",
                    "id": "mouse",
                    "parameters": {"pointerType": "mouse"},
                    "actions": [
                        {"type": "pointerMove", "x": 0, "y": 0, "origin": origin},
                        {"type": "pointerDown", "button": 0},
                        {"type": "pointerUp", "button": 0},
                    ],
                }
            ],
        )

    async def _keys(self, ref: Ref, keys: list[str | tuple[str, ...]]) -> None:
        """Press keys in order; a tuple is a chord, e.g. (SHIFT, ENTER)."""
        for i in range(0, len(keys), 100):
            chunk = []
            for k in keys[i : i + 100]:
                k = k if isinstance(k, tuple) else (k,)
                chunk += [{"type": "keyDown", "value": c} for c in k]
                chunk += [{"type": "keyUp", "value": c} for c in reversed(k)]
            await self._actions(ref, [{"type": "key", "id": "keyboard", "actions": chunk}])

    async def _settle(self, ref: Ref, action) -> str:
        """Run an input action; if it starts a navigation or opens a tab, wait and report it."""
        top = self.top_context(ref)
        started = self._bidi.expect("browsingContext.navigationStarted", lambda p: p["context"] == top)
        loaded = self._bidi.expect("browsingContext.load", lambda p: p["context"] == top)
        created = self._bidi.expect("browsingContext.contextCreated", lambda p: p.get("parent") is None)
        try:
            await action()
            await asyncio.wait({started, created}, timeout=0.4)
            notes = []
            if started.done() and not started.exception():
                try:
                    await asyncio.wait_for(loaded, 15)
                    notes.append(f"Page navigated to {await self.url_of(top)}")
                except TimeoutError:
                    notes.append("A navigation started and is still loading")
            if created.done() and not created.exception():
                tab = self._tab_id(created.result()["context"])
                notes.append(f"A new tab {tab} opened")
            return ". ".join(notes)
        finally:
            for fut in (started, loaded, created):
                fut.cancel()

    async def _changes(self, ref: Ref) -> str:
        """What changed in the ref's frame since it was last read, with refs for new controls."""
        if note := await self.dialog_note(self.top_context(ref)):
            return "\n" + note
        old = self._outlines.get(ref.context)
        if old is None:
            return ""
        try:
            items = [item for item, _ in (await self._walk(ref.context))[0]]
            url = await self.url_of(ref.context)
        except (BrowserError, BiDiError):
            return ""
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
            return "\nThe page outline didn't change (yet)."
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

    async def click(self, key: str) -> str:
        ref, (_, _, cover), note = await self._target(key, self._prepare)
        result = f"Clicked {key}{note}."
        if cover:
            result += f" Note: its center was covered by <{cover}>, which received the click."
        if nav := await self._settle(ref, lambda: self._click(ref)):
            return result + f" {nav}."
        return result + await self._changes(ref)

    async def type(self, key: str, text: str, submit: bool) -> str:
        ref, result = await self._type(key, text)
        if submit and (nav := await self._settle(ref, lambda: self._keys(ref, [ENTER]))):
            return result + f" Pressed Enter. {nav}."
        if submit:
            result += " Pressed Enter."
        await asyncio.sleep(0.3)  # suggestion lists and validation messages show up as you type
        return result + await self._changes(ref)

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
        if cover:
            result += f" Note: its center was covered by <{cover}>, which got the pointer."
        return result + await self._changes(ref)

    async def press(self, tab: dict, spec: str) -> str:
        """Press keys in the tab's focused element. Reports a navigation, or what changed on the page."""
        keys = parse_keys(spec)
        ref = Ref(tab["id"], tab["context"], "")  # the tab itself: keys go to whatever has focus
        if nav := await self._settle(ref, lambda: self._keys(ref, keys)):
            return f"Pressed {spec}. {nav}."
        return f"Pressed {spec}." + await self._changes(ref)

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

    async def select(self, key: str, option: str) -> str:
        ref, result, nav = await self._choose(key, option, repr(option))
        return result + (f" {nav}." if nav else await self._changes(ref))

    async def _choose(self, key: str, option: str, said: str) -> tuple[Ref, str, str]:
        """Pick the option. Returns (ref, result, navigation note or ""). Errors name the option as said."""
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
        if getattr(self, "paused", False):  # the badge's Pause, where this Browser has one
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
                    ref, result, nav = await self._choose(key, value, "the value given")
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
        if direction is None and key is not None:
            done = f"Scrolled {key}{note} into view"
            nav = await self._settle(ref, lambda: self._prepare(key, ref))
        else:
            direction = direction or "down"
            dx, dy = {"down": (0, 1), "up": (0, -1), "right": (1, 0), "left": (-1, 0)}[direction]
            if key is not None:
                scroller = await self.run(ref.context, SCROLLER_JS, {"sharedId": ref.shared_id}, dx, dy)
            done = f"Scrolled {direction}{f' in {key}{note}' if scroller else ''}"
            nav = await self._settle(ref, lambda: self._wheel(ref.context, scroller, dx * amount, dy * amount))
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
