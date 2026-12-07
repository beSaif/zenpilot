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
from .providers import Call, ProviderError, Reply, Result, Usage, cost

CHAT_RULES = """

You are zenpilot, working in the user's Zen browser for them, from the zenpilot sidebar. Do the task in their \
message with the tools, then reply with a short summary: what you did, and the answer if they asked a question. \
The user wants it done without them: don't ask for confirmation, and only ask a question when you can't go on \
without their answer; otherwise pick the sensible option and say in the summary what you chose. Depending on \
their settings, zenpilot may ask them before some actions itself; if they decline, don't retry or work around \
it, but tell them. Keep replies short and plain."""

TITLE_CHARS = 60
LABEL_CHARS = 80
DETAIL_CHARS = 200


def system_prompt() -> str:
    """The same text every turn, so it stays cached."""
    return server.INSTRUCTIONS.replace("Claude", "you") + CHAT_RULES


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
    line = f"{words} {what}".strip()
    return line if len(line) <= LABEL_CHARS else line[: LABEL_CHARS - 1] + "…"


def _parts(result) -> list[str | bytes]:
    """A tool's result (a str, or a list with an MCP Image) as text and JPEG bytes."""
    items = result if isinstance(result, list) else [result]
    return [x if isinstance(x, str) else getattr(x, "data", None) or str(x) for x in items]


def _stopped() -> bool:
    server.browser.sync_control()
    return server.browser.stopped


async def run_turn(chat: Chat, text: str, emit: Callable[[dict], None], limits: Limits | None = None) -> str:
    """Run one task of the chat to its end. Returns why it ended: done, stopped, cap or error."""
    limits = limits or Limits()
    chat.gate.user_said(text)
    chat.provider.add_user(text)
    chat.messages.append({"role": "user", "text": text})
    said = {"role": "assistant", "text": "", "steps": []}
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
            reply: Reply = await chat.provider.reply(system_prompt(), await server.tool_schemas(), on_text)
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

    try:
        usage = await chat.provider.run(system_prompt(), await server.tool_schemas(), on_text, run_tool, lambda: halt)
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


async def _run(chat: Chat, call, emit: Callable[[dict], None], n: int) -> Result:
    step = {"type": "step", "chat": chat.id, "step": f"{n}", "tool": call.name, "label": label(call.name, call.input)}
    emit(step | {"status": "running"})
    record = {"tool": call.name, "label": step["label"], "status": "running"}
    chat.messages[-1]["steps"].append(record)
    try:
        if "_unparsed" in call.input:
            raise ToolError("The arguments weren't valid JSON. Send them again as a JSON object.")
        result = Result(call.id, _parts(await server.call_tool(call.name, **call.input)))
    except ToolError as e:
        result = Result(call.id, [str(e)], True)
    except TypeError as e:  # arguments the tool doesn't take
        result = Result(call.id, [f"Wrong arguments for {call.name}: {e}"], True)
    record["status"] = "failed" if result.error else "done"
    first = (result.text.strip().splitlines() or [""])[0]
    detail = first if len(first) <= DETAIL_CHARS else first[: DETAIL_CHARS - 1] + "…"
    record["detail"] = detail
    emit(step | {"status": record["status"], "detail": detail})
    return result
