"""Minimal WebDriver BiDi client: command/response matching and event listeners."""

import asyncio
import itertools
import json
import sys
from collections.abc import Callable
from contextlib import suppress

import websockets

# Zen keeps a session whose socket closes before it answered session.new or session.end, and then refuses
# every other session until it restarts. So sessions are ended here, in tasks no caller's timeout cancels.
_ending: set[asyncio.Task] = set()


async def settle(timeout: float = 3) -> None:
    """Wait for the sessions still being ended: before the process exits, which would orphan them."""
    if _ending:
        await asyncio.wait(_ending, timeout=timeout)


async def ready(port: int) -> bool:
    """Whether the Zen on port would take a new session now. True too if it can't be asked."""
    try:
        async with asyncio.timeout(5), websockets.connect(f"ws://127.0.0.1:{port}/session", ping_interval=None) as ws:
            await ws.send(json.dumps({"id": 1, "method": "session.status", "params": {}}))
            return json.loads(await ws.recv())["result"]["ready"]
    except (OSError, KeyError, ValueError, TimeoutError, websockets.WebSocketException):
        return True


class BiDiError(Exception):
    """An error response from the browser, e.g. error="no such node"."""

    def __init__(self, error: str, message: str):
        super().__init__(f"{error}: {message}")
        self.error = error
        self.message = message


class BiDi:
    def __init__(self, url: str):
        self.url = url
        self._ws = None
        self._ids = itertools.count(1)
        self._pending: dict[int, asyncio.Future] = {}
        self._listeners: list[tuple[str, Callable[[dict], bool], asyncio.Future]] = []
        self._handlers: dict[str, list[Callable[[dict], None]]] = {}
        self._reader: asyncio.Task | None = None
        self._closing = False

    @property
    def _open(self) -> bool:
        return self._reader is not None and not self._reader.done()

    @property
    def connected(self) -> bool:
        return self._open and not self._closing

    async def connect(self, capabilities: dict | None = None) -> dict:
        """Open the socket and create a session. Returns session.new's result."""
        # websockets sends no Origin header, which the remote agent requires.
        self._ws = await websockets.connect(self.url, max_size=None, ping_interval=None)
        self._reader = asyncio.create_task(self._read_loop())
        new = asyncio.create_task(self.send("session.new", {"capabilities": capabilities or {}}))
        try:
            return await asyncio.shield(new)
        except BiDiError:  # refused: there is no session to end
            await self._ws.close()
            raise
        except BaseException:  # cancelled, say by a caller's timeout: Zen may still start the session
            self._end(new)
            raise

    async def close(self) -> None:
        """End the session and close. If Zen is slow to answer, that goes on after this returns."""
        if self.connected:
            await asyncio.wait({self._end()}, timeout=2)

    def _end(self, new: asyncio.Task | None = None) -> asyncio.Task:
        """End the session, once session.new (if it's still running) is answered, and only then close."""
        self._closing = True

        async def end() -> None:
            try:
                if new:
                    with suppress(TimeoutError):
                        await new
                await self.send("session.end")
            except (BiDiError, ConnectionError, TimeoutError):
                pass
            finally:
                await self._ws.close()

        task = asyncio.create_task(end())
        _ending.add(task)
        task.add_done_callback(_ending.discard)
        return task

    async def send(self, method: str, params: dict | None = None, timeout: float = 30) -> dict:
        if not self._open:
            raise ConnectionError("not connected to the browser")
        id_ = next(self._ids)
        fut = asyncio.get_running_loop().create_future()
        self._pending[id_] = fut
        try:
            await self._ws.send(json.dumps({"id": id_, "method": method, "params": params or {}}))
            return await asyncio.wait_for(fut, timeout)
        finally:
            self._pending.pop(id_, None)

    def expect(self, method: str, predicate: Callable[[dict], bool] = lambda p: True) -> asyncio.Future:
        """Future resolving with the params of the next matching event.

        Register it *before* triggering the action that emits the event. Cancel it
        if you stop waiting; cancelled futures are dropped on the next event.
        """
        fut = asyncio.get_running_loop().create_future()
        self._listeners.append((method, predicate, fut))
        return fut

    def on(self, method: str, handler: Callable[[dict], None]) -> None:
        """Call handler(params) on every event of this method, for as long as the connection lasts."""
        self._handlers.setdefault(method, []).append(handler)

    async def _read_loop(self) -> None:
        try:
            async for raw in self._ws:
                try:
                    self._dispatch(json.loads(raw))
                except Exception as e:  # a bug in one event's handler mustn't cost the connection, and so the session
                    print(f"zenpilot: couldn't handle a message from Zen: {e!r}", file=sys.stderr)
        except websockets.ConnectionClosed:
            pass
        finally:
            err = ConnectionError("connection to the browser closed")
            for fut in [*self._pending.values(), *(f for _, _, f in self._listeners)]:
                if not fut.done():
                    fut.set_exception(err)
            self._listeners.clear()

    def _dispatch(self, msg: dict) -> None:
        if msg.get("type") == "event":
            method, params = msg["method"], msg["params"]
            for handler in self._handlers.get(method, []):
                handler(params)
            keep = []
            for listener in self._listeners:
                m, pred, fut = listener
                if fut.done():
                    continue
                if m == method and pred(params):
                    fut.set_result(params)
                else:
                    keep.append(listener)
            self._listeners = keep
            return
        fut = self._pending.get(msg.get("id"))
        if fut is None or fut.done():
            return
        if msg.get("type") == "error":
            fut.set_exception(BiDiError(msg.get("error", "unknown error"), msg.get("message", "")))
        else:
            fut.set_result(msg.get("result", {}))
