"""zenpilot only talks to the remote agent on its port if the user's own Zen holds that port."""

import subprocess

import pytest

from zenpilot import zen
from zenpilot.zen import ZenError, check_listener

PORT = 9222


@pytest.fixture
def linux(tmp_path, monkeypatch):
    """A fake /proc on Linux, with the port open. Add processes and listening sockets with the helpers."""
    me = tmp_path.stat().st_uid  # the files below are ours, so their owner stands for this user
    monkeypatch.setattr(zen, "MAC", False)
    monkeypatch.setattr(zen.sys, "platform", "linux")
    monkeypatch.setattr(zen, "port_open", lambda port: True)
    monkeypatch.setattr(zen.os, "getuid", lambda: me, raising=False)
    monkeypatch.delenv(zen.TRUST_PORT, raising=False)
    # Symlinks need privileges on some systems: a file holding the link's target stands in for one.
    monkeypatch.setattr(zen.os, "readlink", lambda p: open(p).read())
    proc = tmp_path / "proc"
    (proc / "net").mkdir(parents=True)
    rows = ["  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode"]

    def listen(inode, uid=me, port=PORT, state="0A", table="tcp"):
        address = "0100007F" if table == "tcp" else "00000000000000000000000001000000"
        rows.append(
            f"   0: {address}:{port:04X} 00000000:0000 {state} 00000000:00000000 00:00000000 00000000"
            f" {uid:5} 0 {inode} 1 0000000000000000 100 0 0 10 0"
        )
        (proc / "net" / table).write_text("\n".join(rows) + "\n")

    def process(pid, comm, *inodes, args=()):
        fd = proc / str(pid) / "fd"
        fd.mkdir(parents=True)
        (proc / str(pid) / "comm").write_text(comm + "\n")
        (proc / str(pid) / "cmdline").write_text("\0".join([comm, *args, ""]))
        for n, inode in enumerate(inodes):
            (fd / str(n)).write_text(f"socket:[{inode}]")

    return proc, listen, process


def test_the_users_zen_on_the_port_is_trusted(linux):
    proc, listen, process = linux
    process(100, "bash", 1)
    process(200, "zen-bin", 7, 42)
    listen(42)
    check_listener(PORT, proc)


@pytest.mark.parametrize("comm", ["zen", "firefox", "firefox-bin"])
def test_firefox_and_zen_builds_are_trusted(linux, comm):
    proc, listen, process = linux
    process(200, comm, 42)
    listen(42, table="tcp6")
    check_listener(PORT, proc)


@pytest.mark.parametrize(
    "name",
    ["zen", "zen-bin", "firefox", "firefox-bin", ".zen-wrapped", ".zen-bin-wrapped", ".firefox-wrapped"]
    + [".zen-bin-wrappe", ".firefox-wrappe", ".firefox-bin-wr"],  # Nix wrappers as /proc's comm cuts them
)
def test_is_browser_accepts_zen_firefox_and_their_nix_wrappers(name):
    assert zen._is_browser(name + "\n")


@pytest.mark.parametrize(
    "name", ["zenith", "notzen", "python", ".zenith-wrapped", ".zen-wrapped-evil", ".zen-wrap", ".python-wrapped"]
)
def test_is_browser_refuses_other_names(name):
    assert not zen._is_browser(name)


def test_zen_wrapped_by_nix_is_trusted(linux):
    proc, listen, process = linux
    process(200, ".zen-wrapped", 42)
    listen(42)
    check_listener(PORT, proc)


def test_another_program_on_the_port_is_refused(linux):
    proc, listen, process = linux
    process(200, "zen-bin", 7)  # Zen runs, but without the port
    process(300, "python3", 42)
    listen(42)
    with pytest.raises(ZenError, match="isn't Zen"):
        check_listener(PORT, proc)


def test_a_program_named_like_zen_must_still_hold_the_socket(linux):
    proc, listen, process = linux
    process(300, "zenity", 42)  # starts with "zen", isn't Zen
    listen(42)
    with pytest.raises(ZenError, match="isn't Zen"):
        check_listener(PORT, proc)


def test_another_users_process_on_the_port_is_refused(linux):
    proc, listen, process = linux
    process(200, "zen-bin", 7)
    listen(42, uid=zen.os.getuid() + 1)
    with pytest.raises(ZenError, match="another user's"):
        check_listener(PORT, proc)


def test_a_socket_whose_owner_cant_be_seen_is_refused(linux):
    proc, listen, process = linux
    listen(42)  # no process of ours has it
    with pytest.raises(ZenError, match="isn't Zen"):
        check_listener(PORT, proc)


@pytest.fixture
def hide_files(monkeypatch):
    """Refuse to read the open files of some processes, as the kernel does when zenpilot runs in a sandbox."""
    readlink = zen.os.readlink

    def hide(*pids):
        def refuse(path):
            if path.parent.parent.name in map(str, pids):
                raise PermissionError(13, "Permission denied")
            return readlink(path)

        monkeypatch.setattr(zen.os, "readlink", refuse)

    return hide


@pytest.mark.parametrize("args", [("--remote-debugging-port", "9222"), ("--remote-debugging-port=9222",)])
def test_zen_with_hidden_files_is_trusted_if_started_for_the_port(linux, hide_files, args):
    proc, listen, process = linux
    process(200, "zen", 42, args=("-P", "work", *args))
    listen(42)
    hide_files(200)
    check_listener(PORT, proc)


@pytest.mark.parametrize(
    "comm, args",
    [
        ("zen", ()),
        ("zen", ("--remote-debugging-port", "9223")),
        ("zen", ("--remote-debugging-port", "92220")),
        ("python3", ("--remote-debugging-port", "9222")),
    ],
)
def test_other_processes_with_hidden_files_are_refused(linux, hide_files, comm, args):
    proc, listen, process = linux
    process(200, comm, 42, args=args)
    listen(42)
    hide_files(200)
    with pytest.raises(ZenError, match="isn't Zen"):
        check_listener(PORT, proc)


def test_zen_with_hidden_files_is_refused_if_another_program_has_the_port(linux, hide_files):
    proc, listen, process = linux
    process(200, "zen", 7, args=("--remote-debugging-port", "9222"))
    process(300, "python3", 42)
    listen(42)
    hide_files(200)
    with pytest.raises(ZenError, match="isn't Zen"):
        check_listener(PORT, proc)


def test_a_file_closed_during_the_check_doesnt_hide_who_has_the_port(linux, hide_files, monkeypatch):
    proc, listen, process = linux
    process(200, "zen", 7, args=("--remote-debugging-port", "9222"))
    process(300, "python3", 8, 42)
    listen(42)
    hide_files(200)
    closed, still_open = (proc / "300" / "fd" / name for name in ("0", "1"))
    readlink, iterdir = zen.os.readlink, zen.Path.iterdir

    def closing(path):
        if path == closed:
            raise FileNotFoundError(2, "No such file or directory")
        return readlink(path)

    monkeypatch.setattr(zen.os, "readlink", closing)
    monkeypatch.setattr(zen.Path, "iterdir", lambda p: iter([closed, still_open]) if p == closed.parent else iterdir(p))
    with pytest.raises(ZenError, match="isn't Zen"):
        check_listener(PORT, proc)


def test_zen_with_readable_files_must_have_the_port(linux):
    proc, listen, process = linux
    process(200, "zen", 7, args=("--remote-debugging-port", "9222"))
    listen(42)
    with pytest.raises(ZenError, match="isn't Zen"):
        check_listener(PORT, proc)


def test_other_ports_and_states_are_ignored(linux):
    proc, listen, process = linux
    process(200, "zen-bin", 42)
    listen(41, port=PORT + 1)
    listen(40, state="01", uid=zen.os.getuid() + 1)  # an established connection, not a listener
    listen(42)
    check_listener(PORT, proc)


def test_nothing_listening_is_left_to_connect(linux, monkeypatch):
    proc, _, _ = linux
    monkeypatch.setattr(zen, "port_open", lambda port: False)
    check_listener(PORT, proc)  # connecting then fails with its own message


def test_the_check_can_be_skipped(linux, monkeypatch):
    proc, listen, process = linux
    process(300, "python3", 42)
    listen(42)
    monkeypatch.setenv(zen.TRUST_PORT, "1")
    check_listener(PORT, proc)


@pytest.fixture
def mac(monkeypatch):
    monkeypatch.setattr(zen, "MAC", True)
    monkeypatch.setattr(zen, "port_open", lambda port: True)
    monkeypatch.setattr(zen.os, "getuid", lambda: 501, raising=False)
    monkeypatch.delenv(zen.TRUST_PORT, raising=False)
    calls = []

    def lsof(output):
        def run(cmd, **kw):
            calls.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, output, "")

        monkeypatch.setattr(zen.subprocess, "run", run)

    return lsof, calls


def test_mac_trusts_the_users_zen(mac):
    lsof, calls = mac
    lsof("p812\nczen\n")
    assert check_listener(PORT) == 812  # for telling whether this Zen is in front
    assert ["-u", "501"] == calls[0][3:5] and f"-iTCP:{PORT}" in calls[0] and "-sTCP:LISTEN" in calls[0]


@pytest.mark.parametrize("output", ["", "p900\ncnc\n"])  # another user's process, which lsof doesn't show; nc
def test_mac_refuses_anything_else(mac, output):
    lsof, _ = mac
    lsof(output)
    with pytest.raises(ZenError, match="isn't Zen, or isn't yours"):
        check_listener(PORT)


def test_a_failed_check_refuses_and_says_how_to_skip_it(mac, monkeypatch):
    def missing(cmd, **kw):
        raise FileNotFoundError("lsof")

    monkeypatch.setattr(zen.subprocess, "run", missing)
    with pytest.raises(ZenError, match=zen.TRUST_PORT):
        check_listener(PORT)
