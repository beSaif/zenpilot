"""`zenpilot chat-engine`: the sidebar's long-lived chat engine, serving the host over a unix socket.

One per user (flock). The host starts it detached, so it outlives the native host that Firefox kills
with the extension's port, and its BiDi session is always ended cleanly. It exits after IDLE_MINUTES
with no sidebar and no task. The wire protocol is docs/design/protocol.md; the socket, token and lock
files are enginesock's, which the host shares.
"""

import asyncio
import hmac
import importlib.metadata
import json
import os
import secrets
import signal
import sys
import time
from contextlib import suppress

from .. import enginesock, handover, report, server
from ..browser import orphaned
from ..gate import urls
from ..safety import domain_of, load_config
from ..zen import ZenError, launch, port_open, quit_keys
from . import config, lesson
from .asker import Sidebar
from .loop import Chat, Limits, run_turn
from .providers import ProviderError, make
from .storage import Store

PROTOCOL = (1, 1)  # versions of docs/design/protocol.md this engine speaks
IDLE_MINUTES = 30
LINE_LIMIT = 16 * 1024 * 1024
CALL_SECONDS = 24 * 3600  # the chat has no MCP client to give up after 60 s
QUEUE_SECONDS = handover.RELEASE_IDLE_SECONDS + 15  # an idle MCP holder lets go after RELEASE_IDLE_SECONDS
TAKEOVER_SECONDS = 60  # a take-over no task follows ends after this long, so MCP clients aren't refused for good
SELECTION_SECONDS = 4  # past this, the sidebar offers no selection rather than wait for Zen
PAGE_SECONDS = 15  # a page the user sent is worth waiting for: Zen may have just restarted to read it


def version() -> str:
    try:
        return importlib.metadata.version("zenpilot")
    except importlib.metadata.PackageNotFoundError:
        return "0"


def _parts(v: str) -> tuple[int, ...]:
    return tuple(int(x) if x.isdigit() else 0 for x in v.split(".")[:3])


# -- the engine ---------------------------------------------------------------


class Client:
    def __init__(self, writer: asyncio.StreamWriter):
        self.writer = writer
        self.seen = time.monotonic()

    def send(self, msg: dict) -> None:
        if not self.writer.is_closing():
            self.writer.write((json.dumps(msg) + "\n").encode())


class Engine:
    def __init__(self):
        self.clients: list[Client] = []
        self.keys: dict = {}
        self.host = ""
        self.detected: str | None = None  # the profile the sidebar runs in, as the host found it
        self.settings = config.load()
        self.chats: dict[str, Chat] = {}
        self.peeks: set[asyncio.Task] = set()  # selection.get reads still running
        self.running: str | None = None
        self.task: asyncio.Task | None = None
        self.take_over_timer: asyncio.Task | None = None  # _end_unused_take_over, after a take-over
        self.waiting: dict[str, asyncio.Future] = {}  # question and approval ids -> their answers
        self.approvals: set[str] = set()  # the ids in waiting that are approval cards
        self.active = time.monotonic()
        self.done = asyncio.Event()

    # -- state shared with server.py

    def busy(self) -> bool:
        """For the handover: a turn runs, a question or approval waits, or the user has it paused."""
        return bool(self.running or self.waiting or server.browser.paused)

    def approving(self) -> bool:
        """For the handover: an approval card waits. The gate holds no request meanwhile (it failed it),
        but its redo needs this session's tabs."""
        return bool(self.approvals)

    def zen(self) -> tuple[str | None, int]:
        try:
            cfg = load_config()
        except (OSError, ValueError):
            return self.detected, config.CHAT_PORT
        return config.zen(self.settings, cfg, self.detected)

    def store(self) -> Store:
        return Store(self.keys.get("storage"))

    # -- out

    def emit(self, msg: dict) -> None:
        for c in list(self.clients):
            c.send(msg)

    def state(self) -> dict:
        server.browser.sync_control()  # a Stop pressed in Claude Code
        held = server.browser.connected and {"kind": "chat", "pid": os.getpid()}
        if not held:
            with suppress(OSError):
                h = handover.holder(self.zen()[1])
                held = h and {"kind": h["kind"], "pid": h["pid"]}
        return {
            "type": "state",
            "paused": server.browser.paused,
            "stopped": server.browser.stopped,
            "holder": held or None,
            "running": self.running,
        }

    def _recent(self) -> Client | None:
        return max(self.clients, key=lambda c: c.seen, default=None)

    async def _wait(self, kind: str, msg: dict, timeout: float):
        """Send a question or approval to the latest sidebar and wait for its answer: None if none came in
        time, ... if no sidebar is left to answer."""
        client = self._recent()
        if client is None:
            return ...
        ident = secrets.token_hex(4)
        fut = asyncio.get_running_loop().create_future()
        self.waiting[ident] = fut
        if kind == "approval":
            self.approvals.add(ident)
        client.send(msg | {kind: ident, "chat": self.running})
        try:
            return await asyncio.wait_for(fut, timeout)
        except TimeoutError:
            return None
        finally:
            self.waiting.pop(ident, None)
            self.approvals.discard(ident)

    async def question(self, text: str, kind: str, choices: list[str], timeout: float):
        return await self._wait(
            "question", {"type": "question", "text": text, "kind": kind, "choices": choices}, timeout
        )

    async def approval(self, card: dict, timeout: float):
        answer = await self._wait("approval", {"type": "approval", **card}, timeout)
        return answer if answer in (None, ...) else bool(answer)

    # -- in

    async def handle(self, client: Client, msg: dict) -> None:
        kind, ident = msg.get("type"), msg.get("id")
        client.seen = self.active = time.monotonic()

        def ok():
            client.send({"type": "ok", "re": ident})

        def error(code: str, message: str):
            client.send({"type": "error", "re": ident, "code": code, "message": message})

        if kind == "keys":
            self.keys = {k: msg.get(k) for k in ("anthropic", "openai", "storage")}
        elif kind == "hello":
            lo, hi = (msg.get("versions") or [1, 1])[:2]
            common = min(hi, PROTOCOL[1])
            if common < max(lo, PROTOCOL[0]):
                return error("version", f"This engine speaks protocol {PROTOCOL}; the extension {lo}-{hi}.")
            profile, port = self.zen()
            client.send(
                {
                    "type": "hello",
                    "re": ident,
                    "version": common,
                    "engine": version(),
                    "host": self.host,
                    "profile": profile,
                    "port": port,
                    "remote": port_open(port),
                    "provider": self.settings["provider"],
                    "model": self.settings["model"],
                    "has_key": self._has_key(),
                }
            )
            client.send(self.state())
        elif kind == "chat.send":
            mode = "guide" if msg.get("mode") == "guide" else "do"
            selection = msg.get("selection") if isinstance(msg.get("selection"), dict) else None
            page = msg.get("page") if isinstance(msg.get("page"), dict) else None
            await self._send(client, ident, msg.get("chat"), str(msg.get("text") or ""), mode, selection, page)
        elif kind == "selection.get":  # the text the user selected in Zen and the tab they're on, for their message
            task = asyncio.create_task(self._selection(client, ident))  # not awaited: Zen may be slow
            self.peeks.add(task)
            task.add_done_callback(self.peeks.discard)
        elif kind == "guide.replay":  # a Show me chat's lesson again, without a model; practice: from memory
            chat = self.chats.get(str(msg.get("chat")))
            if chat is None or not lesson.latest(chat):
                return error("internal", "This chat has no lesson to replay.")
            await self._send(client, ident, chat.id, "", "replay-practice" if msg.get("practice") else "replay")
        elif kind == "guide.export":  # save the lesson as a how-to with screenshots
            chat = self.chats.get(str(msg.get("chat")))
            try:
                if chat is None:
                    raise ValueError("Open the chat again to save its how-to.")
                path = await asyncio.to_thread(lesson.howto, chat)
            except (ValueError, OSError) as e:
                return error("internal", str(e))
            client.send({"type": "ok", "re": ident, "path": str(path)})
        elif kind in ("chat.stop", "chat.pause", "chat.resume"):
            server.browser.press_button(kind.removeprefix("chat."))
            ok()
            self.emit(self.state())
        elif kind == "takeover":
            try:
                await server.browser.take_over(self.zen()[1])
                ok()
                if self.take_over_timer:
                    self.take_over_timer.cancel()
                self.take_over_timer = asyncio.create_task(self._end_unused_take_over(self.task))
            except Exception as e:
                error("busy", str(e))
            self.emit(self.state())
        elif kind in ("answer", "approve"):
            key, value = ("question", msg.get("value")) if kind == "answer" else ("approval", msg.get("allow"))
            if (fut := self.waiting.get(str(msg.get(key)))) and not fut.done():
                fut.set_result(value)
            ok()
        elif kind == "settings.get":
            client.send({"type": "settings", "re": ident, "values": self.settings})
        elif kind == "settings.set":
            self.settings = config.save(msg.get("values") or {})
            client.send({"type": "settings", "re": ident, "values": self.settings})
        elif kind == "key.set":  # the host stores keys; without one (a developer's setup) the engine keeps it in memory
            self.keys[str(msg.get("provider"))] = msg.get("key")
            ok()
        elif kind == "chats.list":
            client.send({"type": "chats", "re": ident, "items": self.store().list()})
        elif kind == "chats.get":
            chat = self.chats.get(str(msg.get("chat")))
            record = chat.record() if chat else self.store().load(str(msg.get("chat")))
            if record is None:
                return error("internal", "No such chat.")
            client.send({"type": "chat", "re": ident, "chat": record["chat"], "messages": record["messages"]})
        elif kind == "chats.delete":
            chat = str(msg.get("chat"))
            try:
                self.store().delete(chat)
            except ValueError as e:
                return error("internal", str(e))
            for c in list(self.chats) if chat == "*" else [chat]:
                if c != self.running:
                    self.chats.pop(c, None)
            ok()
        elif kind == "feedback":  # "Didn't work": save a report on the chat for the developers
            chat = self.chats.get(str(msg.get("chat")))
            record = chat.record() if chat else self.store().load(str(msg.get("chat")))
            if record is None:
                return error("internal", "No such chat.")
            about = f"{self.settings['provider']} {self.settings['model']}"
            text = report.flagged(record, str(msg.get("note") or ""), load_config().audit_log, about)
            try:
                path = report.save_flagged(load_config().report_dir, record["chat"], text)
            except OSError as e:
                return error("internal", f"Couldn't save the report: {e}")
            client.send({"type": "ok", "re": ident, "path": str(path)})
        elif kind == "zen.restart":
            if self.running:
                return error("busy", "A task is running; restart Zen when it's done.")
            profile, port = self.zen()
            if not profile:  # never guess: a guess opens some other window
                return error("internal", "Couldn't tell which Zen profile the sidebar is in. Run `zenpilot launch`.")
            try:
                stuck = not server.browser.connected and await orphaned(port)
                await asyncio.to_thread(lambda: launch(profile, port, lambda q: True, front=True, restart=stuck))
                ok()
            except ZenError as e:
                error("internal", str(e))
        elif kind == "helper.update":
            error("internal", "The helper updates itself through zenpilot-host.")
        else:
            error("internal", f"Unknown message type: {kind}")

    async def _end_unused_take_over(self, task: asyncio.Task | None) -> None:
        """A take-over ends with the task that follows it (finish_task), or here if none started."""
        await asyncio.sleep(TAKEOVER_SECONDS)
        if self.task is task and not self.running:
            server.browser.end_take_over()
            self.emit(self.state())

    def _has_key(self) -> bool:
        try:
            make(self.settings, self.keys)
            return True
        except ProviderError:
            return False

    async def _selection(self, client: Client, ident) -> None:
        found, tabs = None, []
        if not self.running:
            end = time.monotonic() + SELECTION_SECONDS
            with suppress(Exception):  # nothing to offer: Zen is busy, slow or gone
                found = await asyncio.wait_for(server.page_selection(*self.zen()), SELECTION_SECONDS)
            with suppress(Exception):  # the same for the tab, whatever became of the selection
                tabs = await asyncio.wait_for(server.tabs_in_view(*self.zen()), max(0.5, end - time.monotonic()))
        client.send({"type": "selection", "re": ident, "selection": found, "page": tabs[0] if tabs else None})

    async def _send(
        self,
        client: Client,
        ident,
        chat_id,
        text: str,
        mode: str = "do",
        selection: dict | None = None,
        page: dict | None = None,
    ) -> None:
        if self.running and self.task and server.browser.stopped:  # New chat after Stop: let the old task wind down
            with suppress(TimeoutError):
                await asyncio.wait_for(asyncio.shield(self.task), 5)
        if self.running:
            client.send({"type": "error", "re": ident, "code": "busy", "message": "A task is running."})
            return
        if not server.browser.connected and await orphaned(self.zen()[1]):  # the sidebar offers to restart Zen
            message = f"Zen needs a restart before zenpilot can use it. Quit it ({quit_keys()}), open it and try again."
            client.send({"type": "error", "re": ident, "code": "stuck", "message": message})
            return
        if self.running:  # another sidebar's message started one meanwhile
            client.send({"type": "error", "re": ident, "code": "busy", "message": "A task is running."})
            return
        chat = self.chats.get(chat_id) if chat_id else None
        if chat_id and chat is None and (record := self.store().load(chat_id)):
            chat = Chat(record["chat"], record["title"], messages=record["messages"], usd=record.get("cost", 0))
            chat.created = record.get("created", chat.created)
        chat = chat or Chat.new(text)
        if chat.provider is None and not mode.startswith("replay"):  # a replay needs no model
            try:
                chat.provider = make(self.settings, self.keys)
            except ProviderError as e:
                code = "no_key" if str(e) == "no_key" else "provider"
                message = "Add an API key in the settings first." if code == "no_key" else str(e)
                client.send({"type": "error", "re": ident, "code": code, "message": message})
                return
            text = chat.earlier() + text
        with suppress(OSError):
            held = handover.holder(self.zen()[1])
            if held and held["pid"] != os.getpid():  # the sidebar offers to take over
                self.emit(self.state())
                who = {"kind": held.get("kind"), "pid": held["pid"]}
                message = f"{handover.name(held.get('kind'))} is using Zen right now."
                client.send({"type": "error", "re": ident, "code": "held", "message": message, "holder": who})
                return
        self.chats[chat.id] = chat
        self.running = chat.id
        client.send({"type": "chat.started", "re": ident, "chat": chat.id, "title": chat.title})
        self.task = asyncio.create_task(self._run(chat, text, mode, selection, page))

    async def _run(
        self, chat: Chat, text: str, mode: str = "do", selection: dict | None = None, page: dict | None = None
    ) -> None:
        profile, port = self.zen()
        server.set_zen(profile, port)
        ask = self.settings["ask_before"]  # "nothing" (hands-off), "sending" or "sites" (new sites and sending)
        server.set_any_site(ask != "sites")
        server.set_scope(scope(text) if ask == "sites" else None)
        chat.gate.tabs.clear()
        chat.gate.failed.clear()
        chat.gate.last = None
        server.set_gate(None if ask == "nothing" else chat.gate)
        server.set_chat(chat.id)
        server.browser.sync_control()  # a Stop pressed in Claude Code, which this process may not have seen
        if server.browser.stopped:  # a new message after Stop means go on, for every zenpilot
            server.browser.stopped = False
        self.emit(self.state())
        limits = Limits(int(self.settings["step_cap"]), float(self.settings["spend_cap_usd"]))
        try:
            if mode.startswith("replay"):
                await lesson.replay(chat, self.emit, mode == "replay-practice", limits)
            else:
                tabs = []
                wait = SELECTION_SECONDS if page is None else PAGE_SECONDS
                with suppress(Exception):  # Zen busy, slow or gone: the message goes without them
                    tabs = await asyncio.wait_for(server.tabs_in_view(profile, port), wait)
                if page is not None:
                    page = await read_sent_page(page, tabs)
                await run_turn(chat, text, self.emit, limits, mode, selection=selection, tabs=tabs, page=page)
        except Exception as e:  # a zenpilot bug: tell the sidebar, keep serving
            print(f"zenpilot chat-engine: turn failed: {e!r}", file=sys.stderr)
            self.emit({"type": "error", "code": "internal", "message": f"Something went wrong in zenpilot ({e})."})
            self.emit({"type": "turn.end", "chat": chat.id, "reason": "error"})
        finally:
            server.set_chat(None)
            await finish_task()
            if self.settings.get("save_chats"):
                with suppress(OSError):
                    self.store().save(chat.record())
            self.running = None
            self.emit(self.state())

    async def serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        client = None
        try:
            first = json.loads(await asyncio.wait_for(reader.readline(), 10) or b"{}")
            token = enginesock.read_token()
            if first.get("type") != "auth" or not hmac.compare_digest(str(first.get("token", "")), token):
                return
            self.host = str(first.get("host") or "")
            if isinstance(first.get("profile"), str):
                self.detected = first["profile"]
            if self.host and _parts(version()) < _parts(self.host):  # a newer host restarts an idle engine
                if not self.busy():
                    self.done.set()
                    return
                writer.write(
                    (
                        json.dumps({"type": "error", "code": "busy", "message": "Update after this task."}) + "\n"
                    ).encode()
                )
            client = Client(writer)
            self.clients.append(client)
            while line := await reader.readline():
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                if isinstance(msg, dict):
                    await self.handle(client, msg)
        except (TimeoutError, ValueError, OSError, asyncio.IncompleteReadError, enginesock.SocketDirError):
            pass
        finally:
            if client in self.clients:
                self.clients.remove(client)
                self.active = time.monotonic()
                for fut in self.waiting.values():  # nobody left to answer: OS popups take over
                    if not self.clients and not fut.done():
                        fut.set_result(...)
            writer.close()

    async def idle(self) -> None:
        while not self.done.is_set():
            await asyncio.sleep(30)
            if not self.clients and not self.busy() and time.monotonic() - self.active > IDLE_MINUTES * 60:
                self.done.set()


async def read_sent_page(page: dict, tabs: list[dict]) -> dict:
    """The page the user sent with their message ({id, title, url} from selection.get): {title, text}.

    Without an id (Zen had no remote control when they sent it, and restarted since) it's the tab in view.
    text is its outline as read_page gives it, fenced as page content, or why it couldn't be read.
    """
    shown = tabs[0] if tabs and not page.get("id") else {}
    tab_id = str(page.get("id") or shown.get("id") or "")
    title = str(page.get("title") or page.get("url") or shown.get("title") or shown.get("url") or "")
    if not tab_id:
        return {"title": title, "text": "[zenpilot couldn't find the tab the user was on]"}
    try:
        text = await server.call_tool("read_page", tab_id=tab_id)
    except Exception as e:  # closed, blocked, or the user declined the site
        text = f"[zenpilot couldn't read the page: {e}]"
    return {"title": title, "text": text if isinstance(text, str) else ""}


def scope(text: str) -> set[str]:
    """The sites a message names, which a task may use (with the open tabs' sites) without asking again."""
    found = set()
    for u in urls(text):
        if d := domain_of(u if "://" in u else f"https://{u}"):
            found.add(d)
    return found


def prepare(asker, agent: str = "zenpilot", app: str = "the sidebar") -> None:
    """Set server.py up to run in this process for the chat."""
    server.set_agent(agent, app)
    server.set_asker(asker)
    server.set_call_seconds(CALL_SECONDS)
    server.browser.kind = "chat"
    server.browser.queue_wait = QUEUE_SECONDS
    server.browser.guide_shots = True


async def finish_task() -> None:
    """End of a chat task: the gate's intercept goes, the report is told, a take-over ends."""
    server.set_gate(None)
    server.set_scope(None)
    server.set_any_site(False)
    with suppress(Exception):
        await server.browser.gate_tabs()
    with suppress(Exception):
        await server.browser.guide_off()  # a step the task left on the page
    with suppress(Exception):
        await server.browser.unmark(done=True)
    server.finish_task()
    server.browser.end_take_over()


async def run() -> int:
    lock = enginesock.take_lock()  # held for the process's life
    if lock is None:
        print("zenpilot chat-engine: already running", file=sys.stderr)
        return 0
    enginesock.write_token()
    engine = Engine()
    prepare(Sidebar(engine))
    server.browser.busy_hook = engine.busy
    server.browser.held_hook = engine.approving
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, engine.done.set)
    with suppress(ValueError):
        signal.signal(signal.SIGHUP, signal.SIG_IGN)
    sock = enginesock.bind()
    srv = await asyncio.start_unix_server(engine.serve, sock=sock, limit=LINE_LIMIT)
    idle = asyncio.create_task(engine.idle())
    try:
        await engine.done.wait()
    finally:
        idle.cancel()
        srv.close()
        if engine.task and not engine.task.done():
            engine.task.cancel()  # not Stop, which would reach every zenpilot
            with suppress(BaseException):
                await asyncio.wait_for(engine.task, 10)
        with suppress(Exception):
            await asyncio.wait_for(server.browser.close(), 5)  # never leave Zen's session open
        with suppress(OSError):
            enginesock.socket_path().unlink()
    return 0


def serve() -> int:
    """`zenpilot chat-engine`: run the engine until it's idle or told to stop."""
    # Detached from the host: no terminal, so output goes nowhere; errors go to a log next to the socket.
    if not sys.stderr or not sys.stderr.isatty():
        with suppress(OSError, enginesock.SocketDirError):
            enginesock.secure_dir(enginesock.engine_dir())
            sys.stderr = open(enginesock.engine_dir() / "engine.log", "a", buffering=1)  # noqa: SIM115
    return asyncio.run(run())
