"""Sharing Zen between zenpilot processes: control state, holder record, queue, and when a holder lets go."""

import asyncio
import json
import os
import subprocess
import time

import pytest

from zenpilot import browser as browser_module
from zenpilot import handover, safety, server
from zenpilot.bidi import BiDiError
from zenpilot.browser import OLD_PEER, Browser, BrowserError

OTHER = os.getppid()  # a live process that isn't this one, standing in for another zenpilot


def cfg(read_only=False, allowlist=("localhost",)):
    return safety.Config(list(allowlist), read_only, False, 9411, safety.STATE_DIR / "audit.jsonl")


def dead_pid() -> int:
    p = subprocess.Popen(["true"])
    p.wait()
    return p.pid


# -- control state ------------------------------------------------------------


def test_stop_and_pause_are_shared_and_a_take_over_kept_apart():
    assert handover.control() == {"stopped": False, "paused": False, "taken_over_by": None}
    handover.update_control(paused=True)
    handover.take_over(9411, "chat")
    state = handover.control()
    assert state["paused"] and not state["stopped"]
    assert state["taken_over_by"]["pid"] == os.getpid() and state["taken_over_by"]["kind"] == "chat"
    assert handover.taken_over(9411) is None  # not by another process
    handover.end_take_over()
    assert handover.control() == {"stopped": False, "paused": True, "taken_over_by": None}
    data = json.loads((safety.STATE_DIR / "control.json").read_text())
    assert data["v"] == handover.FORMAT


def test_a_stop_from_before_this_process_started_is_ignored(monkeypatch):
    handover.update_control(stopped=True)
    monkeypatch.setattr(handover, "STARTED", time.time() + 1)  # as if this process started after the Stop
    assert handover.control()["stopped"] is False
    # Pausing now doesn't bring the old Stop back.
    handover.update_control(paused=True)
    monkeypatch.setattr(handover, "STARTED", 0)
    assert handover.control()["stopped"] is False and handover.control()["paused"] is True


def test_a_take_over_keeps_the_stop_of_a_process_that_started_earlier(monkeypatch):
    handover.update_control(stopped=True)  # pressed in a process that started before this one
    monkeypatch.setattr(handover, "STARTED", time.time() + 1)
    handover.take_over(9411, "chat")
    assert handover.control()["stopped"] is False  # not this process's
    monkeypatch.setattr(handover, "STARTED", 0)  # the older process still sees its Stop
    assert handover.control()["stopped"] is True and handover.control()["taken_over_by"]["kind"] == "chat"


def test_a_take_over_by_another_process_and_a_dead_ones():
    handover.update_control(taken_over_by={"pid": OTHER, "kind": "chat", "port": 9411, "until_task_end": True})
    assert handover.taken_over(9411)["kind"] == "chat"
    assert handover.taken_over(9412) is None  # per port
    handover.update_control(taken_over_by={"pid": dead_pid(), "kind": "chat", "port": 9411})
    assert handover.taken_over(9411) is None


def test_an_unknown_format_is_ignored():
    safety.save_state("control", {"v": 99, "stopped": True, "at": time.time()})
    assert handover.control()["stopped"] is False


# -- holder record and queue ----------------------------------------------------


def test_the_holder_record_is_stale_once_its_process_is_gone():
    handover.claim(9411, "Claude Code", "zp-test-p1")
    record = handover.holder(9411)
    assert record["pid"] == os.getpid() and record["kind"] == "Claude Code" and record["profile"] == "zp-test-p1"
    assert record["port"] == 9411 and record["since"] <= time.time()
    safety.save_state("holder-9411", record | {"pid": dead_pid()})
    assert handover.holder(9411) is None
    safety.save_state("holder-9411", record | {"pid": OTHER})
    handover.unclaim(9411)  # not this process's: left alone
    assert handover.holder(9411)["pid"] == OTHER


def test_the_queue_is_served_in_order_skipping_dead_processes():
    folder = safety.STATE_DIR / "queue-9411"
    folder.mkdir(parents=True)
    dead = dead_pid()
    for pid, since in ((OTHER, 2.0), (dead, 1.0)):
        (folder / str(pid)).write_text(json.dumps({"v": 1, "kind": "MCP", "since": since}))
    handover.join(9411, "chat")  # came last
    assert handover.waiting(9411) == [OTHER, os.getpid()]
    assert not (folder / str(dead)).exists()
    assert handover.others_waiting(9411) and not handover.my_turn(9411)
    handover.take_over(9411, "chat")  # a take-over goes first
    assert handover.waiting(9411) == [os.getpid(), OTHER]
    assert handover.my_turn(9411)
    handover.claim(9411, "MCP", None)
    assert not handover.my_turn(9411)  # someone holds Zen
    handover.leave(9411)
    assert handover.waiting(9411) == [OTHER]


def test_the_kind_comes_from_the_environment(monkeypatch):
    monkeypatch.delenv("ZENPILOT_DESKTOP", raising=False)
    monkeypatch.setenv("CLAUDECODE", "1")
    assert handover.default_kind() == "Claude Code"
    monkeypatch.setenv("ZENPILOT_DESKTOP", "1")
    assert handover.default_kind() == "Claude Desktop"
    monkeypatch.delenv("ZENPILOT_DESKTOP")
    monkeypatch.delenv("CLAUDECODE")
    assert handover.default_kind() == "MCP"
    assert handover.name("chat") == "The zenpilot sidebar" and handover.name("MCP") == "Another MCP client"


# -- the Browser: queue, claim and letting go -------------------------------------


class FakeBiDi:
    """A BiDi session that Zen refuses while busy() is true."""

    busy = staticmethod(lambda: False)
    opened = 0

    def __init__(self, url):
        self.connected = False

    async def connect(self, capabilities=None):
        if FakeBiDi.busy():
            raise BiDiError("session not created", "Maximum number of active sessions")
        FakeBiDi.opened += 1
        self.connected = True

    async def send(self, method, params=None, timeout=30):
        return {"collector": "c1", "contexts": []}

    def on(self, event, handler):
        pass

    async def close(self):
        self.connected = False


@pytest.fixture
def zen(monkeypatch):
    monkeypatch.setattr(browser_module, "BiDi", FakeBiDi)
    monkeypatch.setattr(browser_module, "check_listener", lambda port: None)
    monkeypatch.setattr(FakeBiDi, "busy", staticmethod(lambda: handover.holder(9411) is not None))
    monkeypatch.setattr(FakeBiDi, "opened", 0)
    monkeypatch.setattr(handover, "POLL_SECONDS", 0.05)
    monkeypatch.setattr(handover, "QUEUE_WAIT_SECONDS", 1)
    monkeypatch.setattr(handover, "NO_RECONNECT_SECONDS", 0.3)
    browsers = []

    def make():
        b = Browser()
        browsers.append(b)
        return b

    yield make
    for b in browsers:
        if b._watcher:
            b._watcher.cancel()


def other_holds(kind="Claude Code"):
    safety.save_state("holder-9411", {"v": 1, "pid": OTHER, "kind": kind, "profile": None, "port": 9411, "since": 1})


async def test_connecting_claims_zen_and_closing_lets_it_go(zen):
    b = zen()
    b.kind, b.profile = "chat", "zp-test-p1"
    await b.connect(9411)
    assert handover.holder(9411)["kind"] == "chat" and handover.holder(9411)["profile"] == "zp-test-p1"
    await b.close()
    assert handover.holder(9411) is None


async def test_a_busy_holder_is_named_after_the_wait(zen):
    other_holds()
    started = time.monotonic()
    with pytest.raises(BrowserError, match="Claude Code is using Zen") as e:
        await zen().connect(9411)
    assert time.monotonic() - started >= 1  # it waited in the queue first
    assert "30 s without a call" in str(e.value)
    assert handover.waiting(9411) == []  # and left it


async def test_the_one_waiting_gets_in_when_the_holder_lets_go(zen):
    other_holds()
    b = zen()
    joined = asyncio.ensure_future(b.connect(9411))
    await asyncio.sleep(0.3)
    assert handover.waiting(9411) == [os.getpid()]
    (safety.STATE_DIR / "holder-9411.json").unlink()  # the other process let go
    await joined
    assert b.connected and handover.holder(9411)["pid"] == os.getpid()


async def test_an_older_zenpilot_without_records_gets_the_update_hint(zen, monkeypatch):
    monkeypatch.setattr(FakeBiDi, "busy", staticmethod(lambda: True))
    with pytest.raises(BrowserError) as e:
        await zen().connect(9411)
    assert str(e.value) == OLD_PEER and "Update zenpilot for Claude Code" in OLD_PEER.replace("update", "Update")


async def test_an_orphaned_session_is_told_at_once(zen, monkeypatch):
    async def not_ready(port):
        return False

    monkeypatch.setattr(FakeBiDi, "busy", staticmethod(lambda: True))
    monkeypatch.setattr(browser_module, "ready", not_ready)
    monkeypatch.setattr(browser_module, "in_use", lambda port: False)
    with pytest.raises(BrowserError, match="needs a restart"):
        await zen().connect(9411, wait=45)
    assert handover.waiting(9411) == []
    monkeypatch.setattr(browser_module, "in_use", lambda port: True)  # an older zenpilot, without records
    assert not await browser_module.orphaned(9411)
    monkeypatch.setattr(browser_module, "in_use", lambda port: False)
    other_holds()
    assert not await browser_module.orphaned(9411)


async def test_the_holder_lets_go_for_a_waiting_process_only_once_idle(zen, monkeypatch):
    monkeypatch.setattr(handover, "RELEASE_IDLE_SECONDS", 0.3)
    b = zen()
    async with b.session(9411):
        (safety.STATE_DIR / "queue-9411").mkdir(parents=True)
        (safety.STATE_DIR / "queue-9411" / str(OTHER)).write_text('{"v": 1, "since": 1}')
        await asyncio.sleep(0.5)
        assert b.connected  # a call is running
    await asyncio.sleep(0.15)
    assert b.connected  # idle, but not long enough
    await asyncio.sleep(0.4)
    assert not b.connected and handover.holder(9411) is None
    # It doesn't take Zen straight back, so the one waiting gets in first.
    until = b._no_reconnect_until
    (safety.STATE_DIR / "queue-9411" / str(OTHER)).unlink()
    async with b.session(9411):
        assert until > 0 and time.monotonic() >= until
    b._idle_timer.cancel()
    b._waiting_timer.cancel()


async def test_the_chat_engine_says_when_it_is_busy_and_an_approval_holds_zen(zen, monkeypatch):
    monkeypatch.setattr(handover, "RELEASE_IDLE_SECONDS", 0)
    b = zen()
    busy, held = [True], [False]
    b.busy_hook, b.held_hook = lambda: busy[0], lambda: held[0]
    await b.connect(9411)
    (safety.STATE_DIR / "queue-9411").mkdir(parents=True)
    (safety.STATE_DIR / "queue-9411" / str(OTHER)).write_text('{"v": 1, "since": 1}')
    await asyncio.sleep(0.2)
    assert b.connected  # a task runs
    busy[0], held[0] = False, True
    handover.update_control(taken_over_by={"pid": OTHER, "kind": "chat", "port": 9411})
    await asyncio.sleep(0.2)
    assert b.connected  # never while an approval holds a request, not even for a take-over
    held[0] = False
    await asyncio.sleep(0.2)
    assert not b.connected


async def test_a_take_over_ends_the_holders_session_after_its_call_and_refuses_the_next(zen):
    b = zen()
    async with b.session(9411):
        handover.update_control(taken_over_by={"pid": OTHER, "kind": "chat", "port": 9411})
        await asyncio.sleep(0.2)
        assert b.connected  # the current call finishes
    await asyncio.sleep(0.2)
    assert not b.connected
    with pytest.raises(BrowserError, match="The user is using zenpilot in the zenpilot sidebar"):
        async with b.session(9411):
            pass
    handover.update_control(taken_over_by=None)  # the chat task ended
    async with b.session(9411):
        assert b.connected
    b._idle_timer.cancel()
    b._waiting_timer.cancel()
    await b.close()


async def test_take_over_goes_first_and_ends(zen):
    other_holds("Claude Desktop")
    b = zen()
    b.kind = "chat"
    took = asyncio.ensure_future(b.take_over(9411, wait=2))
    await asyncio.sleep(0.2)
    assert handover.control()["taken_over_by"]["pid"] == os.getpid()
    (safety.STATE_DIR / "holder-9411.json").unlink()  # the holder saw it and let go
    await took
    assert b.connected
    b.end_take_over()
    assert handover.control()["taken_over_by"] is None
    await b.close()


async def test_stop_pressed_in_another_process_reaches_the_holder_within_a_second(zen):
    b = zen()
    await b.connect(9411)
    other = Browser()
    other.press_button("stop")  # the sidebar, or another zenpilot's badge
    await asyncio.sleep(0.15)
    assert b.stopped and not b.paused
    other.press_button("dismiss")  # only that process's badge
    assert not other.stopped or other._dismissed
    await b.close()


async def test_resume_in_another_process_ends_a_wait_for_it(monkeypatch):
    monkeypatch.setattr(browser_module, "WAIT_POLL_SECONDS", 0.01)
    b, other = Browser(), Browser()
    b.press_button("pause")
    hold = asyncio.ensure_future(b.hold_while_paused(2))
    await asyncio.sleep(0.05)
    other.press_button("resume")
    assert await hold


# -- server: told once per process, timeouts, asker, wording, in-process tools ------


async def test_each_process_tells_its_client_about_a_stop_once(monkeypatch):
    monkeypatch.setattr(server, "_stop_told", False)
    monkeypatch.setattr(server, "browser", Browser())
    monkeypatch.setattr(server, "load_config", lambda: cfg())
    handover.update_control(stopped=True)  # pressed in another process
    with pytest.raises(server.ToolError, match="pressed Stop"):
        await server.click(ref="r1")  # told before waiting for Zen
    assert server._stop_told


def test_timeouts_follow_the_per_process_setting(monkeypatch):
    assert server.pause_wait_seconds() == server.PAUSE_WAIT_SECONDS == 40
    assert server.steps_seconds() == server.STEPS_SECONDS
    server.set_call_seconds(600)
    try:
        assert server.pause_wait_seconds() == server.steps_seconds() == 600
    finally:
        server.set_call_seconds(None)
    monkeypatch.setattr(server, "PAUSE_WAIT_SECONDS", 5)
    assert server.pause_wait_seconds() == 5


class SidebarAsker:
    TIMEOUT = 300

    def __init__(self):
        self.asked, self.notes = [], []

    def available(self):
        return True

    def ask(self, message, buttons, default, cancel=None):
        self.asked.append(message)
        return None

    def choose(self, message, items):
        return items[0]

    def notify(self, message, subtitle=""):
        self.notes.append(message)


async def test_an_asker_and_agent_name_replace_the_popups_and_their_wording(monkeypatch):
    class Badge:
        needs = []
        stopped = False

        async def show_needs(self, text):
            self.needs.append(text)

    asker = SidebarAsker()
    monkeypatch.setattr(server, "browser", Badge())
    monkeypatch.setattr(server, "_missed", False)
    server.set_asker(asker)
    server.set_agent("zenpilot", "the sidebar")
    try:
        with pytest.raises(server.Blocked, match=r"it closes after 300s"):
            await server._ask("github.com", cfg(allowlist=()))
        assert asker.asked[0].startswith("Let zenpilot use github.com?\n\nzenpilot will read and act on")
        assert server.browser.needs == [
            "Let zenpilot use github.com? Answer the zenpilot popup.",
            "You missed a question. zenpilot will ask again.",
        ]
        assert server._stop_unanswered().startswith("Nobody answered the popup asking whether zenpilot may continue")
    finally:
        server.set_asker(None)
        server.set_agent()
    assert server._asker is server.dialogs and server.browser.agent == "Claude"


def test_finish_task_notifies_then_starts_a_new_report(monkeypatch, tmp_path):
    config = cfg()
    config.report_dir = tmp_path
    monkeypatch.setattr(server, "load_config", lambda: config)
    monkeypatch.setattr(server, "session_report", server.SessionReport())
    asker = SidebarAsker()
    server.set_asker(asker)
    server.set_agent("zenpilot", "the sidebar")
    try:
        server.session_report.record_call("click", "github.com", 10, "boom")
        first = server.session_report
        server.finish_task()
        assert asker.notes == [
            "zenpilot is done in Zen. 1 step failed and was saved to a report. "
            "To send it, run `zenpilot report --issue`."
        ]
        assert server.session_report is not first and not server.session_report.calls
        server.finish_task()  # nothing new: no note
        assert len(asker.notes) == 1
    finally:
        server.set_asker(None)
        server.set_agent()


async def test_tool_schemas_leave_out_hidden_tools(monkeypatch):
    config = cfg(read_only=True)
    monkeypatch.setattr(server, "load_config", lambda: config)
    names = {t["name"] for t in await server.tool_schemas()}
    assert "read_page" in names and "click" not in names and "upload" not in names
    schema = next(t for t in await server.tool_schemas() if t["name"] == "read_page")
    assert schema["input_schema"]["type"] == "object" and "outline" in schema["description"].lower()


async def test_call_tool_runs_a_tool_in_process_without_leaking_its_state(monkeypatch):
    config = cfg(read_only=True)
    monkeypatch.setattr(server, "load_config", lambda: config)
    with pytest.raises(server.ToolError, match="read-only mode"):
        await server.call_tool("click", ref="r1")
    assert server._call.get() == ("", {})  # the caller's context is untouched
    with pytest.raises(server.ToolError, match="Unknown tool"):
        await server.call_tool("explode")
