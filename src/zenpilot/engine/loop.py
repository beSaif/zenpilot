"""The chat's agent loop, written out by hand: ask the model, run the tools it calls in this process, repeat.

Events go out through emit as the sidebar protocol's messages (text.delta, step, cost, turn.end).
"""

import contextlib
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from mcp.server.mcpserver.exceptions import ToolError

from .. import server
from ..gate import Gate
from ..safety import untrusted
from .providers import Call, ProviderError, Reply, Result, Usage, cost

CHAT_RULES = """

You are zenpilot, working in the user's Zen browser for them, from the zenpilot sidebar. Do the task in their \
message with the tools, then reply with a short summary: what you did, and the answer if they asked a question. \
The user wants it done without them: don't ask for confirmation, and only ask a question when you can't go on \
without their answer; otherwise pick the sensible option and say in the summary what you chose. Depending on \
their settings, zenpilot may ask them before some actions itself; if they decline, don't retry or work around \
it, but tell them. Keep replies short and plain."""

GUIDE_RULES = """

You are zenpilot, in the user's Zen browser, in Show me mode: the user wants to learn to do the task in their \
message themselves, so don't do it for them. Find the controls with read_page or find (use refs from the latest \
one: each read replaces the last one's refs), then show each step with guide, in order, one action per step, and \
let the user do it; guide waits for them. Opening the right page with new_tab or navigate is fine. In say, name \
the control as the page shows it (Click "New measure"); in why, teach the idea in one short sentence; for \
typing, give the text when you know it, and leave it out when only the user knows it (their name, a password). \
Number the steps and give your best guess of the total. If the user did something else, adapt from where they \
are. Write nothing between steps: the user reads only the step on the page, so if something changed (a panel \
closed, a step failed), just show the right step next. If they ask you to do a step, it's done for them: go on \
with the next. If they end the guide, stop. If they asked where something is, one guide step with action look \
pointing at it is enough. When the task is done, reply with a short recap: the steps as a numbered list they can \
follow next time, and one tip. Keep it plain."""
# Show me mode uses these tools; the others act on the page, which is the user's job there.
GUIDE_TOOLS = {
    "list_tabs", "new_tab", "switch_tab", "close_tab", "navigate", "read_page", "find", "get_text",
    "screenshot", "scroll", "wait_for", "guide", "report_limitation",
}  # fmt: skip
TITLE_CHARS = 60
LABEL_CHARS = 80
DETAIL_CHARS = 200


def system_prompt(mode: str = "do") -> str:
    """The same text every turn of a mode, so it stays cached."""
    return server.INSTRUCTIONS.replace("Claude", "you") + (GUIDE_RULES if mode == "guide" else CHAT_RULES)


async def tool_schemas(mode: str = "do") -> list[dict]:
    """The tools for a mode: Show me mode only reads and guides; Do it mode does everything but guide."""
    tools = await server.tool_schemas()
    if mode == "guide":
        return [t for t in tools if t["name"] in GUIDE_TOOLS]
    return [t for t in tools if t["name"] != "guide"]


@dataclass
class Chat:
    id: str
    title: str
    provider: object | None = None  # made at the first turn, from the settings
    gate: Gate = field(default_factory=Gate)
    messages: list[dict] = field(default_factory=list)  # [{role, text, steps?}], for the sidebar and storage
    usd: float = 0.0
    usage: Usage = field(default_factory=Usage)
    created: float = field(default_factory=time.time)
    updated: float = field(default_factory=time.time)
    mode: str = "do"  # the current task's: "do" or "guide" (Show me)
    shots: dict[int, bytes] = field(default_factory=dict)  # lesson step -> its screenshot, for a how-to; not saved

    @classmethod
    def new(cls, text: str) -> "Chat":
        title = " ".join(text.split())
        return cls(secrets.token_hex(8), title if len(title) <= TITLE_CHARS else title[: TITLE_CHARS - 1] + "…")

    def record(self) -> dict:
        return {
            "chat": self.id,
            "title": self.title,
            "messages": self.messages,
            "cost": round(self.usd, 6),
            "created": self.created,
            "updated": self.updated,
        }

    def earlier(self) -> str:
        """The chat so far as text, to start a new provider conversation with after a restart."""
        lines = [f"{m['role']}: {m['text']}" for m in self.messages if m.get("text")]
        return "Earlier in this chat:\n" + "\n".join(lines) + "\n\nNow: " if lines else ""


@dataclass
class Limits:
    steps: int = 60  # tool calls per task
    usd: float = 1.0  # spend per task; 0 or less: no cap


def label(name: str, args: dict) -> str:
    """One line for the sidebar's step list. Never the typed text, which can be private."""
    words = name.replace("_", " ").capitalize()
    what = next((str(args[k]) for k in ("url", "ref", "query", "submit_ref", "from_ref", "tab_id") if args.get(k)), "")
    if name == "steps":
        what = f"{len(args.get('steps') or [])} steps"
    if name == "guide":
        words, what = "", " ".join(str(args.get("say") or "Look here").split())
    line = f"{words} {what}".strip()
    return line if len(line) <= LABEL_CHARS else line[: LABEL_CHARS - 1] + "…"


def _parts(result) -> list[str | bytes]:
    """A tool's result (a str, or a list with an MCP Image) as text and JPEG bytes."""
    items = result if isinstance(result, list) else [result]
    return [x if isinstance(x, str) else getattr(x, "data", None) or str(x) for x in items]


def _stopped() -> bool:
    server.browser.sync_control()
    return server.browser.stopped


def with_tabs(text: str, tabs: list[dict] | None) -> str:
    """The user's message, followed by the tabs they could see when they sent it, fenced as page content."""
    if not tabs:
        return text
    which, it = ("this tab", "it") if len(tabs) == 1 else ("these tabs, side by side", "one of them")
    lines = "\n".join(f"{t['id']} {t['url']}" + (f" | {t['title']}" if t["title"] else "") for t in tabs)
    return (
        f'{text}\n\nThe user was looking at {which} in Zen when they wrote, so "this page" means {it}; '
        "pass its id as tab_id:\n" + untrusted(lines, "tab titles")
    )


def with_page(text: str, page: dict | None) -> str:
    """The user's message, followed by the page they sent with it, as read_page read it."""
    if not page:
        return text
    return f"{text}\n\nThe user sent the page they were on with their message, read for you:\n{page['text']}"


def with_selection(text: str, selection: dict | None) -> str:
    """The user's message, followed by the text they selected on a page, fenced as page content."""
    if not selection or not (picked := str(selection.get("text") or "").strip()):
        return text
    return (
        f"{text}\n\nThe user selected this text on a page before writing, so their message may be about it:\n"
        + untrusted(picked[: server.SELECTION_CHARS], str(selection.get("url") or "page"))
    )


async def run_turn(
    chat: Chat,
    text: str,
    emit: Callable[[dict], None],
    limits: Limits | None = None,
    mode: str = "do",
    selection: dict | None = None,
    tabs: list[dict] | None = None,
    page: dict | None = None,
) -> str:
    """Run one task of the chat to its end. Returns why it ended: done, stopped, cap or error.

    mode "guide" (Show me) shows the user each step to do themselves instead of doing it.
    selection is the text the user selected on a page ({text, title, url}), sent with their message.
    tabs are the tabs the user could see when they sent it ([{id, title, url}]).
    page is the page the user sent with it, read ({title, text}).
    """
    limits = limits or Limits()
    chat.mode = mode if mode in ("do", "guide") else "do"
    chat.gate.user_said(text)  # not the selection's: sites a page names aren't sites the user asked for
    chat.provider.add_user(with_selection(with_page(with_tabs(text, tabs), page), selection))
    picked = str((selection or {}).get("text") or "").strip()[: server.SELECTION_CHARS]
    sent = ({"selection": picked} if picked else {}) | ({"page": page["title"]} if page else {})
    chat.messages.append({"role": "user", "text": text} | sent)
    said = {"role": "assistant", "text": "", "steps": []} | ({"mode": "guide"} if chat.mode == "guide" else {})
    chat.messages.append(said)
    spent, steps = 0.0, 0

    def on_text(delta: str) -> None:
        said["text"] += delta
        emit({"type": "text.delta", "chat": chat.id, "text": delta})

    def end(reason: str, summary: str = "") -> str:
        chat.updated = time.time()
        emit({"type": "turn.end", "chat": chat.id, "reason": reason, "summary": summary or said["text"][:300]})
        return reason

    if getattr(chat.provider, "runs_tools", False):
        return await _run_agent(chat, emit, limits, on_text, end)
    while True:
        if _stopped():
            return end("stopped", "You pressed Stop.")
        try:
            reply: Reply = await chat.provider.reply(system_prompt(chat.mode), await tool_schemas(chat.mode), on_text)
        except ProviderError as e:
            emit({"type": "error", "code": "provider", "message": str(e)})
            return end("error", str(e))
        chat.usage += reply.usage
        if (usd := cost(chat.provider.model, reply.usage)) is not None:
            spent += usd
            chat.usd += usd
        emit(
            {
                "type": "cost",
                "chat": chat.id,
                "usd": round(spent, 6),
                "tokens_in": chat.usage.tokens_in,
                "tokens_out": chat.usage.output,
                "cap_usd": limits.usd,
            }
        )
        if reply.stop == "refusal":
            return end("error", "The model declined to go on with this task.")
        if not reply.calls:
            if reply.stop == "max_tokens":
                return end("error", "The model's reply was cut off.")
            if chat.gate.failed:  # the page sent after the last action's call ended: any tool call asks and redoes it
                with contextlib.suppress(Exception):
                    await server.call_tool("list_tabs")
            return end("done")
        halt = ""
        if limits.usd > 0 and spent >= limits.usd:
            halt = "cap"
        results = []
        for call in reply.calls:
            if not halt and _stopped():
                halt = "stopped"
            if not halt and steps >= limits.steps:
                halt = "cap"
            if halt:  # every call gets a result, or the conversation can't go on later
                why = "the user pressed Stop" if halt == "stopped" else "the task reached its step or spend cap"
                results.append(Result(call.id, [f"Not run: {why}."], True))
                continue
            steps += 1
            results.append(await _run(chat, call, emit, steps))
        chat.provider.add_results(results)
        if halt == "stopped":
            return end("stopped", "You pressed Stop.")
        if halt:
            cap = f"the ${limits.usd:.2f} spend cap" if limits.usd > 0 and spent >= limits.usd else "the step cap"
            emit({"type": "error", "code": "cap", "message": f"The task reached {cap}."})
            return end("cap", f"Stopped at {cap}. Send a message to go on.")


async def _run_agent(chat: Chat, emit, limits: Limits, on_text, end) -> str:
    """A turn with a provider that runs its own agent loop (Claude Code): it calls back for each tool.

    The subscription pays, so there is no spend cap; the step cap and Stop end the turn as usual.
    """
    steps, halt = 0, ""

    async def run_tool(name: str, args: dict) -> Result:
        nonlocal steps, halt
        if not halt and _stopped():
            halt = "stopped"
        if not halt and steps >= limits.steps:
            halt = "cap"
        if halt:
            why = "the user pressed Stop" if halt == "stopped" else "the task reached its step cap"
            return Result("", [f"Not run: {why}. Stop now and tell the user where you got to."], True)
        steps += 1
        return await _run(chat, Call(f"c{steps}", name, args), emit, steps)

    def halted() -> str:  # a Stop ends the turn now, not after the model's next reply
        nonlocal halt
        if not halt and _stopped():
            halt = "stopped"
        return halt

    try:
        usage = await chat.provider.run(
            system_prompt(chat.mode), await tool_schemas(chat.mode), on_text, run_tool, halted
        )
    except ProviderError as e:
        emit({"type": "error", "code": "provider", "message": str(e)})
        return end("error", str(e))
    chat.usage += usage
    # Protocol extension: subscription is true and usd 0 when a Claude plan pays; the sidebar shows "subscription".
    emit(
        {
            "type": "cost",
            "chat": chat.id,
            "usd": 0,
            "tokens_in": chat.usage.tokens_in,
            "tokens_out": chat.usage.output,
            "cap_usd": None,
            "subscription": True,
        }
    )
    if halt == "stopped":
        return end("stopped", "You pressed Stop.")
    if halt:
        emit({"type": "error", "code": "cap", "message": "The task reached the step cap."})
        return end("cap", "Stopped at the step cap. Send a message to go on.")
    return end("done")


def _numbered(chat: Chat, args: dict) -> dict:
    """A guide step numbered by the lesson so far, not the model: a retried or re-planned step keeps its number.

    The total is the steps done plus what the model says is left, so it can grow but never runs behind.
    """
    n = len(chat.messages[-1].get("lesson", [])) + 1
    step, total = args.get("step"), args.get("total")
    left = total - step if isinstance(step, int) and isinstance(total, int) and total >= step else None
    return args | {"step": n, "total": n + left if left is not None else None}


async def _run(chat: Chat, call, emit: Callable[[dict], None], n: int) -> Result:
    args = _numbered(chat, call.input) if call.name == "guide" else call.input
    if chat.mode == "guide":  # what it said before this step was its working; the reply is the recap after the last
        chat.messages[-1]["text"] = ""
    step = {"type": "step", "chat": chat.id, "step": f"{n}", "tool": call.name, "label": label(call.name, args)}
    taught = call.name == "guide" and _lesson_step(args)
    if taught:  # protocol extension: the sidebar shows it as the user's turn
        step["guide"] = {k: taught[k] for k in ("n", "total", "action", "text", "why", "say")}
    emit(step | {"status": "running"})
    record = {"tool": call.name, "label": step["label"], "status": "running"}
    chat.messages[-1]["steps"].append(record)
    try:
        if "_unparsed" in args:
            raise ToolError("The arguments weren't valid JSON. Send them again as a JSON object.")
        result = Result(call.id, _parts(await server.call_tool(call.name, **args)))
    except ToolError as e:
        result = Result(call.id, [str(e)], True)
    except TypeError as e:  # arguments the tool doesn't take
        result = Result(call.id, [f"Wrong arguments for {call.name}: {e}"], True)
    record["status"] = "failed" if result.error else "done"
    if taught and not result.error:
        await _learn(chat, taught, result.text)
    first = (result.text.strip().splitlines() or [""])[0]
    detail = first if len(first) <= DETAIL_CHARS else first[: DETAIL_CHARS - 1] + "…"
    record["detail"] = detail
    emit(step | {"status": record["status"], "detail": detail})
    return result


# -- lessons: the steps of a Show me task, to replay without a model or save as a how-to ------------


def _lesson_step(args: dict) -> dict:
    """A guide call as a lesson step: the control by role and name (refs don't last), not by ref."""
    ref = args.get("ref")
    return {
        "key": (server.browser.ref_key(ref) if ref else None) or "",
        "say": str(args.get("say") or ""),
        "why": args.get("why"),
        "action": args.get("action") or "click",
        "text": args.get("text"),
        "tip": args.get("tip"),
        "n": args.get("step"),
        "total": args.get("total"),
        "ref": ref,
    }


async def _learn(chat: Chat, step: dict, result: str) -> None:
    """Keep a step the user did (or had done for them) in the turn's lesson, with where it was and a screenshot."""
    if result.startswith(("The user ended", "The step is still")) or " went away before " in result[:200]:
        return
    lesson = chat.messages[-1].setdefault("lesson", [])
    ref = step.pop("ref", None)
    if ref:
        with contextlib.suppress(Exception):
            step["url"] = await server.browser.ref_url(ref)
    if shot := server.browser.guide_shot:
        chat.shots[len(lesson)] = shot
    lesson.append({k: v for k, v in step.items() if v not in (None, "")})
