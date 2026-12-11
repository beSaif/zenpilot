"""One zenpilot process for test_handover_live.py: runs tools in-process, driven by JSON lines on stdin.

Each line is {"id", ...} with one of "tool" (and "args"), "set" ({"kind", "idle"}) or "press" (a badge
button); the reply is {"id", "s" (seconds taken), "ok" or "error"}. {"quit": true} or SIGTERM ends the
session cleanly, so Zen takes new ones.
"""

import asyncio
import json
import signal
import sys
import time

from zenpilot import handover, server


async def run(cmd: dict):
    if "tool" in cmd:
        return await server.call_tool(cmd["tool"], **cmd.get("args", {}))
    if "set" in cmd:
        server.browser.kind = cmd["set"].get("kind", server.browser.kind)
        handover.RELEASE_IDLE_SECONDS = cmd["set"].get("idle", handover.RELEASE_IDLE_SECONDS)
        return "set"
    return server.browser.press_button(cmd["press"])


async def main() -> None:
    loop = asyncio.get_running_loop()
    done, tasks = asyncio.Event(), set()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, done.set)
    reader = asyncio.StreamReader()
    await loop.connect_read_pipe(lambda: asyncio.StreamReaderProtocol(reader), sys.stdin)

    async def handle(cmd: dict) -> None:
        start = time.monotonic()
        try:
            reply = {"ok": str(await run(cmd))}
        except Exception as e:  # ToolError carries the message the client would see
            reply = {"error": str(e)}
        print(json.dumps({"id": cmd["id"], "s": round(time.monotonic() - start, 2), **reply}), flush=True)

    async def read() -> None:
        while line := await reader.readline():
            cmd = json.loads(line)
            if cmd.get("quit"):
                break
            task = asyncio.create_task(handle(cmd))
            tasks.add(task)
            task.add_done_callback(tasks.discard)
        done.set()

    reading = asyncio.create_task(read())
    try:
        await done.wait()
    finally:
        reading.cancel()
        for task in list(tasks):
            task.cancel()
        await server.browser.close()


asyncio.run(main())
