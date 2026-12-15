"""Native messaging host: relays between the sidebar extension and the chat engine (protocol.md).

Zen starts it through the manifest in Mozilla's folder with argv [path, manifest, extension id], in
Zen's process group, and closes stdin when the extension's port goes away. It starts the engine
detached when none runs, so the engine outlives it. It is the only reader of the keychain.
A Dock-launched Zen gives it a thin PATH, so it uses absolute paths and puts the system folders first.
"""

import base64
import itertools
import json
import os
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import enginesock, keychain, safety, zen

NAME = "zenpilot"
EXTENSION_ID = "sidebar@zenpilot.codesaif.dev"
LAUNCHER = "zenpilot-host"  # the console script Zen runs; see pyproject.toml and packaging/
MAX_MESSAGE = 1024 * 1024  # Firefox's limit for a message from the host
CHUNK_BYTES = 3 * 240_000  # a multiple of 3, so each slice's base64 has no padding; ~960 KB encoded
ENGINE_WAIT = 10
SYSTEM_PATH = "/usr/bin:/bin:/usr/sbin:/sbin"


def version() -> str:
    from importlib.metadata import version

    return version(NAME)


# --- framing -------------------------------------------------------------------------------------


def read_message(stream) -> dict | None:
    """One native message from stream, or None at end of input."""
    head = stream.read(4)
    if len(head) < 4:
        return None
    (n,) = struct.unpack("@I", head)
    data = stream.read(n)
    if len(data) < n:
        return None
    return json.loads(data)


_chunk_ids = itertools.count(1)


def frames(msg: dict) -> list[bytes]:
    """msg as native-messaging frames: one, or chunks of ≤ 1 MB each when it is bigger."""
    data = json.dumps(msg, separators=(",", ":"), ensure_ascii=False).encode()
    if len(data) + 4 <= MAX_MESSAGE:
        return [struct.pack("@I", len(data)) + data]
    of = f"h{next(_chunk_ids)}"
    slices = [data[i : i + CHUNK_BYTES] for i in range(0, len(data), CHUNK_BYTES)]
    out = []
    for seq, piece in enumerate(slices):
        chunk = {"type": "chunk", "of": of, "seq": seq, "last": seq == len(slices) - 1}
        chunk["data"] = base64.b64encode(piece).decode()
        out += frames(chunk)
    return out


def write_message(stream, msg: dict) -> None:
    for frame in frames(msg):
        stream.write(frame)
    stream.flush()


def join_base64(pieces: list[str]) -> bytes:
    """The bytes of chunk slices. Works whether the sender base64'd each slice or sliced the base64."""
    if all(len(p) % 4 == 0 for p in pieces):
        return b"".join(base64.b64decode(p, validate=True) for p in pieces)
    return base64.b64decode("".join(pieces), validate=True)


class Joiner:
    """Puts chunked messages back together; other messages pass through."""

    def __init__(self) -> None:
        self.parts: dict[str, dict[int, str]] = {}

    def add(self, msg: dict) -> dict | None:
        """The whole message once it's complete, else None. ValueError for a broken chunk series."""
        if msg.get("type") != "chunk":
            return msg
        try:
            of, seq, data = str(msg["of"]), int(msg["seq"]), msg["data"]
        except (KeyError, TypeError, ValueError):
            raise ValueError("a chunk needs of, seq and data") from None
        parts = self.parts.setdefault(of, {})
        parts[seq] = data
        if not msg.get("last"):
            return None
        del self.parts[of]
        if sorted(parts) != list(range(len(parts))):
            raise ValueError(f"chunks of {of} are missing some parts")
        return json.loads(join_base64([parts[i] for i in range(len(parts))]))


# --- manifest ------------------------------------------------------------------------------------


def manifest_dir() -> Path:
    if zen.MAC:
        return Path.home() / "Library/Application Support/Mozilla/NativeMessagingHosts"
    return Path.home() / ".mozilla/native-messaging-hosts"


def manifest_path(name: str = NAME) -> Path:
    return manifest_dir() / f"{name}.json"


def manifest(path: Path, name: str = NAME, extension: str = EXTENSION_ID) -> dict:
    return {
        "name": name,
        "description": "zenpilot helper for the sidebar",
        "path": str(path),
        "type": "stdio",
        "allowed_extensions": [extension],
    }


def register(path: Path, name: str = NAME, extension: str = EXTENSION_ID) -> Path:
    """Write the manifest that lets Zen start path for the extension. Returns the manifest's path."""
    if not path.is_absolute() or not os.access(path, os.X_OK):
        raise ValueError(f"{path} isn't an absolute path to a program, so Zen couldn't start it")
    target = manifest_path(name)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".tmp")
    tmp.write_text(json.dumps(manifest(path, name, extension), indent=2) + "\n")
    tmp.replace(target)
    return target


def unregister(name: str = NAME) -> bool:
    try:
        manifest_path(name).unlink()
        return True
    except FileNotFoundError:
        return False


def registered(name: str = NAME) -> dict | None:
    try:
        return json.loads(manifest_path(name).read_text())
    except (OSError, ValueError):
        return None


def temporary_install() -> bool:
    """Whether this zenpilot runs from uvx's cache, which can vanish: no stable path to register."""
    cache = Path(os.environ.get("UV_CACHE_DIR", "~/.cache/uv")).expanduser().resolve()
    return Path(sys.prefix).resolve().is_relative_to(cache)


def launcher() -> Path | None:
    """The zenpilot-host next to this zenpilot (not resolved, so uv's ~/.local/bin link survives upgrades)."""
    if temporary_install():
        return None
    for folder in (Path(os.path.abspath(sys.argv[0])).parent, Path(sys.executable).parent):
        if os.access(path := folder / LAUNCHER, os.X_OK):
            return path
    return None


# --- which browser and profile -------------------------------------------------------------------


def _parent(pid: int) -> tuple[int, str] | None:
    """(parent pid, command) of a process."""
    if zen.MAC:
        try:
            out = subprocess.run(["/bin/ps", "-o", "ppid=,comm=", "-p", str(pid)], capture_output=True, text=True)
        except OSError:
            return None
        fields = out.stdout.strip().split(None, 1)
        return (int(fields[0]), fields[1]) if len(fields) == 2 else None
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
        comm = Path(f"/proc/{pid}/comm").read_text().strip()
    except OSError:
        return None
    return int(stat.rsplit(")", 1)[1].split()[1]), comm  # fields after "(comm)": state, ppid, ...


def browser_pid(start: int | None = None) -> int | None:
    """The Zen (or Firefox) this host runs under: the nearest browser among its ancestors, past shims."""
    pid = start or os.getppid()
    for _ in range(12):
        if pid <= 1 or (found := _parent(pid)) is None:
            return None
        ppid, command = found
        if zen._is_browser(command):
            return pid
        pid = ppid
    return None


def _locked_profile(pid: int) -> Path | None:
    """The profile folder whose .parentlock the browser holds open (macOS)."""
    try:
        out = subprocess.run(["/usr/sbin/lsof", "-Fn", "-p", str(pid)], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    for line in out.stdout.splitlines():
        if line.startswith("n") and line.endswith("/.parentlock"):
            return Path(line[1 : -len("/.parentlock")])
    return None


def profile_of(pid: int) -> str | None:
    """The name of the profile the browser pid has open: its lock file, matched against profiles.ini."""
    profiles = zen._profiles()
    if zen.MAC and (folder := _locked_profile(pid)):
        for name, path in profiles.items():
            if path.resolve() == folder.resolve():
                return name
    return next((name for name, path in profiles.items() if zen.holder(path) == pid), None)


def _port_holder(port: int) -> int | None:
    try:
        if zen.MAC:
            return zen._mac_browser_holding(port)
        listeners = zen._linux_listeners(port, Path("/proc"))
        return zen._linux_browser_holding(set(listeners), Path("/proc")) if listeners else None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def detect() -> dict:
    """The browser and profile the sidebar runs in, and whether that Zen has remote control on the chat port."""
    pid = browser_pid()
    profile = profile_of(pid) if pid else None
    try:
        name, port = safety.chat_target(safety.load_config(), profile)
    except (OSError, ValueError):
        name, port = profile, safety.CHAT_PORT
    holder = _port_holder(port)
    if holder and pid and holder != pid:
        print(
            f"zenpilot-host: port {port} is held by another Zen (pid {holder}), not this one ({pid})", file=sys.stderr
        )
    return {
        "profile": profile,
        "chat_profile": name,
        "browser_pid": pid,
        "port": port,
        "remote": bool(pid and holder == pid),
    }


# --- engine --------------------------------------------------------------------------------------


def engine_command() -> list[str]:
    """The same interpreter and package as this host, running `zenpilot chat-engine`."""
    cmd = [sys.executable, "-I", "-m", "zenpilot", "chat-engine"]
    return cmd + ["--fake"] if os.environ.get("ZENPILOT_FAKE_ENGINE") == "1" else cmd


def start_engine() -> subprocess.Popen:
    """Start the engine detached: its own session, so Zen ending the host's process group spares it."""
    return subprocess.Popen(
        engine_command(),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
        cwd="/",
    )


def connect_engine(wait: float | None = None):
    """A socket to the engine, starting one if none answers. None if it doesn't come up in time."""
    try:
        return enginesock.connect()
    except enginesock.SocketDirError:
        raise
    except OSError:
        pass
    proc = start_engine()
    deadline, exited = time.monotonic() + (wait or ENGINE_WAIT), None
    while time.monotonic() < deadline:
        try:
            return enginesock.connect()
        except OSError:
            pass
        if proc.poll() is not None:  # failed, or lost the lock to another engine that's coming up
            exited = exited or time.monotonic()
            if time.monotonic() - exited > 2:
                break
        time.sleep(0.1)
    return None


# --- relay ---------------------------------------------------------------------------------------


class Host:
    def __init__(self, inp, out) -> None:
        self.inp, self.out = inp, out
        self.out_lock = threading.Lock()
        self.engine_lock = threading.RLock()
        self.sock = None
        self.heard = False  # the engine has sent something on this connection
        self.retried = False
        self.pending: list[dict] = []  # sent before the engine's first reply; replayed if it restarts
        self.info: dict = {}

    def send(self, msg: dict) -> None:
        with self.out_lock:
            write_message(self.out, msg)

    def error(self, re, code: str, message: str) -> None:
        self.send({"type": "error", **({"re": re} if re is not None else {}), "code": code, "message": message})

    def run(self) -> None:
        self.info = detect()
        joiner = Joiner()
        try:
            while (frame := read_message(self.inp)) is not None:
                try:
                    msg = joiner.add(frame)
                except ValueError as e:
                    self.error(None, "internal", str(e))
                    continue
                if isinstance(msg, dict):
                    self.handle(msg)
        finally:
            self.close()

    def handle(self, msg: dict) -> None:
        kind, id = msg.get("type"), msg.get("id")
        if kind == "key.set":
            return self.set_key(msg)
        if kind == "helper.update":
            threading.Thread(target=self.update, args=(id,), daemon=True).start()
            return
        with self.engine_lock:
            if self.sock is None and not self.open():
                why = "zenpilot's chat engine didn't start. Run `zenpilot doctor` in a terminal to see why."
                return self.error(id, "no_engine", why)
            if not self.heard:
                self.pending.append(msg)
            self._write(msg)

    def _write(self, msg: dict) -> None:
        try:
            self.sock.sendall((json.dumps(msg) + "\n").encode())
        except OSError:
            pass  # the reader sees the connection end

    def open(self) -> bool:
        try:
            sock = connect_engine()
        except enginesock.SocketDirError as e:
            print(f"zenpilot-host: {e}", file=sys.stderr)
            return False
        if sock is None:
            return False
        try:
            auth = {"type": "auth", "token": enginesock.read_token(), "host": version()}
            # Not in protocol.md: what the host found out, since only it can see which Zen started it.
            auth |= {k: self.info.get(k) for k in ("profile", "browser_pid")}
            sock.sendall((json.dumps(auth) + "\n").encode())
            sock.sendall((json.dumps(self.keys()) + "\n").encode())
        except (OSError, enginesock.SocketDirError) as e:
            print(f"zenpilot-host: couldn't authenticate to the engine: {e}", file=sys.stderr)
            sock.close()
            return False
        self.sock, self.heard = sock, False
        threading.Thread(target=self.read_engine, args=(sock,), daemon=True).start()
        return True

    def keys(self) -> dict:
        try:
            return keychain.keys_message()
        except keychain.KeychainError as e:
            print(f"zenpilot-host: couldn't read the keychain: {e}", file=sys.stderr)
            return {"type": "keys", **{p: None for p in keychain.PROVIDERS}, "storage": None}

    def read_engine(self, sock) -> None:
        try:
            with sock.makefile("rb") as f:
                for line in f:
                    try:
                        msg = json.loads(line)
                    except ValueError:
                        continue
                    self.heard = True
                    self.pending.clear()
                    self.send(msg)
        except (OSError, ValueError):
            pass  # closed under us: run() ending, or the engine going away
        with self.engine_lock:
            if sock is not self.sock:
                return
            sock.close()
            self.sock = None
            if not self.heard and not self.retried:
                # Closed before answering: a bad token, or an older engine stepping aside for this host.
                self.retried = True
                deadline = time.monotonic() + 5
                while enginesock.running_pid() is not None and time.monotonic() < deadline:
                    time.sleep(0.1)
                if self.open():
                    for msg in self.pending:
                        self._write(msg)
                    return
        for msg in self.pending:
            if msg.get("id") is not None:
                self.error(msg["id"], "no_engine", "zenpilot's chat engine closed the connection")
        if self.heard or self.retried:
            # The extension reconnects, which starts a new host and, if needed, a new engine.
            self.error(None, "no_engine", "zenpilot's chat engine stopped")
            self.exit()

    def exit(self) -> None:
        os._exit(0)  # from the reader thread, while the main thread waits on stdin

    def set_key(self, msg: dict) -> None:
        provider, key, id = msg.get("provider"), msg.get("key"), msg.get("id")
        if provider not in keychain.PROVIDERS or not (key is None or isinstance(key, str)):
            return self.error(id, "provider", f"zenpilot doesn't know the provider {provider!r}")
        try:
            keychain.put(provider, key)
        except keychain.KeychainError as e:
            return self.error(id, "internal", f"Couldn't save the key: {e}")
        with self.engine_lock:
            if self.sock is not None:
                self._write(self.keys())
        self.send({"type": "ok", "re": id})

    def update(self, id) -> None:
        from . import updater

        try:
            updater.update()
            self.send({"type": "ok", "re": id})
        except updater.UpdateError as e:
            self.error(id, "internal", str(e))

    def close(self) -> None:
        with self.engine_lock:
            if self.sock is not None:
                self.sock.close()
                self.sock = None


def main() -> None:
    """Entry point for the zenpilot-host launcher. Ignores Zen's arguments (manifest path, extension id)."""
    os.environ["PATH"] = SYSTEM_PATH + (":" + os.environ["PATH"] if os.environ.get("PATH") else "")
    out = sys.stdout.buffer
    sys.stdout = sys.stderr  # stdout is the native-messaging channel; a stray print would break it
    Host(sys.stdin.buffer, out).run()


if __name__ == "__main__":
    main()
