"""Several zenpilot processes sharing one live Zen: handover, Stop across processes, and the queue's order.

Each process is tests/peer.py, which runs the tools in-process, so a holder lets go after a 2 s idle
instead of 30 s. They share a temp config and state, never yours. Needs Zen on ZENPILOT_TEST_PORT, like
test_integration.py; scripts/live-test.sh starts one: scripts/live-test.sh . -k handover
"""

import asyncio
import functools
import http.server
import json
import os
import re
import socket
import sys
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
PORT = int(os.environ.get("ZENPILOT_TEST_PORT", "0"))  # conftest skips these without it
PROFILE = os.environ.get("ZENPILOT_TEST_PROFILE", "zp-test-live")


def _zen_running() -> bool:
    with socket.socket() as s:
        return s.connect_ex(("127.0.0.1", PORT)) == 0


pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not _zen_running(), reason=f"no test Zen on 127.0.0.1:{PORT} (run scripts/live-test.sh)"),
]


class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


@pytest.fixture
def site():
    httpd = http.server.ThreadingHTTPServer(
        ("127.0.0.1", 0), functools.partial(Quiet, directory=str(ROOT / "tests" / "fixture"))
    )
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://localhost:{httpd.server_address[1]}"
    httpd.shutdown()


class Peer:
    """A zenpilot process, as Claude Code's or the chat engine's would be."""

    def __init__(self, name: str, env: dict):
        self.name, self.env, self.next, self.replies = name, env, 0, {}

    async def start(self, **settings):
        self.proc = await asyncio.create_subprocess_exec(
            sys.executable, str(ROOT / "tests" / "peer.py"), env=self.env,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        )  # fmt: skip
        self.reading = asyncio.create_task(self._read())
        await self.do(set=settings)
        return self

    async def _read(self):
        while line := await self.proc.stdout.readline():
            reply = json.loads(line)
            self.replies.pop(reply["id"]).set_result(reply)

    def send(self, **cmd) -> asyncio.Future:
        self.next += 1
        fut = self.replies[self.next] = asyncio.get_running_loop().create_future()
        self.proc.stdin.write((json.dumps({"id": self.next, **cmd}) + "\n").encode())
        return fut

    async def do(self, **cmd) -> dict:
        return await asyncio.wait_for(self.send(**cmd), 60)

    async def tool(self, name: str, **args) -> dict:
        return await self.do(tool=name, args=args)

    async def quit(self):
        if self.proc.returncode is None:
            self.proc.stdin.write(b'{"quit": true}\n')
            try:
                await asyncio.wait_for(self.proc.wait(), 10)
            except TimeoutError:
                self.proc.terminate()  # still ends its session: peer.py closes it on SIGTERM
                await self.proc.wait()
        self.reading.cancel()


def holder(state: Path) -> dict:
    return json.loads((state / f"holder-{PORT}.json").read_text())


async def test_processes_hand_zen_over_share_stop_and_wait_in_order(site, tmp_path):
    state = tmp_path / "state"
    config = tmp_path / "config.toml"
    config.write_text(
        f'allowlist = ["localhost"]\nport = {PORT}\nprofile = "{PROFILE}"\nprompts = false\nauto_launch = false\n'
        f'audit_log = "{tmp_path / "audit.jsonl"}"\n'
    )
    env = {k: v for k, v in os.environ.items() if k not in ("CLAUDECODE", "ZENPILOT_DESKTOP")}
    env |= {"ZENPILOT_CONFIG": str(config), "ZENPILOT_STATE": str(state)}
    peers = []

    async def peer(name, **settings):
        p = await Peer(name, env).start(**settings)
        peers.append(p)
        return p

    tab = None
    try:
        a = await peer("a", kind="Claude Code")
        b = await peer("b", kind="chat", idle=2)
        url = f"{site}/page2.html"

        # A holds Zen; B, asking while A works on a task, waits 10 s and is told who holds it.
        opened = await a.tool("new_tab", url=url, outline=False)
        tab = re.search(r"Opened tab (t\d+)", opened["ok"]).group(1)
        assert holder(state)["kind"] == "Claude Code" and holder(state)["profile"] == PROFILE
        busy = await b.tool("list_tabs")
        assert busy["error"].startswith("Claude Code is using Zen.") and 9 <= busy["s"] < 15, busy
        print(f"\nB refused after {busy['s']} s: {busy['error'][:60]}")

        # Once A has been idle long enough, it hands Zen over to the one waiting, and the tab keeps its id.
        await a.do(set={"idle": 2})
        handed = await b.tool("list_tabs")
        assert handed["s"] < 6, handed
        assert re.search(rf"{tab}.* {re.escape(url)} \|", handed["ok"]), handed
        assert holder(state)["kind"] == "chat"
        print(f"B got Zen after {handed['s']} s, tab {tab} kept its id")

        # Stop pressed elsewhere (A isn't holding: as the sidebar's Stop) ends B's call within about a second.
        waiting = b.send(tool="wait_for", args={"text": "never on the page", "timeout_ms": 20000, "tab_id": tab})
        await asyncio.sleep(1)
        assert (await a.do(press="stop"))["ok"] == "True"
        ended = await asyncio.wait_for(waiting, 10)
        assert "pressed Stop" in ended["error"] and ended["s"] < 4, ended
        print(f"B's 20 s wait ended by A's Stop after {ended['s']} s")
        # Each client hears STOPPED once: A before even waiting for Zen, B at its next call.
        told_a = await a.tool("list_tabs")
        assert "pressed Stop" in told_a["error"] and told_a["s"] < 1, told_a
        told_b = await b.tool("list_tabs")
        assert "pressed Stop" in told_b["error"], told_b
        # With prompts off, B's next call means the user agreed to go on: for every process.
        assert "ok" in await b.tool("list_tabs")
        assert json.loads((state / "control.json").read_text())["stopped"] is False
        assert "ok" in await a.tool("list_tabs")  # waits for B to let go, then goes on

        # A queue: C and D both wait for A; the one that came first gets Zen first, then the other.
        c = await peer("c", kind="Claude Desktop", idle=2)
        d = await peer("d", kind="MCP", idle=2)
        first = c.send(tool="list_tabs")
        await asyncio.sleep(0.5)
        second = d.send(tool="list_tabs")
        done = []
        for fut, who in ((first, "c"), (second, "d")):
            fut.add_done_callback(lambda f, who=who: done.append((who, f.result())))
        await asyncio.wait_for(asyncio.gather(first, second), 30)
        assert [who for who, _ in done] == ["c", "d"], done
        assert all("ok" in reply for _, reply in done), done
        assert holder(state)["kind"] == "MCP"
        print("queue order:", [(who, reply["s"]) for who, reply in done])
    finally:
        if tab:
            await peers[-1].tool("close_tab", tab_id=tab)
        for p in peers:
            await p.quit()
