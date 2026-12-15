"""`zenpilot chat "task"`: the chat's agent loop in a terminal, for developers. Not for end users.

Keys come from ANTHROPIC_API_KEY or OPENAI_API_KEY. The effect gate is on, as in the sidebar; approvals
and questions are asked here (or answered by --yes / --no). --json prints the events as JSON lines, and
--script plays a JSON file of replies instead of a model (see providers.Scripted), for tests and benches.
"""

import json
import os
import sys

from .. import server
from ..safety import load_config
from . import config
from .asker import Terminal
from .loop import Chat, Limits, run_turn
from .main import finish_task, prepare, scope
from .providers import ProviderError, Scripted, make


def _printer(as_json: bool):
    def emit(ev: dict) -> None:
        if as_json:
            print(json.dumps(ev), flush=True)
            return
        kind = ev["type"]
        if kind == "text.delta":
            print(ev["text"], end="", flush=True)
        elif kind == "step" and ev["status"] != "running":
            mark = "ok" if ev["status"] == "done" else "FAILED"
            print(f"\n  [{ev['step']}] {ev['label']}: {mark}" + (f" - {ev.get('detail')}" if ev.get("detail") else ""))
        elif kind == "cost":
            pass  # summed up at the end
        elif kind == "error":
            print(f"\nerror ({ev['code']}): {ev['message']}")
        elif kind == "turn.end":
            print(f"\n\n[{ev['reason']}]")

    return emit


async def chat(args) -> int:
    as_json = args.json
    out = (lambda line: print(json.dumps({"type": "log", "text": line}), flush=True)) if as_json else print
    asker = Terminal(auto=True if args.yes else False if args.no else None, out=out)
    prepare(asker, app="the terminal")
    cfg = load_config()
    settings = config.load()
    for key in ("provider", "model", "base_url"):
        if getattr(args, key):
            settings[key] = getattr(args, key)
    if args.script:
        with open(args.script) as f:
            provider = Scripted(json.load(f))
    else:
        keys = {"anthropic": os.environ.get("ANTHROPIC_API_KEY"), "openai": os.environ.get("OPENAI_API_KEY")}
        try:
            provider = make(settings, keys)
        except ProviderError as e:
            if str(e) == "no_key":
                sys.exit("zenpilot: set ANTHROPIC_API_KEY (or OPENAI_API_KEY with --provider openai)")
            sys.exit(f"zenpilot: {e}")
    server.set_zen(*config.zen(settings, cfg))
    server.set_scope(scope(args.task))
    c = Chat.new(args.task)
    c.provider = provider
    server.set_gate(c.gate)
    limits = Limits(
        args.steps or int(settings["step_cap"]), args.spend if args.spend is not None else settings["spend_cap_usd"]
    )
    emit = _printer(as_json)
    try:
        reason = await run_turn(c, args.task, emit, limits, "guide" if getattr(args, "guide", False) else "do")
    finally:
        await finish_task()
        await server.browser.close()
    summary = {
        "type": "summary",
        "reason": reason,
        "approvals": len(asker.approvals),
        "approved": [f"{a['method']} {a['origin']}{a['path']}" for a in asker.approvals],
        "questions": len(asker.asked),
        "stopped_requests": c.gate.stopped,
        "usd": round(c.usd, 4),
        "tokens_in": c.usage.tokens_in,
        "tokens_out": c.usage.output,
        "steps": sum(len(m.get("steps") or []) for m in c.messages),
        "answer": c.messages[-1]["text"],
    }
    if as_json:
        print(json.dumps(summary), flush=True)
    else:
        print(
            f"{summary['steps']} steps, {summary['approvals']} approvals, ${summary['usd']:.4f} "
            f"({summary['tokens_in']} tokens in, {summary['tokens_out']} out)"
        )
    return 0 if reason == "done" else 1
