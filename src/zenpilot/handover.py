"""Sharing one Zen between zenpilot processes, through files in STATE_DIR.

Firefox allows one BiDi session per Zen, and every MCP client (Claude Desktop, each Claude Code
session) and the sidebar's chat engine runs its own zenpilot. These files let them take turns:

- control.json: the user's Stop and Pause, which reach every process, and a take-over by one of them.
- holder-{port}.json: who holds Zen's session on that port. A record whose pid is dead is stale.
- queue-{port}/{pid}: who waits for it, served in order.

A Stop or Pause from before this process started is ignored: restarting Claude clears a Stop, as before.
"""

import fcntl
import json
import os
import time
from contextlib import contextmanager, suppress

from . import safety

FORMAT = 1  # of every file here; a file with another format is ignored
POLL_SECONDS = 1  # how often a holder reads control state and the queue
QUEUE_WAIT_SECONDS = 10  # how long a process waits in the queue before it says who holds Zen
RELEASE_IDLE_SECONDS = 30  # an MCP holder lets a waiting process in once it has had no call this long
NO_RECONNECT_SECONDS = 3  # after letting go, a holder waits this long before taking Zen again
STARTED = time.time()

# What a holder's kind is called in messages. Unknown kinds are other MCP clients.
NAMES = {"chat": "The zenpilot sidebar", "Claude Desktop": "Claude Desktop", "Claude Code": "Claude Code"}


def default_kind() -> str:
    """Which client started this process, as far as its environment tells."""
    if safety.desktop():
        return "Claude Desktop"
    if os.environ.get("CLAUDECODE") == "1":
        return "Claude Code"
    return "MCP"


def name(kind: str | None) -> str:
    return NAMES.get(kind or "", "Another MCP client")


def alive(pid: object) -> bool:
    if not isinstance(pid, int) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:  # someone else's process: alive
        return True
    return True


def _load(name: str) -> dict:
    data = safety.load_state(name)
    return data if isinstance(data, dict) and data.get("v") == FORMAT else {}


@contextmanager
def _locked():
    """Serialise read-modify-writes of control.json between processes."""
    safety.STATE_DIR.mkdir(parents=True, exist_ok=True)
    with open(safety.STATE_DIR / "control.lock", "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


# -- control state ------------------------------------------------------------


def control() -> dict:
    """{"stopped", "paused", "taken_over_by"} as this process should see them."""
    data = _load("control")
    fresh = data.get("at", 0) >= STARTED
    taker = data.get("taken_over_by")
    if not (isinstance(taker, dict) and alive(taker.get("pid"))):
        taker = None
    return {
        "stopped": fresh and data.get("stopped") is True,
        "paused": fresh and data.get("paused") is True,
        "taken_over_by": taker,
    }


def update_control(**changes) -> dict:
    """Change stopped, paused or taken_over_by for every process. Returns the new state."""
    with _locked():
        data = _load("control")
        if {"stopped", "paused"} & changes.keys():  # pressed now: what this process sees becomes everyone's
            at, state = time.time(), control()
        else:  # an older process's Stop stays, though this one ignores it
            at, state = data.get("at", 0), {k: data.get(k) for k in ("stopped", "paused", "taken_over_by")}
        safety.save_state("control", {"v": FORMAT, "at": at, **state, **changes})
    return control()


def taken_over(port: int) -> dict | None:
    """The take-over of Zen on port by another process, if one is on."""
    taker = control()["taken_over_by"]
    if taker and taker.get("port") == port and taker.get("pid") != os.getpid():
        return taker
    return None


def take_over(port: int, kind: str, until_task_end: bool = True) -> None:
    update_control(taken_over_by={"pid": os.getpid(), "kind": kind, "port": port, "until_task_end": until_task_end})


def end_take_over() -> None:
    """End this process's take-over, if it has one."""
    taker = control()["taken_over_by"]
    if taker and taker.get("pid") == os.getpid():
        update_control(taken_over_by=None)


# -- holder record ------------------------------------------------------------


def holder(port: int) -> dict | None:
    """Who holds Zen on port: {pid, kind, profile, port, since}, or None if nobody (or a dead process) does."""
    data = _load(f"holder-{port}")
    return data if alive(data.get("pid")) else None


def claim(port: int, kind: str, profile: str | None) -> None:
    record = {"v": FORMAT, "pid": os.getpid(), "kind": kind, "profile": profile, "port": port, "since": time.time()}
    safety.save_state(f"holder-{port}", record)


def unclaim(port: int) -> None:
    if _load(f"holder-{port}").get("pid") == os.getpid():
        with suppress(OSError):
            (safety.STATE_DIR / f"holder-{port}.json").unlink()


# -- queue --------------------------------------------------------------------


def _queue(port: int):
    return safety.STATE_DIR / f"queue-{port}"


def join(port: int, kind: str) -> None:
    folder = _queue(port)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / str(os.getpid())).write_text(json.dumps({"v": FORMAT, "kind": kind, "since": time.time()}))


def leave(port: int) -> None:
    with suppress(OSError):
        (_queue(port) / str(os.getpid())).unlink()


def waiting(port: int) -> list[int]:
    """The pids waiting for Zen on port, first served first: a take-over's, then in the order they came."""
    entries = []
    with suppress(OSError):
        for f in _queue(port).iterdir():
            if not f.name.isdigit():
                continue
            pid = int(f.name)
            if not alive(pid):
                with suppress(OSError):
                    f.unlink()
                continue
            try:
                since = json.loads(f.read_text()).get("since", 0)
            except (OSError, ValueError):
                since = 0
            entries.append((since, pid))
    order = [pid for _, pid in sorted(entries)]
    taker = control()["taken_over_by"]
    if taker and taker.get("port") == port and taker.get("pid") in order:
        order.remove(taker["pid"])
        order.insert(0, taker["pid"])
    return order


def others_waiting(port: int) -> bool:
    return any(pid != os.getpid() for pid in waiting(port))


def my_turn(port: int) -> bool:
    """Whether this process is first in the queue and nobody holds Zen."""
    order = waiting(port)
    return bool(order) and order[0] == os.getpid() and holder(port) is None
