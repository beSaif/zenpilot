"""Where the chat engine listens, and the checks around it (protocol.md, "Engine socket, token and keys").

Shared by the native host, which connects, and the chat engine, which binds. Same-user processes are
trusted; the checks keep other users and a planted symlink out.
"""

import fcntl
import os
import secrets
import socket
import stat
import tempfile
from pathlib import Path

from . import safety

MAX_SOCKET_PATH = 100  # sun_path is 104 bytes on macOS, 108 on Linux


class SocketDirError(Exception):
    """The socket's folder is someone else's, or a symlink: refuse to use it."""


def engine_dir() -> Path:
    return safety.STATE_DIR / "engine"


def token_path() -> Path:
    return engine_dir() / "token"


def lock_path() -> Path:
    return engine_dir() / "engine.lock"


def socket_path() -> Path:
    """STATE_DIR/engine/engine.sock, or $TMPDIR/zenpilot-$UID/engine.sock when that is too long."""
    path = engine_dir() / "engine.sock"
    if len(os.fsencode(path)) <= MAX_SOCKET_PATH:
        return path
    return Path(tempfile.gettempdir()) / f"zenpilot-{os.getuid()}" / "engine.sock"


def secure_dir(path: Path) -> Path:
    """Create path at 0700 if missing; raise SocketDirError unless it is a real folder owned by this user."""
    try:
        path.mkdir(mode=0o700, parents=True)
    except FileExistsError:
        pass
    st = os.lstat(path)
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        raise SocketDirError(f"{path} is not a plain folder (a symlink?), so zenpilot won't use it")
    if st.st_uid != os.getuid():
        raise SocketDirError(f"{path} belongs to another user, so zenpilot won't use it")
    if st.st_mode & 0o077:
        os.chmod(path, 0o700)
    return path


def connect(timeout: float = 5) -> socket.socket:
    """A connected socket to the engine. OSError if nothing listens; SocketDirError if the folder is wrong."""
    path = socket_path()
    secure_dir(path.parent)
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        s.connect(str(path))
    except OSError:
        s.close()
        raise
    s.settimeout(None)
    return s


def bind() -> socket.socket:
    """For the engine: a listening socket at socket_path(), replacing a stale one. Call with the lock held."""
    path = socket_path()
    secure_dir(path.parent)
    path.unlink(missing_ok=True)
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.bind(str(path))
    os.chmod(path, 0o600)
    s.listen()
    return s


def write_token() -> str:
    """For the engine: a new 32-byte token in a 0600 file."""
    secure_dir(engine_dir())
    token = secrets.token_hex(32)
    fd = os.open(token_path(), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(token)
    os.chmod(token_path(), 0o600)
    return token


def read_token() -> str:
    path = token_path()
    st = os.lstat(path)
    if stat.S_ISLNK(st.st_mode) or st.st_uid != os.getuid():
        raise SocketDirError(f"{path} is a symlink or another user's file")
    return path.read_text().strip()


def take_lock():
    """For the engine: an open lock file holding the flock, with our pid in it; None if another engine has it."""
    secure_dir(engine_dir())
    f = open(lock_path(), "a+")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        f.close()
        return None
    f.seek(0)
    f.truncate()
    f.write(str(os.getpid()))
    f.flush()
    return f


def running_pid() -> int | None:
    """Pid of the engine holding the lock, or None if no engine runs."""
    try:
        f = open(lock_path())
    except OSError:
        return None
    with f:
        try:
            fcntl.flock(f, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            text = f.read().strip()
            return int(text) if text.isdigit() else 0
        fcntl.flock(f, fcntl.LOCK_UN)
    return None
