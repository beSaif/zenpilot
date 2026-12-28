"""Lessons: the steps of a Show me task, kept with the chat. Replayed without a model (free and instant),
in practice mode (the user does it from memory, with hints on request), or saved as a how-to document.

A step finds its control again by role and name, so a lesson outlives the page's refs. When the page
changed and a step's control is gone, the model takes over from that step, if the chat has one.
"""

import contextlib
import re
import time
from collections.abc import Callable
from pathlib import Path

from mcp.server.mcpserver.exceptions import ToolError

from .. import server
from .loop import Chat, Limits, _learn, _stopped, label, run_turn

HOWTO_DIR = Path.home() / "Downloads" / "zenpilot how-tos"


def latest(chat: Chat) -> list[dict]:
    """The chat's latest lesson: the steps of its last Show me task that has any."""
    return next((m["lesson"] for m in reversed(chat.messages) if m.get("lesson")), [])


async def replay(chat: Chat, emit: Callable[[dict], None], practice: bool = False, limits: Limits | None = None) -> str:
    """Show the chat's latest lesson again, step by step, without a model. Returns why it ended, like run_turn."""
    lesson = latest(chat)
    words = "Practice this lesson" if practice else "Show me this again"
    if not lesson:
        emit({"type": "turn.end", "chat": chat.id, "reason": "error", "summary": "This chat has no lesson yet."})
        return "error"
    chat.mode = "guide"
    chat.messages.append({"role": "user", "text": words})
    said = {"role": "assistant", "text": "", "steps": [], "mode": "guide", "replay": True}
    chat.messages.append(said)
    total, did = len(lesson), []

    def end(reason: str, summary: str) -> str:
        said["text"] = summary
        chat.updated = time.time()
        emit({"type": "text.delta", "chat": chat.id, "text": summary})
        emit({"type": "turn.end", "chat": chat.id, "reason": reason, "summary": summary})
        return reason

    for n, st in enumerate(lesson, 1):
        if _stopped():
            return end("stopped", "You pressed Stop.")
        args = {"say": st["say"], "action": st.get("action", "click"), "step": n, "total": total}
        args |= {k: st[k] for k in ("why", "text", "tip") if st.get(k)}
        if st.get("key"):
            args["ref"] = st["key"]
        if practice:
            args["practice"] = True
        step = {"type": "step", "chat": chat.id, "step": f"{n}", "tool": "guide", "label": label("guide", args)}
        step["guide"] = {"n": n, "total": total} | {k: args.get(k) for k in ("action", "text", "why", "say")}
        emit(step | {"status": "running"})
        record = {"tool": "guide", "label": step["label"], "status": "running"}
        said["steps"].append(record)
        try:
            if n == 1 and st.get("url"):
                await _open(st["url"])
            result = str(await server.call_tool("guide", **args))
        except ToolError as e:
            record["status"] = "failed"
            emit(step | {"status": "failed", "detail": str(e)[:200]})
            return await _heal(chat, lesson, n, str(e), emit, limits, end)
        record["status"] = "done"
        emit(step | {"status": "done", "detail": result.splitlines()[0][:200]})
        if result.startswith("The user ended"):
            return end("done", "Lesson ended. Pick it up again any time.")
        did.append(result)
        await _learn(chat, {**st, "ref": None}, result)
    asked = sum(r.startswith("The user asked you") for r in did)
    if practice:
        summary = f"You did all {total} steps" + (f", {asked} with help." if asked else " on your own. Nice work!")
    else:
        summary = f"That's all {total} steps." + (" Try **Practice** to do it from memory." if not asked else "")
    return end("done", summary)


async def _open(url: str) -> None:
    """Start the lesson where it started: the tab zenpilot uses, if it's already there, else a new tab."""
    with contextlib.suppress(Exception):
        tab = await server.browser.tab(None)
        if tab["url"].split("#")[0] == url.split("#")[0]:
            return
    await server.call_tool("new_tab", url=url)


async def _heal(chat: Chat, lesson: list[dict], n: int, why: str, emit, limits: Limits | None, end) -> str:
    """A step's control is gone (the site changed): the model guides the user from that step on, if it can."""
    if chat.provider is None:
        return end("error", f"Step {n} isn't on the page any more: {why} Ask me to show you again.")
    left = "\n".join(f"{i}. {s['say']}" for i, s in enumerate(lesson[n - 1 :], n))
    text = (
        f"I'm replaying a saved lesson and step {n} no longer matches the page ({why}). Guide me from step {n} "
        f"on, finding the controls again on the page as it is now. The steps left were:\n{left}"
    )
    return await run_turn(chat, text, emit, limits, mode="guide")


def howto(chat: Chat, folder: Path = HOWTO_DIR) -> Path:
    """Save the chat's latest lesson as a Markdown how-to with a screenshot per step. Returns its path."""
    lesson = latest(chat)
    if not lesson:
        raise ValueError("This chat has no lesson to save yet.")
    name = re.sub(r"[^\w\- ]+", "", chat.title).strip()[:60] or "How-to"
    out = folder / name
    out.mkdir(parents=True, exist_ok=True)
    lines = [f"# {chat.title}", "", f"_A how-to from zenpilot, {time.strftime('%d %B %Y')}._", ""]
    if lesson[0].get("url"):
        lines += [f"Start at <{lesson[0]['url']}>.", ""]
    for i, st in enumerate(lesson, 1):
        lines.append(f"## {i}. {st['say']}")
        lines.append("")
        if st.get("why"):
            lines += [st["why"], ""]
        if st.get("text") and st.get("action") in ("type", "select", "press"):
            what = {"type": "Type", "select": "Choose", "press": "Press"}[st["action"]]
            lines += [f"{what}: `{st['text']}`", ""]
        if st.get("tip"):
            lines += [f"> Tip: {st['tip']}", ""]
        if shot := chat.shots.get(i - 1):
            (out / f"step-{i}.png").write_bytes(shot)
            lines += [f"![Step {i}](step-{i}.png)", ""]
    path = out / "how-to.md"
    path.write_text("\n".join(lines))
    return path
