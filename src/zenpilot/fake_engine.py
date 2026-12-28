"""A stand-in chat engine for testing the host and the extension: `zenpilot chat-engine --fake`.

Speaks protocol.md over the engine socket (token, keys, hello, an echoing chat) with no model and no
browser. Logs each connection's messages, with keys masked, to STATE_DIR/engine/fake-engine.log.
"""

import json
import os
import signal
import socket
import sys
import threading
import time

from . import enginesock, safety, zen

IDLE_EXIT = 600  # seconds with no connection


def _log(entry: dict) -> None:
    with (enginesock.engine_dir() / "fake-engine.log").open("a") as f:
        f.write(json.dumps({"t": round(time.time(), 3), **entry}) + "\n")


class Fake:
    def __init__(self) -> None:
        self.token = enginesock.write_token()
        self.keys: dict = {}
        self.clients = 0
        self.last = time.monotonic()
        self.lock = threading.Lock()

    def serve(self, conn: socket.socket) -> None:
        with self.lock:
            self.clients += 1
        try:
            self.talk(conn)
        finally:
            with self.lock:
                self.clients -= 1
                self.last = time.monotonic()
            conn.close()

    def talk(self, conn: socket.socket) -> None:
        f = conn.makefile("rwb")

        def send(msg: dict) -> None:
            _log({"sent": msg})
            f.write((json.dumps(msg) + "\n").encode())
            f.flush()

        try:
            auth = json.loads(f.readline() or b"{}")
        except ValueError:
            auth = {}
        if auth.get("type") != "auth" or auth.get("token") != self.token:
            _log({"refused": "bad token"})
            return
        host = {k: v for k, v in auth.items() if k != "token"}
        _log({"auth": host})
        for line in f:
            msg = json.loads(line)
            kind, id = msg.get("type"), msg.get("id")
            if kind == "keys":
                self.keys = msg
                _log({"keys": {k: (v and "***") for k, v in msg.items() if k != "type"}})
                continue
            _log({"got": msg})
            if kind == "hello":
                versions = msg.get("versions") or [1, 1]
                if not versions[0] <= 1 <= versions[-1]:
                    send({"type": "error", "re": id, "code": "version", "message": "this engine speaks version 1"})
                    continue
                try:
                    profile, port = safety.chat_target(safety.load_config(), host.get("profile"))
                except (OSError, ValueError):
                    profile, port = host.get("profile"), safety.CHAT_PORT
                send(
                    {
                        "type": "hello",
                        "re": id,
                        "version": 1,
                        "engine": "fake",
                        "host": host.get("host"),
                        "profile": profile,
                        "port": port,
                        "remote": zen.port_open(port),
                        "provider": "anthropic" if self.keys.get("anthropic") else None,
                        "model": "claude-sonnet-5-5",
                        "has_key": bool(self.keys.get("anthropic") or self.keys.get("openai")),
                    }
                )
            elif kind == "chat.send":
                send({"type": "chat.started", "re": id, "chat": "c1", "title": str(msg.get("text"))[:40]})
                send({"type": "text.delta", "chat": "c1", "text": f"echo: {msg.get('text')}"})
                send({"type": "turn.end", "chat": "c1", "reason": "done"})
            elif kind == "fake.big":  # a reply over 1 MB, to exercise the host's chunking
                send(
                    {
                        "type": "chat",
                        "re": id,
                        "chat": "big",
                        "messages": [{"role": "assistant", "text": "x" * 3_000_000}],
                    }
                )
            elif id is not None:
                send({"type": "ok", "re": id})


def serve() -> int:
    lock = enginesock.take_lock()
    if lock is None:
        return 0  # another engine runs
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    fake = Fake()
    server = enginesock.bind()
    server.settimeout(5)
    _log({"started": os.getpid(), "socket": str(enginesock.socket_path())})
    try:
        while True:
            try:
                conn, _ = server.accept()
            except TimeoutError:
                if fake.clients == 0 and time.monotonic() - fake.last > IDLE_EXIT:
                    return 0
                continue
            threading.Thread(target=fake.serve, args=(conn,), daemon=True).start()
    finally:
        server.close()
        enginesock.socket_path().unlink(missing_ok=True)
        lock.close()
