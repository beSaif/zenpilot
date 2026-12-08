"""Show me mode: the guide tool's messages, the engine's guide mode, lessons, replay and the how-to."""

import asyncio
from types import SimpleNamespace

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from zenpilot import server
from zenpilot.browser import GUIDE_CHANNEL, Browser
from zenpilot.engine import lesson, loop
from zenpilot.engine.loop import Chat, run_turn
from zenpilot.engine.providers import Scripted


@pytest.fixture
def tools(monkeypatch):
    """server.call_tool and tool_schemas faked, with a browser that knows two refs."""
    calls, answers = [], {}
    browser = SimpleNamespace(
        stopped=False,
        sync_control=lambda: None,
        ref_key=lambda ref: {"r1": 'tab "Modeling"', "r2": 'button "New measure"'}.get(ref),
        guide_shot=b"PNG",
        tab_url="https://example.com/report",
    )

    async def ref_url(ref):
        return browser.tab_url

    async def tab(tab_id):
        return {"id": "t1", "context": "c1", "url": browser.tab_url}

    browser.ref_url, browser.tab = ref_url, tab

    async def call_tool(name, **kwargs):
        calls.append((name, kwargs))
        answer = answers.get(name, f"{name} done")
        if isinstance(answer, Exception):
            raise answer
        return answer(**kwargs) if callable(answer) else answer

    async def schemas():
        names = ["read_page", "click", "type", "guide", "navigate"]
        return [{"name": n, "description": n, "input_schema": {"type": "object"}} for n in names]

    monkeypatch.setattr(server, "call_tool", call_tool)
    monkeypatch.setattr(server, "tool_schemas", schemas)
    monkeypatch.setattr(server, "browser", browser)
    return SimpleNamespace(calls=calls, answers=answers, browser=browser)


class Watching(Scripted):
    """A scripted model that keeps the system prompt and tool names it was given."""

    def __init__(self, script):
        super().__init__(script)
        self.seen = []

    async def reply(self, system, tools, on_text):
        self.seen.append((system, [t["name"] for t in tools]))
        return await super().reply(system, tools, on_text)


GUIDED = [
    {"tools": [{"name": "read_page", "input": {}}]},
    {
        "tools": [
            {
                "name": "guide",
                "input": {"ref": "r1", "say": 'Click "Modeling"', "why": "Measures live here.", "step": 1, "total": 2},
            }
        ]
    },
    {"tools": [{"name": "guide", "input": {"ref": "r2", "say": 'Click "New measure"', "step": 2, "total": 2}}]},
    {"text": "1. Modeling\n2. New measure"},
]


async def test_show_me_mode_reads_and_guides_but_never_acts(tools):
    c = Chat.new("How do I add a measure?")
    c.provider = Watching([{"text": "ok"}, {"text": "ok"}])
    await run_turn(c, "How do I add a measure?", lambda e: None, mode="guide")
    system, names = c.provider.seen[0]
    assert "Show me mode" in system and names == ["read_page", "guide", "navigate"]
    await run_turn(c, "Now just do it", lambda e: None)
    system, names = c.provider.seen[1]
    assert "Show me mode" not in system and "guide" not in names and "click" in names


async def test_guide_steps_tell_the_sidebar_and_become_the_lesson(tools):
    tools.answers["guide"] = "The user clicked it."
    events = []
    c = Chat.new("How do I add a measure?")
    c.provider = Scripted(list(GUIDED))
    assert await run_turn(c, "How do I add a measure?", events.append, mode="guide") == "done"
    running = [e for e in events if e["type"] == "step" and e["status"] == "running" and e["tool"] == "guide"]
    assert [e["label"] for e in running] == ['Click "Modeling"', 'Click "New measure"']
    assert running[0]["guide"] == {
        "n": 1, "total": 2, "action": "click", "text": None, "why": "Measures live here.", "say": 'Click "Modeling"'
    }  # fmt: skip
    said = c.messages[-1]
    assert said["mode"] == "guide"
    assert said["lesson"] == [
        {"key": 'tab "Modeling"', "say": 'Click "Modeling"', "why": "Measures live here.", "action": "click",
         "n": 1, "total": 2, "url": "https://example.com/report"},
        {"key": 'button "New measure"', "say": 'Click "New measure"', "action": "click", "n": 2, "total": 2,
         "url": "https://example.com/report"},
    ]  # fmt: skip
    assert set(c.shots) == {0, 1}


async def test_a_step_the_user_ended_or_never_did_is_not_part_of_the_lesson(tools):
    replies = iter(["The step is still on the page; the user hasn't done it yet.", "The user ended the guide."])
    tools.answers["guide"] = lambda **kw: next(replies)
    c = Chat.new("x")
    c.provider = Scripted(list(GUIDED[1:3]))
    await run_turn(c, "x", lambda e: None, mode="guide")
    assert "lesson" not in c.messages[-1]


async def test_a_lesson_replays_without_a_model_from_where_it_started(tools):
    tools.answers["guide"] = "The user clicked it."
    tools.browser.tab_url = "https://example.com/elsewhere"
    c = Chat.new("How do I add a measure?")
    c.messages = [
        {"role": "user", "text": "How do I add a measure?"},
        {"role": "assistant", "text": "", "steps": [], "lesson": [
            {"key": 'tab "Modeling"', "say": 'Click "Modeling"', "action": "click", "url": "https://example.com/report"},
            {"key": 'textbox "Formula"', "say": "Type the formula", "action": "type", "text": "Total = 1"},
        ]},
    ]  # fmt: skip
    events = []
    assert await lesson.replay(c, events.append, practice=True) == "done"
    assert tools.calls[0] == ("new_tab", {"url": "https://example.com/report"})
    guided = [kw for name, kw in tools.calls if name == "guide"]
    assert guided[0] == {
        "say": 'Click "Modeling"', "action": "click", "step": 1, "total": 2, "ref": 'tab "Modeling"', "practice": True
    }  # fmt: skip
    assert guided[1]["text"] == "Total = 1"
    assert events[-1]["reason"] == "done" and "all 2 steps on your own" in events[-1]["summary"]
    assert c.messages[-2]["text"] == "Practice this lesson" and len(c.messages[-1]["lesson"]) == 2


async def test_a_step_whose_control_is_gone_hands_over_to_the_model(tools):
    tools.answers["guide"] = ToolError('Nothing on the page is tab "Modeling".')
    c = Chat.new("How do I add a measure?")
    c.messages = [{"role": "assistant", "text": "", "lesson": [{"key": 'tab "Modeling"', "say": 'Click "Modeling"'}]}]
    c.provider = Watching([{"text": "The menu moved; here's the new way."}])
    events = []
    assert await lesson.replay(c, events.append) == "done"
    system, _ = c.provider.seen[0]
    assert "Show me mode" in system
    assert 'step 1 no longer matches the page (Nothing on the page is tab "Modeling".)' in c.provider.users[0]
    c.provider = None
    assert await lesson.replay(c, events.append) == "error"
    assert "isn't on the page any more" in events[-1]["summary"]


def test_a_lesson_saves_as_a_how_to_with_its_screenshots(tmp_path):
    c = Chat.new("How do I add a measure?")
    c.messages = [
        {"role": "assistant", "text": "", "lesson": [
            {"say": 'Click "New measure"', "why": "It opens the formula bar.", "url": "https://example.com/r"},
            {"say": "Type the formula", "action": "type", "text": "Total = SUM(Sales[Amount])", "tip": "Tab completes"},
        ]},
    ]  # fmt: skip
    c.shots = {0: b"\x89PNG"}
    path = lesson.howto(c, tmp_path)
    text = path.read_text()
    assert path.name == "how-to.md" and (path.parent / "step-1.png").read_bytes() == b"\x89PNG"
    assert '## 1. Click "New measure"\n\nIt opens the formula bar.\n\n![Step 1](step-1.png)' in text
    assert "Type: `Total = SUM(Sales[Amount])`" in text and "> Tip: Tab completes" in text
    assert "Start at <https://example.com/r>." in text
    with pytest.raises(ValueError):
        lesson.howto(Chat.new("nothing"), tmp_path)


async def test_the_page_tells_the_waiting_step_what_the_user_did():
    b = Browser()
    fut = asyncio.get_running_loop().create_future()
    b._guide = {"id": "s1", "fut": fut, "context": "c1", "wrong": []}

    def say(data, channel=GUIDE_CHANNEL):
        b._on_message({"channel": channel, "data": data})

    def page(event):  # as BiDi serializes ["guide", {...}]
        return {"type": "array", "value": [{"type": "string", "value": "guide"}, {"type": "object", "value": [
            [k, {"type": "string", "value": v}] for k, v in event.items()]}]}  # fmt: skip

    say(page({"id": "s1", "event": "wrong", "what": "button Insert"}))
    say(page({"id": "other", "event": "done", "how": "clicked"}))  # an older step's
    say(page({"id": "s1", "event": "done", "how": "clicked"}), channel="zenpilot")  # the badge's channel
    assert not fut.done() and len(b._guide["wrong"]) == 1
    say(page({"id": "s1", "event": "done", "how": "clicked"}))
    say(page({"id": "s1", "event": "skip"}))  # only the first answer counts
    assert fut.result() == {"id": "s1", "event": "done", "how": "clicked"}


async def test_the_guide_tool_is_offered_to_mcp_clients_too():
    names = [t["name"] for t in await server.tool_schemas()]
    assert "guide" in names
    assert "guide" in server.INSTRUCTIONS
    assert loop.GUIDE_TOOLS - set(names) == set()  # every Show me tool exists


def test_guide_steps_are_numbered_by_the_lesson():
    """A retried or re-planned step keeps its number; the total is done plus what the model says is left."""
    chat = SimpleNamespace(messages=[{"role": "assistant", "lesson": [{}, {}, {}]}])
    # The model restarts its count after a panel closed: still step 4, with its 5 steps left after this one.
    assert loop._numbered(chat, {"say": "x", "step": 1, "total": 6}) == {"say": "x", "step": 4, "total": 9}
    assert loop._numbered(chat, {"say": "x", "step": 5, "total": 8})["step"] == 4
    assert loop._numbered(chat, {"say": "x"})["total"] is None


async def test_pause_hides_the_waiting_step_and_stop_ends_it_at_once():
    b = Browser()
    calls = []
    ref = SimpleNamespace(context="c1", tab="t1", shared_id="n1")

    async def target(key, check):
        return ref, None, ""

    async def run(context, js, cmd, *args, **kw):
        calls.append(cmd)
        return True

    async def sandboxed(context, js, cmd, *args):
        calls.append(cmd)

    b._target, b.run, b._sandboxed = target, run, sandboxed
    b.sync_control = lambda: None
    b._bidi = SimpleNamespace(expect=lambda *a: asyncio.get_running_loop().create_future())
    step = {"id": "s1", "n": 1, "total": 2, "say": "Click Save", "action": "click"}
    task = asyncio.create_task(b.guide("button:Save", {"id": "t1", "context": "c1"}, step, 30))
    await asyncio.sleep(0.2)
    b._paused = True
    await asyncio.sleep(0.7)
    assert calls == ["show", "hide"] and not task.done()
    b._paused = False
    await asyncio.sleep(0.7)
    assert calls == ["show", "hide", "show"]
    b._stopped = True
    event, _, _ = await asyncio.wait_for(task, 1)
    assert event["event"] == "stop" and calls[-1] == "off"
