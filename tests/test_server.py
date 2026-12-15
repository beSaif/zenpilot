"""Tool wrappers: audit records, allowlist hints and redirects, with the browser faked."""

import asyncio
import json
import re
import sys
import time
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from mcp import Client, StdioServerParameters
from mcp.types import ToolListChangedNotification

from zenpilot import server
from zenpilot.browser import Browser, landed
from zenpilot.safety import Config
from zenpilot.tree import Ref, Refs


class FakeBrowser:
    connected = True
    stopped = False
    gate = None  # the effect gate is off

    async def gate_tabs(self):
        pass

    def last_url(self):
        return ""

    paused = False
    badge_tab = None

    def __init__(self):
        self.tabs_list = [
            {"id": "t1", "context": "c1", "url": "https://ok.com/form", "title": "Form", "active": True},
            {"id": "t2", "context": "c2", "url": "https://mail.example.com/", "title": "Mail", "active": False},
        ]
        self.landing = "https://ok.com/done"
        self.wait_result = True
        self.outline = 'heading "Done"\nr2 button "Next"'
        self.refs = Refs()
        self.captchas: list[bool] = []  # what each captcha check finds, in turn; none left means none

    @asynccontextmanager
    async def session(self, port):
        yield

    async def tabs(self, probe=True):
        return self.tabs_list

    async def tab(self, tab_id):
        return next(t for t in self.tabs_list if t["id"] == (tab_id or "t1"))

    _used = None  # the one tab used, not a list

    def use(self, tab_id):
        self._used = tab_id

    def default(self, open_ids):
        return self._used if self._used in set(open_ids) else None

    def console(self, tab, level=None, limit=50, clear=False):
        self.console_args = (tab["id"], level, limit, clear)
        rows = [r for r in getattr(self, "console_rows", []) if level is None or r["level"] == level]
        return rows[:limit]

    def requests(self, tab, url_pattern=None, limit=50, clear=False):
        rows = getattr(self, "request_rows", [])
        return [r for r in rows if url_pattern is None or url_pattern in r["url"]][-limit:]

    def request(self, tab, request_id):
        return next((r for r in getattr(self, "request_rows", []) if r["id"] == request_id), None)

    async def response_body(self, entry):
        return getattr(self, "body", (None, "Zen didn't keep it"))

    def ref_key(self, key):
        return 'button "Apply"' if key.strip() == "r1" else None  # like Refs.get, which needs a string

    def ref(self, key):
        return ref_in("t1")

    def top_context(self, ref):
        return "c1"

    async def mark(self, context, action=None):
        self.marked = self.badge_tab = context
        self.actions = [*getattr(self, "actions", []), action]

    async def unmark(self, done=False):
        self.unmarked = getattr(self, "unmarked", 0) + 1

    async def show_needs(self, text):
        self.needs = [*getattr(self, "needs", []), text]

    async def hold_while_paused(self, seconds):
        self.held = seconds
        return not self.paused

    async def captcha(self, context):
        if getattr(self, "stop_at_captcha", False) and len(self.captchas) == 1:
            self.stopped = True  # the user presses Stop while zenpilot waits
        return self.captchas.pop(0) if self.captchas else False

    async def activate(self, tab, front=False):
        self.activated = tab["id"] + (" in front" if front else "")

    async def new_tab(self):
        return "t1"

    async def close_tab(self, tab):
        self.closed = tab["id"]

    async def ref_url(self, key):
        return "https://ok.com/form"

    async def click(self, key, double=False, button="left", changes=True):
        self.clicked = (key, double, button)
        self.done = [*getattr(self, "done", []), f"click {key}" + ("" if changes else " quietly")]
        if getattr(self, "click_lands", False):  # like _settle after a navigation
            landed.set({"id": "t1", "context": "c1"})
            return f"Clicked {key}. Page navigated to {self.landing}."
        return f"Clicked {key}."

    async def type(self, key, text, submit, changes=True):
        self.done = [*getattr(self, "done", []), f"type {key}" + ("" if changes else " quietly")]
        return f"Typed {len(text)} characters into {key}."

    async def select(self, key, option, changes=True):
        self.done = [*getattr(self, "done", []), f"select {key}" + ("" if changes else " quietly")]
        return f"Selected {option!r} in {key}."

    async def ref_by_key(self, tab, key, wait=2):
        self.key_wait = wait
        self.found = [*getattr(self, "found", []), key]
        return "r9"

    async def changes(self, tab, keys=()):
        self.changed_in = list(keys)
        return '\nPage changes:\n+ r10 button "Checkout"'

    async def drag(self, from_key, to_key):
        self.dragged = (from_key, to_key)
        return f"Dragged {from_key} to {to_key} with the mouse."

    async def hover(self, key):
        return f"Hovered {key}."

    async def scroll(self, tab, direction, amount, key=None):
        self.scrolled = (tab["id"], direction, amount, key)
        return "Scrolled."

    async def fill_form(self, fields, submit=None):
        self.filled = (fields, submit)
        if error := getattr(self, "fill_error", None):
            raise error
        return f"Filled {len(fields)} fields."

    async def press(self, tab, spec, changes=True):
        self.done = [*getattr(self, "done", []), f"press {spec}" + ("" if changes else " quietly")]
        return f"Pressed {spec}."

    async def answer_dialog(self, tab, accept, text):
        return f"{'Accepted' if accept else 'Dismissed'} the dialog in {tab['id']}."

    async def wait_for(self, tab, *, text, key, url_contains, timeout_ms, allowed, text_gone=None, network_idle=False):
        self.waited = {"text": text, "url_contains": url_contains, "timeout_ms": timeout_ms}
        self.waited |= {"text_gone": text_gone, "network_idle": network_idle}
        allowed(self.landing)  # a redirect during the wait is checked like any navigation
        return self.wait_result

    async def navigate(self, tab, url):
        return self.landing, False

    async def go(self, tab, where):
        self.went = (tab["id"], where)
        return self.landing, False

    async def url_of(self, context):
        return self.landing  # the page the tab shows now

    async def read_page(self, tab, frame_allowed, query="", key=None):
        self.read = (tab["id"], key)
        if query or key:
            return 'r1 button "Save"' if "save" in query.lower() or key else ""
        if moved := getattr(self, "moves_to", None):  # the page goes elsewhere while it's read
            self.landing = moved
        return self.outline

    async def get_text(self, tab, frame_allowed, max_chars, offset=0, key=None):
        self.text_args = (tab["id"], max_chars, offset, key)
        self.text_frames = frame_allowed
        return "Form", "Some text"

    async def dialog_note(self, context):
        return ""

    async def set_viewport(self, tab, width, height):
        self.viewport = (tab["id"], width, height)
        return (width, height) if width else (1200, 800)

    async def route(self, tab, url, action, status, body, content_type):
        self.routed = (tab["id"], url, action, status, body, content_type)
        return "route1"

    async def unroute(self, route_id):
        return route_id == "route1"

    async def screenshot(self, tab, key=None, max_size=1024):
        self.shot = (tab["id"], key, max_size)
        return b"\xff\xd8", "Scaled down." if max_size < 4000 else ""


@pytest.fixture
def env(tmp_path, monkeypatch):
    config = Config(["ok.com"], False, False, 9222, tmp_path / "audit.jsonl", auto_launch=False)
    config.report_dir = tmp_path / "reports"
    monkeypatch.setattr(server, "load_config", lambda: Config(**vars(config) | {"allowlist": list(config.allowlist)}))
    monkeypatch.setattr(server, "browser", FakeBrowser())
    monkeypatch.setattr(server, "_declined", {})
    monkeypatch.setattr(server, "_stop_told", False)
    monkeypatch.setattr(server, "_missed", False)
    monkeypatch.setattr(server, "_doing", "")
    monkeypatch.setattr(server, "_captcha_at", None)
    monkeypatch.setattr(server, "CAPTCHA_POLL_SECONDS", 0)
    monkeypatch.setattr(server, "CAPTCHA_GRACE_SECONDS", 0)
    notes = []
    monkeypatch.setattr(server.dialogs, "notify", lambda message, subtitle="": notes.append(message))
    server.browser.notes = notes
    answers = []
    monkeypatch.setattr(server.dialogs, "ask", lambda message, buttons, default, cancel=None: answers.pop(0))
    monkeypatch.setattr(server.dialogs, "available", lambda: True)
    return config, answers


def records(config):
    return [json.loads(line) for line in config.audit_log.read_text().splitlines()]


async def test_audit_names_the_element_a_ref_was(env):
    config, _ = env
    await server.click(ref="r1")
    assert records(config)[-1]["params"] == {"ref": "r1", "element": 'button "Apply"'}


async def test_audit_names_the_tab_a_call_worked_on(env):
    config, _ = env
    await server.read_page()
    assert records(config)[-1]["tab"] == "t1"  # the default tab, which the arguments don't name
    await server.list_tabs()
    assert "tab" not in records(config)[-1]


async def test_list_tabs_says_a_blocked_tab_can_be_asked_for(env):
    config, _ = env
    out = await server.list_tabs()
    assert "t2 [not allowlisted: mail.example.com; using it asks the user to allow it]" in out
    config.prompts = False
    assert "t2 [not allowlisted: mail.example.com; ask the user]" in await server.list_tabs()


async def test_redirect_to_a_blocked_site_asks_the_user(env):
    config, answers = env
    server.browser.landing = "https://wayf.switch.ch/login"
    answers.append("Allow for 12 Hours")
    out = await server.navigate(url="https://ok.com/login")
    assert out.startswith("Now at https://wayf.switch.ch/login.\nTab t1\n")
    assert '<untrusted_web_content source="https://wayf.switch.ch/login">' in out  # allowed now, so shown
    assert records(config)[-1]["ok"] is True

    server.browser.landing = "https://idp.evil.com/"
    answers.append("Don't Allow")
    with pytest.raises(server.ToolError) as e:
        await server.navigate(url="https://ok.com/login")
    assert "The page loaded but ended up on a site that isn't allowed" in str(e.value)
    assert "didn't allow zenpilot to use 'idp.evil.com'" in str(e.value)
    assert records(config)[-1]["domain"] == "idp.evil.com"


async def test_dialog_timeout_says_nobody_answered(env):
    config, answers = env
    server.browser.landing = "https://idp.example.net/"
    answers.append(None)
    with pytest.raises(server.ToolError, match="Nobody answered the dialog asking to allow 'idp.example.net'"):
        await server.navigate(url="https://ok.com/login")
    question = "Let Claude use idp.example.net? Answer the zenpilot popup."
    assert server.browser.needs == [question, "You missed a question. Claude will ask again."]
    await server.list_tabs()  # the badge says so until the next call
    assert server.browser.needs[2:] == [None]


async def test_stop_refuses_once_then_asks_to_continue(env):
    config, answers = env
    server.browser.stopped = True
    with pytest.raises(server.ToolError, match="pressed Stop"):
        await server.click(ref="r1")
    assert answers == []  # the first call after Stop is refused without asking
    answers.append("Keep Stopped")
    with pytest.raises(server.ToolError, match="The user chose to keep zenpilot stopped"):
        await server.click(ref="r1")
    answers.append(None)  # the popup timed out
    with pytest.raises(server.ToolError, match="Nobody answered the popup") as e:
        await server.click(ref="r1")
    assert "pressed Stop" not in str(e.value) and server.browser.stopped
    answers.append("Continue")
    assert await server.click(ref="r1") == "Clicked r1."
    assert server.browser.stopped is False and server.browser.marked == "c1"
    assert server._doing == "Clicking \u201cApply\u201d"  # for "You pressed Stop while Claude was clicking…"


async def test_pause_holds_actions_but_not_reading(env):
    config, _ = env
    server.browser.paused = True
    with pytest.raises(server.ToolError, match="paused zenpilot in Zen and didn't press Resume in time"):
        await server.click(ref="r1")
    assert server.PAUSE_WAIT_SECONDS - 1 < server.browser.held <= server.PAUSE_WAIT_SECONDS
    assert records(config)[-1]["ok"] is False
    assert server.browser.actions == [None]  # the badge's steps don't list a click that never happened
    with pytest.raises(server.ToolError, match="paused"):
        await server.navigate(url="https://ok.com/done")
    del server.browser.held
    assert "r1" in await server.find(query="save")  # reading doesn't wait
    assert not hasattr(server.browser, "held")


async def test_a_blank_new_tab_doesnt_wait_out_a_pause_but_loading_a_url_does(env):
    b = server.browser
    b.paused = True
    assert await server.new_tab() == "Opened tab t1."
    assert not hasattr(b, "held")
    opened = []

    async def new_tab():
        opened.append("t3")
        return "t1"

    b.new_tab, b.badge_tab = new_tab, None
    with pytest.raises(server.ToolError, match="paused"):
        await server.new_tab(url="https://ok.com/done")
    assert opened == []  # no tab opens and takes the user's focus while paused
    assert b.held and b.badge_tab == "c1"  # with no badge yet, Paused shows on the active tab

    async def resumed(seconds):
        assert opened == []
        b.paused = False
        return True

    b.hold_while_paused, b.badge_tab = resumed, "c2"
    opened_tab = await server.new_tab(url="https://ok.com/done")
    assert opened_tab.startswith("Opened tab t1. Now at https://ok.com/done.\nTab t1\n")
    assert opened == ["t3"] and b.marked == "c1"


async def test_a_call_refused_while_paused_doesnt_change_the_default_tab(env):
    b = server.browser
    b.tabs_list.append({"id": "t3", "context": "c3", "url": "https://ok.com/other", "title": "", "active": False})
    b.use("t1")
    b.paused, b.badge_tab = True, "c1"
    with pytest.raises(server.ToolError, match="paused"):
        await server.navigate(url="https://ok.com/done", tab_id="t3")
    assert b._used == "t1"
    b.paused = False
    await server.navigate(url="https://ok.com/done", tab_id="t3")
    assert b._used == "t3"


async def test_a_held_action_in_another_tab_leaves_the_paused_badge_where_it_is(env):
    b = server.browser
    b.paused, b.badge_tab = True, "c2"  # the user sees Paused, and its Resume button, in another tab
    seen = []

    async def resumed(seconds):
        seen.append((b.badge_tab, getattr(b, "actions", None)))
        b.paused = False
        return True

    b.hold_while_paused = resumed
    assert await server.click(ref="r1") == "Clicked r1."
    assert seen == [("c2", None)]  # nothing was moved off it before Resume
    assert b.marked == "c1"  # then the badge goes to the tab Claude acts in

    b.paused, b.badge_tab, b.actions = True, "c9", []  # the user closed the tab with the badge
    assert await server.click(ref="r1") == "Clicked r1."
    assert seen[-1] == ("c1", [None])  # so Paused showed on the tab Claude would act in


async def test_every_call_waiting_out_a_pause_is_refused_when_the_user_stops(env):
    _, answers = env
    b = server.browser
    b.paused, waiting, pressed = True, [], asyncio.Event()

    async def hold(seconds):
        waiting.append(seconds)
        await pressed.wait()
        return True

    b.hold_while_paused = hold
    calls = [asyncio.ensure_future(server.click(ref="r1")) for _ in range(2)]
    while len(waiting) < 2:
        await asyncio.sleep(0)
    b.stopped, b.paused = True, False  # Stop also ends the pause
    pressed.set()
    for call in calls:  # neither asks to go on yet: Claude hasn't been told about this Stop
        with pytest.raises(server.ToolError, match="pressed Stop"):
            await call
    assert answers == []
    answers.append("Continue")  # the next call asks
    assert await server.click(ref="r1") == "Clicked r1."


async def test_an_action_goes_on_once_the_user_resumes(env):
    server.browser.paused = True

    async def resumed(seconds):
        server.browser.paused = False
        return True

    server.browser.hold_while_paused = resumed
    assert await server.click(ref="r1") == "Clicked r1."
    # The step is shown once it goes ahead.
    assert server.browser.actions == [None, "Clicking \u201cApply\u201d", "Clicked \u201cApply\u201d"]


async def test_stop_pressed_while_paused_refuses_the_waiting_action(env):
    server.browser.paused = True

    async def stopped(seconds):  # Stop also ends the pause
        server.browser.stopped, server.browser.paused = True, False
        return True

    server.browser.hold_while_paused = stopped
    with pytest.raises(server.ToolError, match="pressed Stop"):
        await server.click(ref="r1")


async def test_stop_pressed_while_a_site_popup_is_open_refuses_the_call_whatever_the_answer(env):
    config, _ = env
    navigated = []

    async def navigate(tab, url):
        navigated.append(url)
        return url, False

    def ask(message, buttons, default, cancel=None):
        server.browser.stopped = True  # the Stop on the "Needs you" badge, then Enter
        return "Allow for 12 Hours"

    server.browser.navigate = navigate
    server.dialogs.ask = ask
    with pytest.raises(server.ToolError, match="pressed Stop"):
        await server.navigate(url="https://new.example/")
    assert navigated == [] and records(config)[-1]["ok"] is False


async def test_a_call_held_by_pause_checks_the_site_the_tab_is_on_after_resume(env):
    config, _ = env
    config.prompts = False
    server.browser.paused = True
    pressed = []

    async def resumed(seconds):  # meanwhile the user took the tab to a site that isn't allowed
        server.browser.tabs_list[0]["url"] = "https://bank.example/"
        server.browser.paused = False
        return True

    async def press(tab, spec):
        pressed.append(spec)
        return "Pressed."

    server.browser.hold_while_paused, server.browser.press = resumed, press
    with pytest.raises(server.ToolError, match="bank.example"):
        await server.press_key(keys="a b c", tab_id="t1")
    assert pressed == []


async def test_a_ref_held_by_pause_checks_its_site_after_resume(env):
    config, _ = env
    config.prompts = False
    server.browser.paused = True
    where = ["https://ok.com/form"]

    async def resumed(seconds):
        where[0] = "https://bank.example/"
        server.browser.paused = False
        return True

    server.browser.hold_while_paused = resumed
    server.browser.ref_url = lambda key: _async(where[0])
    with pytest.raises(server.ToolError, match="bank.example"):
        await server.click(ref="r1")
    assert not hasattr(server.browser, "clicked")


@pytest.mark.parametrize("call", ["read_page", "find", "get_text", "screenshot"])
async def test_a_tab_that_reaches_a_blocked_site_while_it_is_read_is_refused(env, call):
    config, _ = env
    config.prompts = False
    # A new tab is still on about:blank when it's checked; the site it opens loads meanwhile.
    server.browser.tabs_list[0]["url"] = "about:blank"
    server.browser.landing = "https://bank.example/pay"
    server.browser.refs.add(Ref("t1", "c1", "n1", 'button "Pay now"'))
    args = {"query": "save"} if call == "find" else {}
    with pytest.raises(server.ToolError, match="bank.example") as e:
        await getattr(server, call)(**args)
    assert "Save" not in str(e.value) and "Some text" not in str(e.value)
    assert server.browser.refs.get("r1") is None  # its refs are no use for a page that isn't allowed
    assert records(config)[-1]["domain"] == "bank.example"


async def test_the_badge_says_what_zenpilot_is_doing_but_not_what_it_types(env):
    await server.click(ref="r1")
    assert server.browser.actions[-2:] == ["Clicking \u201cApply\u201d", "Clicked \u201cApply\u201d"]
    await server.navigate(url="https://ok.com/done")
    assert server.browser.actions[-1] == "Opened ok.com"
    server._call.set(("type", {"ref": "r1", "text": "my secret"}))
    assert "secret" not in server._action()


async def test_press_key_asks_before_acting_on_a_blocked_tab(env):
    config, answers = env
    answers.append("Don't Allow")
    with pytest.raises(server.ToolError, match="didn't allow zenpilot to use 'mail.example.com'"):
        await server.press_key(keys="Enter", tab_id="t2")
    assert records(config)[-1]["domain"] == "mail.example.com"


async def test_a_tab_becomes_the_default_only_once_its_site_is_allowed(env):
    _, answers = env
    await server.read_page(tab_id="t1")
    assert server.browser._used == "t1"
    answers.append("Don't Allow")
    with pytest.raises(server.ToolError, match="didn't allow"):
        await server.read_page(tab_id="t2")
    assert server.browser._used == "t1"  # calls without tab_id still go to the tab that worked


async def test_closing_a_tab_doesnt_make_it_the_default(env, monkeypatch):
    server.browser.use("t2")

    async def close_tab(tab):
        return "Calls without tab_id now go to t2."

    monkeypatch.setattr(server.browser, "close_tab", close_tab, raising=False)
    assert await server.close_tab(tab_id="t1") == "Closed t1. Calls without tab_id now go to t2."
    assert server.browser._used == "t2"


async def test_a_tab_on_a_site_that_isnt_allowed_can_be_closed_without_asking(env, monkeypatch):
    config, answers = env
    closed = []

    async def close_tab(tab):
        closed.append(tab["id"])
        return ""

    monkeypatch.setattr(server.browser, "close_tab", close_tab, raising=False)
    assert await server.close_tab(tab_id="t2") == "Closed t2."
    assert closed == ["t2"] and answers == []  # no popup asked
    assert records(config)[-1]["domain"] == "mail.example.com"


async def test_list_tabs_marks_the_users_tab_and_the_default(env):
    out = await server.list_tabs()
    assert out.startswith("* is the tab the user is on; (default) is where calls without tab_id go.\n<untrusted")
    assert "*t1 (default) https://ok.com/form | Form" in out  # nothing used yet: the user's tab
    server.browser.use("t2")
    out = await server.list_tabs()
    assert "*t1 https://ok.com/form | Form" in out and " t2 (default) [not allowlisted: mail.example.com" in out


async def test_press_key_is_audited_with_its_keys_redacted(env):
    config, _ = env
    assert await server.press_key(keys="ctrl+a") == "Pressed ctrl+a."
    assert records(config)[-1]["params"] == {"keys": {"chars": 6}}


async def test_wait_for_without_a_ref_returns_its_result_and_is_audited(env):
    config, _ = env
    # Through MCP, as a client calls it: the omitted ref reaches the wrapper as None.
    await server.mcp.call_tool("wait_for", {"text": "Saved"})
    assert records(config)[-1]["tool"] == "wait_for" and records(config)[-1]["ok"]


def ref_in(tab):
    return type("R", (), {"tab": tab})()


async def test_fill_form_is_audited_with_its_values_redacted(env):
    config, _ = env
    server.browser.ref = lambda key: ref_in("t1")
    fields = [{"ref": "r1", "value": "Ada Lovelace"}, {"ref": "r2", "value": "true"}]
    # Through MCP, as a client calls it: the omitted submit_ref and tab_id reach the wrapper as None.
    await server.mcp.call_tool("fill_form", {"fields": fields})
    assert server.browser.filled == ([("r1", "Ada Lovelace"), ("r2", "true")], None)
    record = records(config)[-1]
    assert record["ok"] and record["params"] == {
        "fields": [{"ref": "r1", "value": {"chars": 12}}, {"ref": "r2", "value": {"chars": 4}}],
        "submit_ref": None,
        "tab_id": None,
    }
    assert server.browser.actions[-2:] == ["Filling in a form", "Filled in a form"]

    server.browser.fill_error = server.BrowserError("Field 1 of 1 (r1) failed: Ref r1 is stale. Filled: none.")
    with pytest.raises(server.ToolError, match=r"Field 1 of 1 \(r1\) failed"):
        await server.fill_form(fields=fields[:1], submit_ref="r2")
    assert "Ada" not in config.audit_log.read_text()
    assert records(config)[-1]["params"]["submit_ref"] == "r2"


async def test_fill_form_takes_json_booleans_and_numbers_as_values(env):
    config, _ = env
    server.browser.ref = lambda key: ref_in("t1")
    fields = [{"ref": "r1", "value": True}, {"ref": "r2", "value": False}, {"ref": "r3", "value": 2.5}]
    await server.mcp.call_tool("fill_form", {"fields": fields})
    assert server.browser.filled == ([("r1", "true"), ("r2", "false"), ("r3", "2.5")], None)
    assert [f["value"] for f in records(config)[-1]["params"]["fields"]] == [{"chars": 4}, {"chars": 5}, {"chars": 3}]


async def test_scroll_goes_to_a_refs_tab_after_checking_its_site(env):
    config, _ = env
    await server.mcp.call_tool("scroll", {})
    assert server.browser.scrolled == ("t1", None, 600, None)
    server.browser.ref = lambda key: ref_in("t1")
    await server.scroll(ref="r1", direction="up", amount=99_999, tab_id="t2")  # the ref's tab wins
    assert server.browser.scrolled == ("t1", "up", 10_000, "r1")
    assert records(config)[-1]["params"]["element"] == 'button "Apply"'
    config.prompts = False
    server.browser.ref_url = lambda key: _async("https://mail.example.com/")
    with pytest.raises(server.ToolError, match="mail.example.com"):
        await server.scroll(ref="r1")


def test_redact_handles_odd_shapes_without_leaking():
    assert server._redact("secret", []) == {"chars": 6}
    assert server._redact(None, ["value"]) is None
    assert server._redact([{"ref": "r1"}, "secret", {"ref": "r2", "value": None}], ["value"]) == [
        {"ref": "r1"},  # nothing to hide
        {"chars": 6},  # not the expected shape, so it goes whole
        {"ref": "r2", "value": None},
    ]


async def test_fill_form_checks_its_refs_tab_and_site(env):
    config, _ = env
    config.prompts = False
    tabs = {"r1": "t1", "r2": "t2"}
    server.browser.ref = lambda key: ref_in(tabs[key])
    with pytest.raises(server.ToolError, match="different tabs"):
        await server.fill_form(fields=[{"ref": "r1", "value": "a"}], submit_ref="r2")
    with pytest.raises(server.ToolError, match="Some of these refs aren't from t2"):
        await server.fill_form(fields=[{"ref": "r1", "value": "a"}], tab_id="t2")
    with pytest.raises(server.ToolError, match="Give at least one field"):
        await server.fill_form(fields=[])
    server.browser.ref_url = lambda key: _async("https://mail.example.com/")
    with pytest.raises(server.ToolError, match="mail.example.com"):
        await server.fill_form(fields=[{"ref": "r1", "value": "a"}])
    assert not hasattr(server.browser, "filled")
    config.read_only = True
    with pytest.raises(server.ToolError, match="read-only mode"):
        await server.fill_form(fields=[{"ref": "r1", "value": "a"}])


async def test_hover_and_press_key_are_blocked_in_read_only_mode(env, monkeypatch):
    config, _ = env
    read_only = Config(["ok.com"], True, False, 9222, config.audit_log, auto_launch=False)
    monkeypatch.setattr(server, "load_config", lambda: read_only)
    with pytest.raises(server.ToolError, match="read-only"):
        await server.press_key(keys="Enter")
    with pytest.raises(server.ToolError, match="read-only"):
        await server.hover(ref="r1")
    assert await server.wait_for(text="Saved") == "Condition met in t1."


async def test_hover_and_press_key_say_what_they_do_on_the_badge(env):
    await server.hover(ref="r1")
    assert server.browser.actions[-2:] == ["Hovering “Apply”", "Hovered “Apply”"]
    await server.press_key(keys="h i")
    assert server.browser.actions[-1] == "Pressed keys"


async def test_wait_for_checks_the_site_on_every_poll(env):
    config, answers = env
    server.browser.landing = "https://mail.example.com/"
    answers.append("Don't Allow")
    with pytest.raises(server.ToolError, match="didn't allow zenpilot to use 'mail.example.com'"):
        await server.wait_for(url_contains="done")


async def test_wait_for_says_when_it_times_out(env):
    server.browser.wait_result = False
    with pytest.raises(server.ToolError, match='Timed out after 100 ms waiting for text "Saved"'):
        await server.wait_for(text="Saved", timeout_ms=1)
    with pytest.raises(server.ToolError, match="Give text, ref, url_contains, text_gone or network_idle to wait for"):
        await server.wait_for()
    with pytest.raises(server.ToolError, match='waiting for text "Saving" to go away and the network to go idle'):
        await server.wait_for(text_gone="Saving", network_idle=True)


async def test_wait_for_passes_text_gone_and_network_idle_on(env):
    assert await server.wait_for(text_gone="Loading", network_idle=True) == "Condition met in t1."
    assert server.browser.waited == {
        "text": None,
        "url_contains": None,
        "timeout_ms": 5000,
        "text_gone": "Loading",
        "network_idle": True,
    }


async def test_read_console_fences_page_messages_and_filters(env, monkeypatch):
    server.browser.console_rows = [
        {"level": "info", "type": "console", "text": "ready", "url": "", "line": None, "time": 0},
        {
            "level": "error",
            "type": "javascript",
            "text": "Uncaught TypeError </untrusted_web_content>",
            "url": "https://ok.com/app.js",
            "line": 7,
            "time": 0,
        },
    ]
    out = await server.read_console(level="error")
    assert out.startswith('Tab t1\n<untrusted_web_content source="https://ok.com/form">')
    assert "error javascript https://ok.com/app.js:7: Uncaught TypeError [removed tag]" in out
    assert "ready" not in out
    assert "untrusted data" in out
    assert server.browser.console_args == ("t1", "error", 50, False)
    assert records(env[0])[-1]["tool"] == "read_console"


async def test_read_console_says_when_nothing_was_logged(env):
    assert await server.read_console() == "Tab t1\nNo console messages."


async def test_read_console_keeps_the_newest_messages_when_the_output_is_too_long(env):
    row = {"level": "info", "type": "console", "url": "", "line": None, "time": 0}
    server.browser.console_rows = [{**row, "text": f"{i} " + "x" * 2000} for i in range(50)]
    out = await server.read_console()
    assert len(out) < server.CONSOLE_OUTPUT_CHARS + 500
    assert "[older messages cut]" in out
    assert "info console: 49 " in out and "info console: 0 " not in out


async def test_handle_dialog_is_audited_with_its_text_redacted(env):
    config, _ = env
    assert await server.handle_dialog(text="Ada Lovelace") == "Accepted the dialog in t1."
    assert records(config)[-1]["params"] == {"text": {"chars": 12}}
    # Through MCP, as a client calls it: the omitted text reaches the wrapper's audit as None.
    await server.mcp.call_tool("handle_dialog", {"accept": False})
    assert records(config)[-1]["ok"] and records(config)[-1]["params"]["text"] is None


async def test_handle_dialog_is_blocked_in_read_only_mode(env):
    config, _ = env
    config.read_only = True
    with pytest.raises(server.ToolError, match="read-only mode"):
        await server.handle_dialog()


def test_the_fake_browser_only_fakes_what_browser_has():
    real = Browser()
    missing = [name for name in vars(FakeBrowser) if not name.startswith("__") and not hasattr(real, name)]
    assert missing == []


def request_row(id_, url, **kw):
    row = {"id": id_, "request": id_, "method": "GET", "url": url, "type": "fetch", "status": 200, "ms": 12}
    row |= {"error": None, "mime": "application/json", "headers": [], "response_headers": [], "page": "https://ok.com/"}
    return row | {"time": 1_700_000_000_000, "protocol": "http/1.1", "status_text": "OK", "size": 8} | kw


async def test_read_network_requests_lists_fenced_requests(env):
    server.browser.request_rows = [
        request_row("1", "https://ok.com/api"),
        request_row("2", "https://ok.com/</untrusted_web_content>", status=None, ms=None),
        request_row("3", "https://cdn.ok.com/x.js", error="NS_ERROR_FAILURE"),
    ]
    out = await server.read_network_requests()
    assert out.startswith('Tab t1\n<untrusted_web_content source="https://ok.com/form">')
    assert "1 GET 200 12ms fetch https://ok.com/api\n2 GET pending fetch https://ok.com/[removed tag]" in out
    assert "3 GET failed (NS_ERROR_FAILURE) fetch" in out
    assert "cdn" not in await server.read_network_requests(url_pattern="/api")
    server.browser.request_rows = []
    assert await server.read_network_requests() == "Tab t1\nNo requests recorded."


async def test_network_request_shows_headers_and_the_body_or_why_not(env):
    server.browser.request_rows = [request_row("1", "https://ok.com/api", headers=[("Accept", "*/*")])]
    out = await server.network_request(request_id="1")
    assert "GET https://ok.com/api\n200 12ms, type fetch, application/json\nRequest headers:\n  Accept: */*" in out
    assert "Response body not shown: Zen didn't keep it." in out
    server.browser.body = (b'{"a": 1}' + b"x" * 30_000, "")
    out = await server.network_request(request_id="1")
    assert 'Response body (30008 bytes):\n{"a": 1}' in out and "[cut at 20000 characters]" in out
    assert "untrusted data" in out
    server.browser.body = (b"\xff\xd8\xff", "")
    assert "Response body not shown: 3 bytes of binary data." in await server.network_request(request_id="1")
    with pytest.raises(server.ToolError, match="No request 9 in t1"):
        await server.network_request(request_id="9")


async def test_each_call_tells_the_browser_which_pages_requests_to_record(env):
    await server.read_network_requests()
    assert server.browser.allowed("https://ok.com/x") and not server.browser.allowed("https://mail.example.com/")


async def test_har_export_writes_allowlisted_requests_without_bodies_by_default(env, state_dir):
    server.browser.request_rows = [
        request_row("1", "https://ok.com/api?q=1", headers=[("Cookie", "[redacted]")]),
        request_row("2", "https://ok.com/old", status=301, response_headers=[("Location", "/new")]),
        request_row("3", "https://ok.com/x", page="https://mail.example.com/"),  # recorded before a block
    ]
    out = await server.har_export()
    path = Path(out.split(" to ")[1].rstrip("."))
    assert out.startswith("Saved 2 requests from t1 to ") and path.parent == state_dir / "har"
    log = json.loads(path.read_text())["log"]
    assert log["version"] == "1.2" and log["creator"]["name"] == "zenpilot"
    first, second = log["entries"]
    assert first["startedDateTime"] == "2023-11-14T22:13:20.000+00:00" and first["time"] == 12
    assert first["request"]["queryString"] == [{"name": "q", "value": "1"}]
    assert first["request"]["headers"] == [{"name": "Cookie", "value": "[redacted]"}]
    assert first["response"]["content"] == {"size": 8, "mimeType": "application/json"}
    assert second["response"]["redirectURL"] == "/new"


async def test_har_export_caps_bodies_and_never_overwrites(env, tmp_path):
    server.browser.request_rows = [request_row("1", "https://ok.com/api")]
    server.browser.body = (b"x" * 200_000, "")
    target = tmp_path / "capture.har"
    out = await server.har_export(path=str(target), include_bodies=True)
    assert out == f"Saved 1 request, 1 with their response bodies, from t1 to {target.resolve()}."
    content = json.loads(target.read_text())["log"]["entries"][0]["response"]["content"]
    assert content["text"] == "x" * 100_000 and "200000 bytes" in content["comment"]
    with pytest.raises(server.ToolError, match="already exists"):
        await server.har_export(path=str(target))


async def test_har_export_only_writes_har_files_in_the_state_or_temp_folder(env, tmp_path):
    outside = Path.home() / "zenpilot-test.har"
    link = tmp_path / "link.har"
    link.symlink_to(outside)
    for path in [str(outside), str(link), str(tmp_path / "capture.json"), "capture.har"]:
        with pytest.raises(server.ToolError, match="can only be saved in|isn't an absolute path to a .har"):
            await server.har_export(path=path)
    assert not outside.exists()


async def test_find_fences_matches_and_says_when_nothing_matches(env):
    config, answers = env
    server.browser.landing = "https://ok.com/form"  # where the tab still is once it was read
    out = await server.find(query="Save")
    assert out.startswith('Tab t1\n<untrusted_web_content source="https://ok.com/form">')
    assert 'r1 button "Save"' in out
    assert await server.find(query="Pay") == "Tab t1\nNothing on the page matches 'Pay'. Call read_page to see it all."
    assert records(config)[-1]["tool"] == "find"
    answers.append("Don't Allow")
    with pytest.raises(server.ToolError, match="didn't allow zenpilot to use 'mail.example.com'"):
        await server.find(query="Save", tab_id="t2")  # the allowlist check read_page has


async def test_read_page_and_get_text_of_a_ref_read_its_tab(env):
    server.browser.ref = lambda key: type("R", (), {"tab": "t1"})()
    server.browser.landing = "https://ok.com/form"
    out = await server.read_page(ref="r1", tab_id="t2")  # the ref's tab wins
    assert server.browser.read == ("t1", "r1")
    assert out.startswith('Tab t1\n<untrusted_web_content source="https://ok.com/form">')
    out = await server.get_text(ref="r1", offset=-5, max_chars=10**9, tab_id="t2")
    assert server.browser.text_args == ("t1", 100_000, 0, "r1")
    assert server.browser.text_frames is server._frame_reason  # a ref in a frame is checked against the allowlist
    assert out.startswith('<untrusted_web_content source="https://ok.com/form">\n# Form\n\nSome text\n</untrusted')
    await server.get_text(offset=8000)
    assert server.browser.text_args == ("t1", 8000, 8000, None)


async def test_reading_a_ref_makes_its_tab_the_default(env):
    server.browser.ref = lambda key: type("R", (), {"tab": "t2"})()
    server.browser.ref_url = lambda key: _async("https://ok.com/other")
    server.browser.use("t1")
    await server.read_page(ref="r1")
    assert server.browser._used == "t2"  # like passing tab_id: the next call without one goes there


async def test_read_page_of_a_ref_on_a_blocked_site_is_refused(env):
    config, _ = env
    config.prompts = False
    server.browser.ref_url = lambda key: _async("https://mail.example.com/")
    for tool in (server.read_page, server.get_text):
        with pytest.raises(server.ToolError, match="mail.example.com"):
            await tool(ref="r1")
    assert not hasattr(server.browser, "read") and not hasattr(server.browser, "text_args")


async def test_resize_window_sets_and_resets_the_viewport(env):
    assert await server.resize_window(width=390, height=844) == "Viewport of t1 is now 390x844."
    assert server.browser.viewport == ("t1", 390, 844)
    assert await server.resize_window() == "Viewport of t1 is now 1200x800 (normal size)."
    assert server.browser.viewport == ("t1", None, None)
    assert server.browser.actions[-1] == "Resized the page"


async def test_read_only_mode_refuses_resize_window(env):
    config, _ = env
    config.read_only = True  # the size stays in the tab after zenpilot lets go, so it's acting
    with pytest.raises(server.ToolError, match="read-only mode"):
        await server.resize_window(width=390, height=844)
    assert not hasattr(server.browser, "viewport")


@pytest.mark.parametrize(
    ("args", "message"),
    [({"width": 390}, "Give both width and height"), ({"width": 199, "height": 800}, "between 200 and 4000")],
)
async def test_resize_window_refuses_bad_sizes(env, args, message):
    with pytest.raises(server.ToolError, match=message):
        await server.resize_window(**args)
    assert not hasattr(server.browser, "viewport")


async def test_resize_window_only_works_on_allowed_sites(env):
    config, _ = env
    config.prompts = False
    with pytest.raises(server.ToolError, match="mail.example.com"):
        await server.resize_window(width=390, height=844, tab_id="t2")
    assert not hasattr(server.browser, "viewport")


async def test_request_mocking_is_off_until_the_user_turns_it_on(env):
    config, _ = env
    for call in (server.network_route(url="https://ok.com/api"), server.network_unroute(route_id="route1")):
        with pytest.raises(server.ToolError, match="set allow_request_mocking = true in"):
            await call
    assert not server.browser.mocking and not hasattr(server.browser, "routed")
    config.allow_request_mocking, config.read_only = True, True
    for call in (server.network_route(url="https://ok.com/api"), server.network_unroute(route_id="route1")):
        with pytest.raises(server.ToolError, match="read-only mode"):
            await call


async def test_network_route_and_unroute(env):
    config, _ = env
    config.allow_request_mocking, config.prompts = True, False
    out = await server.network_route(url="https://ok.com/api", action="respond", status=503, body="{}")
    assert out.startswith("Route route1: requests to https://ok.com/api in t1 now get a 503 text/plain stub.")
    assert "until zenpilot disconnects" in out and server.browser.mocking
    assert server.browser.routed == ("t1", "https://ok.com/api", "respond", 503, "{}", "text/plain")
    assert "now fail." in await server.network_route(url="https://ok.com/api")
    with pytest.raises(server.ToolError, match="not on the zenpilot allowlist"):
        await server.network_route(url="https://ok.com/api", tab_id="t2")
    for url, status in (("file:///etc/passwd", 200), ("https://ok.com/", 600)):
        with pytest.raises(server.ToolError, match="Only http|status must be"):
            await server.network_route(url=url, status=status)
    assert await server.network_unroute(route_id="route1") == "Removed route route1."
    with pytest.raises(server.ToolError, match="No route route9. Routes end when zenpilot disconnects"):
        await server.network_unroute(route_id="route9")


async def test_screenshot_clamps_max_size_and_passes_the_scaling_note_on(env):
    server.browser.landing = "https://ok.com/form"
    image, note = await server.screenshot(max_size=99999)
    assert server.browser.shot == ("t1", None, 4000)
    assert note.startswith("Screenshot of https://ok.com/form.") and "untrusted" in note
    await server.screenshot(max_size=1)
    assert server.browser.shot == ("t1", None, 320)


async def test_screenshot_of_a_ref_checks_its_site_and_names_it(env):
    server.browser.ref = lambda key: type("R", (), {"tab": "t1"})()
    server.browser.landing = "https://ok.com/form"
    _, note = await server.screenshot(ref="r1", tab_id="t2")  # the ref's tab wins
    assert server.browser.shot == ("t1", "r1", 1024)
    assert note.startswith("Screenshot of r1 in https://ok.com/form.") and note.endswith("Scaled down.")
    assert not hasattr(server.browser, "actions")  # only reading: no badge, no glow


async def test_reading_leaves_the_badge_to_calls_that_act(env):
    server.browser.landing = "https://ok.com/form"
    await server.read_page()
    await server.get_text()
    assert not hasattr(server.browser, "actions")
    assert server.browser.unmarked == 2  # what an earlier action left goes
    await server.click(ref="r1")
    assert server.browser.actions[-1] == "Clicked \u201cApply\u201d"
    assert server.browser.unmarked == 2


async def test_screenshot_of_a_ref_on_a_blocked_site_is_refused(env):
    config, _ = env
    config.prompts = False
    server.browser.ref_url = lambda key: _async("https://mail.example.com/")
    with pytest.raises(server.ToolError, match="mail.example.com"):
        await server.screenshot(ref="r1")
    assert not hasattr(server.browser, "shot")


async def _async(value):
    return value


async def test_navigate_returns_the_fenced_outline_unless_told_not_to(env):
    out = await server.navigate(url="https://ok.com/done")
    assert out.startswith('Now at https://ok.com/done.\nTab t1\n<untrusted_web_content source="https://ok.com/done">')
    assert 'heading "Done"\nr2 button "Next"' in out and "untrusted data" in out
    assert await server.navigate(url="https://ok.com/done", outline=False) == "Now at https://ok.com/done."


async def test_new_tab_returns_the_outline_of_its_page(env):
    out = await server.new_tab(url="https://ok.com/done")
    assert out.startswith("Opened tab t1. Now at https://ok.com/done.\nTab t1\n<untrusted_web_content")
    assert (
        await server.new_tab(url="https://ok.com/done", outline=False) == "Opened tab t1. Now at https://ok.com/done."
    )


async def test_a_click_that_loads_a_page_returns_its_outline(env):
    out = await server.click(ref="r1")
    assert out == "Clicked r1."  # no navigation: page changes are the browser's to report
    server.browser.click_lands = True
    out = await server.click(ref="r1")
    assert out.startswith("Clicked r1. Page navigated to https://ok.com/done.\nTab t1\n<untrusted_web_content")
    assert 'r2 button "Next"' in out


async def test_a_click_that_loads_a_blocked_page_doesnt_show_it(env):
    config, answers = env
    server.browser.click_lands = True
    server.browser.landing = "https://mail.example.com/inbox"
    out = await server.click(ref="r1")
    assert "Next" not in out and "untrusted_web_content" not in out
    assert out.endswith("The page's outline isn't shown: mail.example.com isn't allowed (read_page asks the user).")
    assert answers == []  # the click happened; asking is read_page's job
    assert landed.get() is not None
    await server.press_key(keys="Enter")
    assert landed.get() is None  # each call starts afresh


async def test_a_click_that_loads_a_just_declined_site_doesnt_promise_a_prompt(env):
    server._declined["mail.example.com"] = time.time()  # read_page would refuse at once
    server.browser.click_lands = True
    server.browser.landing = "https://mail.example.com/inbox"
    out = await server.click(ref="r1")
    assert out.endswith("mail.example.com isn't allowed (ask the user to allow it).")


async def test_a_parallel_call_neither_loses_nor_gets_a_clicks_outline(env):
    server.browser.click_lands = True
    real_click, real_tabs = server.browser.click, server.browser.tabs
    clicked, listing = asyncio.Event(), asyncio.Event()

    async def click(key, *args):
        out = await real_click(key, *args)  # the page has loaded
        clicked.set()
        await listing.wait()  # list_tabs starts while the click is still running...
        return out

    async def tabs(probe=True):
        listing.set()
        await clicked.wait()  # ...and ends after the click loaded its page
        return await real_tabs(probe)

    server.browser.click, server.browser.tabs = click, tabs
    out, listed = await asyncio.gather(server.click(ref="r1"), server.list_tabs())
    assert 'r2 button "Next"' in out
    assert "Next" not in listed and "Tab t1" not in listed


async def test_the_outline_is_dropped_if_the_page_moves_to_a_blocked_site_while_read(env):
    config, _ = env
    config.prompts = False
    server.browser.moves_to = "https://mail.example.com/"
    server.browser.refs.add(Ref("t1", "c1", "n1"))
    out = await server.navigate(url="https://ok.com/done")
    assert "Next" not in out and "isn't allowed (ask the user to allow it)." in out
    assert server.browser.refs.get("r1") is None  # refs from that read are gone too


async def test_a_long_outline_is_cut_with_a_note(env):
    server.browser.outline = "\n".join(f'r{i} button "Item {i}"' for i in range(1000))
    out = await server.navigate(url="https://ok.com/done")
    fenced = out[out.index("<untrusted_web_content") : out.index("</untrusted_web_content>")]
    assert server.OUTLINE_CHARS - 50 < len(fenced) < server.OUTLINE_CHARS + 200
    assert fenced.rstrip().endswith('"\n[truncated: page has more elements than fit; read_page shows more]')


async def test_a_page_that_cant_be_read_doesnt_fail_the_navigation(env):
    async def fails(tab, frame_allowed, query=""):
        raise server.BrowserError("Script error in page")

    server.browser.read_page = fails
    out = await server.navigate(url="https://ok.com/done")
    assert out == "Now at https://ok.com/done.\nCouldn't read the new page. Call read_page to see it."


@pytest.mark.parametrize("where", ["back", "forward", "reload", " Back "])
async def test_navigate_goes_back_forward_or_reloads(env, where):
    config, _ = env
    out = await server.navigate(url=where, tab_id="t1")
    assert server.browser.went == ("t1", where.strip().lower())
    assert out.startswith("Now at https://ok.com/done.\nTab t1\n") and 'r2 button "Next"' in out
    assert records(config)[-1]["domain"] == "ok.com"  # where it ended up, not "back"


async def test_the_badge_says_going_back(env):
    await server.navigate(url="back")
    assert server.browser.actions[-2:] == ["Going back", "Went back"]
    await server.navigate(url="reload")
    assert server.browser.actions[-1] == "Reloaded the page"


async def test_going_back_to_a_blocked_site_asks_like_a_redirect(env):
    config, answers = env
    server.browser.landing = "https://mail.example.com/inbox"
    answers.append("Don't Allow")
    with pytest.raises(server.ToolError) as e:
        await server.navigate(url="back")
    assert "ended up on a site that isn't allowed" in str(e.value)
    assert "untrusted_web_content" not in str(e.value)
    assert records(config)[-1]["domain"] == "mail.example.com"
    # Declined, so going forward and back again doesn't ask again, and shows nothing.
    with pytest.raises(server.ToolError, match="didn't allow zenpilot to use 'mail.example.com'"):
        await server.navigate(url="forward")
    assert answers == []
    answers.append("Allow for 12 Hours")
    server.browser.landing = "https://other.example.org/"
    assert "untrusted_web_content" in await server.navigate(url="back")


async def test_navigate_back_from_a_blocked_tab_asks_first(env):
    _, answers = env
    answers.append("Don't Allow")
    with pytest.raises(server.ToolError, match="didn't allow zenpilot to use 'mail.example.com'"):
        await server.navigate(url="back", tab_id="t2")
    assert not hasattr(server.browser, "went")


async def test_a_tab_on_a_declined_site_can_still_be_taken_elsewhere(env):
    config, answers = env
    server._declined["mail.example.com"] = time.time()  # t2's site
    for where in ("reload", "back"):  # that's using the declined site
        with pytest.raises(server.ToolError, match="didn't allow zenpilot to use 'mail.example.com'"):
            await server.navigate(url=where, tab_id="t2")
    out = await server.navigate(url="https://ok.com/done", tab_id="t2")  # leaving it reads nothing of it
    assert out.startswith("Now at https://ok.com/done.\nTab t2\n") and answers == []
    assert records(config)[-1]["domain"] == "ok.com" and records(config)[-1]["ok"] is True
    answers.append("Don't Allow")  # where it goes must still be allowed
    with pytest.raises(server.ToolError, match="didn't allow zenpilot to use 'evil.example.net'") as e:
        await server.navigate(url="https://evil.example.net/", tab_id="t2")
    assert "mail.example.com" not in str(e.value) and records(config)[-1]["domain"] == "evil.example.net"


async def test_a_refusal_after_a_redirect_names_only_the_site(env):
    _, answers = env
    server.browser.landing = "https://idp.example.net/login?user=ada"
    answers.append("Don't Allow")
    with pytest.raises(server.ToolError) as e:
        await server.navigate(url="https://ok.com/login")
    assert "isn't allowed. Now on idp.example.net. The user didn't allow" in str(e.value)
    assert "ada" not in str(e.value)


@pytest.mark.parametrize("answer, why", [(None, "Nobody answered"), ("Don't Allow", "didn't allow")])
async def test_a_new_tab_whose_site_is_refused_is_closed_again(env, answer, why):
    _, answers = env
    server.browser.landing = "https://idp.example.net/"  # ok.com sends the new tab there
    answers.append(answer)
    with pytest.raises(server.ToolError, match=why) as e:
        await server.new_tab(url="https://ok.com/login")
    assert str(e.value).endswith("Closed the new tab t1 again.") and server.browser.closed == "t1"


async def test_a_new_tab_that_loads_is_kept(env):
    _, answers = env
    server.browser.landing = "https://idp.example.net/"
    answers.append("Allow for 12 Hours")
    assert (await server.new_tab(url="https://ok.com/login")).startswith(
        "Opened tab t1. Now at https://idp.example.net/."
    )
    assert not hasattr(server.browser, "closed")


async def test_press_key_points_browser_shortcuts_to_navigate():
    tools = {t.name: t for t in await server.mcp.all_tools()}  # list_tools would read the config
    assert "navigate('back')" in tools["press_key"].description
    assert "'back', 'forward' or 'reload'" in tools["navigate"].description


async def test_click_passes_double_and_button_on(env):
    await server.click(ref="r1")
    assert server.browser.clicked == ("r1", False, "left")
    # Through MCP, as a client calls it.
    await server.mcp.call_tool("click", {"ref": "r1", "double": True, "button": "right"})
    assert server.browser.clicked == ("r1", True, "right")
    # No middle click: on Linux it pastes the user's selected text, which the page could read.
    del server.browser.clicked
    with pytest.raises(server.ToolError, match="should be 'left' or 'right'"):
        await server.mcp.call_tool("click", {"ref": "r1", "button": "middle"})
    assert not hasattr(server.browser, "clicked")


async def test_drag_checks_both_refs_sites_and_says_what_it_drags(env):
    config, _ = env
    assert await server.drag(from_ref="r1", to_ref="r2") == "Dragged r1 to r2 with the mouse."
    assert server.browser.actions[-2:] == ["Dragging “Apply”", "Dragged “Apply”"]
    assert records(config)[-1]["tool"] == "drag" and records(config)[-1]["ok"]
    assert records(config)[-1]["params"]["from_element"] == 'button "Apply"'  # r2's isn't known
    config.prompts = False
    server.browser.ref_url = lambda key: _async("https://mail.example.com/" if key == "r2" else "https://ok.com/")
    del server.browser.dragged
    with pytest.raises(server.ToolError, match="mail.example.com"):
        await server.drag(from_ref="r1", to_ref="r2")
    assert not hasattr(server.browser, "dragged")
    config.read_only = True
    with pytest.raises(server.ToolError, match="read-only"):
        await server.drag(from_ref="r1", to_ref="r2")


async def test_drag_refuses_refs_from_another_tab_than_tab_id(env):
    server.browser.ref = lambda key: type("R", (), {"tab": "t1"})()
    with pytest.raises(server.ToolError, match="aren't both in t2"):
        await server.drag(from_ref="r1", to_ref="r2", tab_id="t2")
    assert await server.drag(from_ref="r1", to_ref="r2", tab_id="t1") == "Dragged r1 to r2 with the mouse."


async def listed():
    return {t.name for t in await server.mcp.list_tools()}


async def test_tools_the_config_turns_off_are_left_out_of_the_list(env):
    config, _ = env
    everything = {t.name for t in await server.mcp.all_tools()}
    assert everything - await listed() == {"network_route", "network_unroute", "upload"}
    config.allow_request_mocking, config.upload_dirs = True, [Path("/tmp")]
    assert await listed() == everything
    config.read_only = True
    reading = await listed()
    assert reading == everything - server.MUTATING
    assert {"read_page", "screenshot", "scroll", "report_limitation"} <= reading
    assert {"click", "drag", "type", "navigate", "upload", "network_route", "resize_window"} & reading == set()


async def test_a_hidden_tool_still_explains_itself_when_called(env):
    config, _ = env
    config.read_only = True
    with pytest.raises(server.ToolError) as e:
        await server.mcp.call_tool("click", {"ref": "r1"})
    assert str(e.value).endswith(server.READ_ONLY)
    assert "read_only = false" in server.READ_ONLY and "reading tools still work" in server.READ_ONLY


async def test_read_only_from_claude_desktop_says_where_to_turn_it_off(env, monkeypatch):
    config, _ = env
    config.read_only = True
    monkeypatch.setenv("ZENPILOT_DESKTOP", "1")
    with pytest.raises(server.ToolError) as e:
        await server.click(ref="r1")
    assert "read_only = false in the config, and with Read-only in Claude Desktop under Settings" in str(e.value)


async def test_the_tool_list_is_said_to_change_when_the_config_does(env, monkeypatch):
    config, _ = env
    monkeypatch.setattr(server, "_listed", None)
    sent, published = [], []

    class Session:
        async def send_tool_list_changed(self):
            sent.append(True)

    ctx = type("Ctx", (), {"method": "tools/call", "session": Session()})()

    async def call_next(ctx):
        return "result"

    async def publish(event):
        published.append(event)

    monkeypatch.setattr(server._bus, "publish", publish)
    assert await server._tell_tool_changes(ctx, call_next) == "result"
    assert sent == []  # the client hasn't listed the tools yet
    await listed()
    await server._tell_tool_changes(ctx, call_next)
    assert sent == []  # nothing changed
    config.read_only = True
    await server._tell_tool_changes(ctx, call_next)
    await server._tell_tool_changes(ctx, call_next)
    assert sent == [True] and len(published) == 1  # once per change


async def test_over_stdio_the_list_changes_with_the_config_and_the_client_is_told(tmp_path):
    """The real server over stdio, as Claude starts it. No tool here needs Zen."""
    path = tmp_path / "config.toml"

    def write(read_only):
        path.write_text(
            f"read_only = {'true' if read_only else 'false'}\nauto_launch = false\nprompts = false\n"
            f'audit_log = "{tmp_path / "audit.jsonl"}"\nreport_dir = "{tmp_path / "reports"}"\n'
        )

    write(read_only=False)
    serve = "import anyio; from zenpilot.server import serve; anyio.run(serve)"
    env = {"ZENPILOT_CONFIG": str(path), "ZENPILOT_STATE": str(tmp_path / "state")}
    params = StdioServerParameters(command=sys.executable, args=["-c", serve], env=env)
    changed = asyncio.Event()

    async def on_message(message):
        if isinstance(message, ToolListChangedNotification):
            changed.set()

    async with Client(params, mode="legacy", message_handler=on_message) as client:
        assert client.server_capabilities.tools.list_changed
        names = {t.name for t in (await client.list_tools()).tools}
        assert "click" in names and "network_route" not in names and "upload" not in names
        write(read_only=True)
        await client.call_tool("report_limitation", {"goal": "test", "problem": "none"})
        await asyncio.wait_for(changed.wait(), 5)
        names = {t.name for t in (await client.list_tools()).tools}
        assert "click" not in names and "read_page" in names


async def test_zen_errors_and_zenpilot_bugs_say_what_to_do_next(env, monkeypatch):
    config, _ = env

    async def bidi_fails(key, double=False, button="left"):
        raise server.BiDiError("unknown error", "x" * 1000)

    monkeypatch.setattr(server.browser, "click", bidi_fails)
    with pytest.raises(server.ToolError) as e:
        await server.click(ref="r1")
    assert str(e.value).startswith("Zen reported an error (unknown error: xxx")
    assert str(e.value).endswith(server.NEXT_STEP) and len(str(e.value)) < 500  # the message is capped
    assert records(config)[-1]["error"].startswith("unknown error: xxx")

    async def bug(key, double=False, button="left"):
        raise KeyError("context")

    monkeypatch.setattr(server.browser, "click", bug)
    with pytest.raises(server.ToolError, match=r"Something went wrong in zenpilot \(KeyError: 'context'\)\. Call"):
        await server.click(ref="r1")
    assert records(config)[-1]["error"] == "KeyError: 'context'"


async def test_errors_leave_typed_text_out(env, monkeypatch, capsys):
    config, _ = env

    async def fails(*args):
        raise ValueError(f"bad character in {args[1]!r}")

    monkeypatch.setattr(server.browser, "press", fails)
    with pytest.raises(server.ToolError) as e:
        await server.press_key(keys="hunter2")
    assert "hunter2" not in str(e.value) and "(ValueError)" in str(e.value)
    assert "hunter2" not in config.audit_log.read_text() and "hunter2" not in capsys.readouterr().err

    async def bidi_fails(*args):
        raise server.BiDiError("invalid argument", "can't type 'hunter2'")

    monkeypatch.setattr(server.browser, "press", bidi_fails)
    with pytest.raises(server.ToolError, match=r"Zen reported an error \(invalid argument\)\."):
        await server.press_key(keys="hunter2")
    assert "hunter2" not in config.audit_log.read_text()

    # fill_form's typed text is inside its fields: redact names it as "fields.value".
    monkeypatch.setattr(server.browser, "fill_form", bidi_fails)
    monkeypatch.setattr(server.browser, "ref", lambda key: type("R", (), {"tab": "t1"})())
    with pytest.raises(server.ToolError, match=r"Zen reported an error \(invalid argument\)\."):
        await server.fill_form(fields=[{"ref": "r1", "value": "hunter2"}])
    assert "hunter2" not in config.audit_log.read_text()


async def test_steps_run_in_order_and_report_the_page_changes_once(env):
    config, _ = env
    b = server.browser
    out = await server.steps(
        steps=[
            {"type": "r1", "text": "blue mug", "submit": True},
            {"click": 'link "Blue mug"'},
            {"select": 'combobox "Size"', "option": "Large"},
            {"press_key": "Escape"},
        ]
    )
    assert out == (
        "Steps in t1:\n1. Typed 8 characters into r1.\n2. Clicked r9.\n3. Selected 'Large' in r9.\n"
        '4. Pressed Escape.\nPage changes:\n+ r10 button "Checkout"'
    )
    # Each step leaves out the page changes, which come once at the end.
    assert b.done == ["type r1 quietly", "click r9 quietly", "select r9 quietly", "press Escape quietly"]
    assert b.found == ['link "Blue mug"', 'combobox "Size"']  # found by role and name when the step runs
    record = records(config)[-1]
    assert record["tool"] == "steps" and record["ok"]
    assert record["params"]["steps"][0] == {"type": "r1", "text": {"chars": 8}, "submit": True}
    assert record["params"]["steps"][3] == {"press_key": {"chars": 6}}
    # The badge names each step's element as its own tool would.
    assert "Typing in “Apply”" in b.actions and "Choosing “Large”" in b.actions


async def test_steps_that_load_a_page_return_its_outline(env):
    server.browser.click_lands = True
    out = await server.steps(steps=[{"click": 'button "Search"'}, {"wait_for": {"text": "Results"}}])
    assert out.startswith("Steps in t1:\n1. Clicked r9. Page navigated to https://ok.com/done.\n2. Condition met")
    assert "Page changes" not in out and '<untrusted_web_content source="https://ok.com/done">' in out


async def test_a_failing_step_stops_the_rest_and_says_which_ran(env):
    b = server.browser

    async def missing(tab, key, wait=2):
        raise server.BrowserError(f"Nothing on the page is {key}.")

    b.ref_by_key = missing
    with pytest.raises(server.ToolError) as e:
        await server.steps(steps=[{"press_key": "Tab"}, {"click": 'button "Nope"'}, {"press_key": "Enter"}])
    assert str(e.value) == (
        'Step 2 of 3 (click) failed: Nothing on the page is button "Nope".\nSteps that ran:\n1. Pressed Tab.\n'
        "Not run: 3."
    )
    assert b.done == ["press Tab quietly"]


async def test_steps_check_the_site_again_after_a_step_navigates(env):
    config, answers = env
    b = server.browser
    b.click_lands, click = True, b.click

    async def leave(*args, **kwargs):
        b.landing = "https://mail.example.com/"
        return await click(*args, **kwargs)

    b.click = leave
    answers.append("Don't Allow")
    with pytest.raises(server.ToolError) as e:
        await server.steps(steps=[{"click": 'button "Go"'}, {"click": 'button "Archive"'}])
    assert "Step 2 of 2 (click) failed" in str(e.value) and "didn't allow zenpilot to use 'mail.example.com'" in str(
        e.value
    )
    assert "Steps that ran:\n1. Clicked r9. Page navigated to https://mail.example.com/." in str(e.value)
    assert b.done == ["click r9 quietly"] and b.found == ['button "Go"']  # the blocked page wasn't searched
    assert answers == []  # asked once; the first step didn't run again
    assert records(config)[-1]["ok"] is False


async def test_steps_stop_when_a_dialog_opens(env):
    b = server.browser

    async def dialog_note(context):
        return "The page opened a dialog (confirm)."

    b.dialog_note = dialog_note
    out = await server.steps(steps=[{"click": "r1"}, {"click": "r2"}, {"press_key": "Enter"}])
    assert "1. Clicked r1.\nStopped after step 1: the page opened a dialog. Not run: 2, 3." in out
    assert b.done == ["click r1 quietly"]


async def test_steps_wait_out_a_pause_between_steps_like_their_own_tools(env):
    b = server.browser

    async def click(key, double=False, button="left", changes=True):
        b.paused = True  # pressed while the first step ran
        return f"Clicked {key}."

    b.click = click
    with pytest.raises(server.ToolError) as e:
        await server.steps(steps=[{"click": "r1"}, {"press_key": "Enter"}])
    assert "Step 2 of 2 (press_key) failed: The user paused zenpilot" in str(e.value)
    assert not hasattr(b, "done")


@pytest.mark.parametrize(
    "steps, error",
    [
        ([], "Give 1 to 20 steps"),
        ([{"press_key": "Tab"}] * 21, "Give 1 to 20 steps"),
        ([{"click": "r1", "press_key": "Enter"}], "Step 1 must have one of click, type"),
        ([{"double": True}], "Step 1 must have one of"),
        ([{"press_key": "Tab"}, {"type": "r1"}], "Step 2 (type) needs text"),
        ([{"click": "r1", "text": "x"}], "Step 1 (click) doesn't take text"),
        ([{"wait_for": {"timeout_ms": 900}}], "Step 1 (wait_for) needs something to wait for"),
        ([{"click": "r1"}, {"click": "r2"}], "Some refs aren't from t1"),
    ],
)
async def test_steps_are_checked_before_any_runs(env, steps, error):
    server.browser.ref = lambda key: ref_in({"r1": "t1", "r2": "t2"}[key])
    with pytest.raises(server.ToolError, match=re.escape(error)):
        await server.steps(steps=steps)
    assert not hasattr(server.browser, "done")


async def test_steps_are_blocked_in_read_only_mode(env):
    config, _ = env
    config.read_only = True
    with pytest.raises(server.ToolError, match="read-only mode"):
        await server.steps(steps=[{"click": "r1"}])
    assert not hasattr(server.browser, "done")


async def test_steps_go_through_mcp_with_their_schema(env):
    config, _ = env
    await server.mcp.call_tool("steps", {"steps": [{"click": "r1", "double": True}, {"wait_for": {"text": "Saved"}}]})
    assert server.browser.clicked == ("r1", True, "left") and server.browser.waited["text"] == "Saved"
    assert records(config)[-1]["ok"]
    with pytest.raises(server.ToolError, match="doubel"):  # a misspelled key isn't dropped silently
        await server.mcp.call_tool("steps", {"steps": [{"click": "r1", "doubel": True}]})


async def test_a_failed_step_tells_claude_what_ran_but_logs_none_of_it(env):
    config, _ = env
    b = server.browser

    async def search(key, text, submit, changes=True):
        return f"Typed {len(text)} characters into {key}. Pressed Enter. Page navigated to https://ok.com/s?q={text}."

    async def gone(key, double=False, button="left", changes=True):
        raise server.BiDiError("no such node", f"node of {key} near 'hunter2'")

    b.type, b.click = search, gone
    with pytest.raises(server.ToolError) as e:
        await server.steps(steps=[{"type": "r1", "text": "hunter2", "submit": True}, {"click": "r1"}])
    assert str(e.value) == (
        f"Step 2 of 2 (click) failed: Zen reported an error (no such node). {server.NEXT_STEP}\n"
        "Steps that ran:\n1. Typed 7 characters into r1. Pressed Enter. Page navigated to https://ok.com/s?q=hunter2."
    )
    assert records(config)[-1]["error"] == "Step 2 of 2 (click) failed: no such node"
    assert "hunter2" not in config.audit_log.read_text() and "hunter2" not in str(server.session_report.calls)

    async def bug(key, double=False, button="left", changes=True):
        raise KeyError("hunter2")

    b.click = bug  # a zenpilot bug in a step keeps the report of what ran too
    with pytest.raises(server.ToolError, match=r"Step 1 of 2 \(click\) failed: Something went wrong in zenpilot"):
        await server.steps(steps=[{"click": "r1"}, {"press_key": "Enter"}])
    assert records(config)[-1]["error"] == "Step 1 of 2 (click) failed: KeyError"


async def test_steps_stop_once_their_time_is_up(env, monkeypatch):
    monkeypatch.setattr(server, "STEPS_SECONDS", 0)
    out = await server.steps(steps=[{"click": "r1"}, {"press_key": "Enter"}, {"press_key": "Tab"}])
    assert "1. Clicked r1.\nStopped after step 1: out of time. Not run: 2, 3." in out


async def test_a_wait_for_step_looks_for_its_control_as_long_as_its_timeout(env):
    b = server.browser
    await server.steps(steps=[{"wait_for": {"ref": 'button "Pay"', "timeout_ms": 9000}}])
    assert 8.9 < b.key_wait <= 9 and b.waited["timeout_ms"] <= 9000


async def test_steps_report_changes_in_each_frame_they_acted_in(env):
    await server.steps(steps=[{"click": "r1"}, {"click": 'button "Pay"'}, {"press_key": "Enter"}])
    assert server.browser.changed_in == ["r1", "r9"]


async def test_steps_say_when_a_step_closed_its_tab_and_keep_the_report_if_a_check_fails(env):
    b = server.browser

    async def close(key, double=False, button="left", changes=True):
        b.tabs_list = b.tabs_list[1:]
        return f"Clicked {key}."

    b.click = close
    out = await server.steps(steps=[{"click": "r1"}, {"press_key": "Enter"}])
    assert out == "Steps in t1:\n1. Clicked r1.\nStopped after step 1: the page closed its tab. Not run: 2."
    assert not hasattr(b, "changed_in")  # no changes read from a closed tab

    async def broken(context):
        raise server.BiDiError("no such frame", "")

    b.click, b.dialog_note = FakeBrowser.click.__get__(b), broken
    b.tabs_list = FakeBrowser().tabs_list
    with pytest.raises(
        server.ToolError, match=r"Zen reported an error \(no such frame\).*\nSteps that ran:\n1\. Clicked"
    ):
        await server.steps(steps=[{"click": "r1"}, {"press_key": "Enter"}])


async def test_an_action_without_a_captcha_says_nothing_about_one(env):
    out = await server.click(ref="r1")
    assert "captcha" not in out and not getattr(server.browser, "needs", [])


async def test_a_captcha_waits_for_the_user_then_shows_the_page_after_it(env):
    b = server.browser
    b.captchas = [True, True, False]  # after the click, then still there, then solved
    out = await server.click(ref="r1")
    assert out.startswith("Clicked r1.\n" + server.CAPTCHA_SOLVED)
    assert 'heading "Done"' in out  # the page as it is after the captcha
    assert b.needs == [server.CAPTCHA_ASK, None] and b.activated == "t1 in front"
    assert b.notes == [server.CAPTCHA_NOTE]


async def test_no_notification_when_popups_are_off(env):
    config, _ = env
    config.prompts = False
    server.browser.captchas = [True, False]
    assert server.CAPTCHA_SOLVED in await server.click(ref="r1")
    assert server.browser.notes == []


async def test_an_unsolved_captcha_holds_the_next_calls_until_it_is_solved(env, monkeypatch):
    b = server.browser
    monkeypatch.setattr(server, "PAUSE_WAIT_SECONDS", 0)  # no time to wait in
    b.captchas = [True]
    out = await server.click(ref="r1")  # the click happened, so it isn't an error
    assert out.endswith(server.CAPTCHA_WAITING) and b.needs == [server.CAPTCHA_ASK]
    b.captchas = [True]
    with pytest.raises(server.ToolError, match="hasn't solved it yet"):
        await server.read_page()
    await server.list_tabs()  # what doesn't touch the page still works
    b.captchas = [False]  # solved meanwhile
    assert 'heading "Done"' in await server.read_page()
    assert b.needs[-1] is None and server._captcha_at is None
    assert b.notes == [server.CAPTCHA_NOTE]  # asked once, not on every call


async def test_stop_while_waiting_for_a_captcha_stops(env):
    b = server.browser
    b.captchas, b.stop_at_captcha = [True, True], True
    with pytest.raises(server.ToolError, match="pressed Stop"):
        await server.click(ref="r1")
    assert b.needs == [server.CAPTCHA_ASK, None] and server._captcha_at is None


async def test_a_captcha_that_passes_by_itself_bothers_nobody(env, monkeypatch):
    monkeypatch.setattr(server, "CAPTCHA_GRACE_SECONDS", 1)
    b = server.browser
    b.captchas = [True, False]  # gone a moment later, as a Turnstile that lets the user through
    out = await server.click(ref="r1")
    assert "captcha" not in out and not getattr(b, "needs", []) and b.notes == []


async def test_a_late_card_redoes_the_action_that_sent_it_not_the_one_before(env):
    from zenpilot.browser import BrowserError
    from zenpilot.gate import Gate, card

    b = server.browser
    b.gate = Gate()
    clicks = []

    class Yes:
        TIMEOUT = 10

        def available(self):
            return True

        def approve(self, c):
            return True

    async def click(key, double=False, button="left", changes=True):
        clicks.append(key)
        if len(clicks) == 2:  # sends an order, which the gate stops, then fails
            b.gate.stop(card("send", "POST", "https://ok.com/order", "it submits a form"))
            raise BrowserError("The page changed under the click.")
        return f"Clicked {key}."

    b.click = click
    server.set_asker(Yes())
    try:
        await server.click(ref="r1")
        with pytest.raises(server.ToolError):
            await server.click(ref="r2")
        await server.list_tabs()
    finally:
        server.set_asker(None)
    assert clicks == ["r1", "r2", "r2"]
