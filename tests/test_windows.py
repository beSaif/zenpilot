"""Windows: finding, launching and quitting Zen, and its popups. Faked, so it runs anywhere."""

import json
import subprocess
from pathlib import Path

import pytest

from zenpilot import dialogs, zen
from zenpilot.zen import ZenError


@pytest.fixture
def popups(monkeypatch):
    """The WinForms popup, faked: answers with what the test puts in "out", records what it was shown."""
    monkeypatch.setattr(dialogs, "WINDOWS", True)
    monkeypatch.setattr(dialogs, "MAC", False)
    shown = {"out": "", "returncode": 0, "specs": [], "cmds": []}

    def run(cmd, env=None, **kw):
        shown["cmds"].append(cmd)
        shown["specs"].append(json.loads(env["ZENPILOT_DIALOG"]))
        return subprocess.CompletedProcess(cmd, shown["returncode"], shown["out"], "")

    monkeypatch.setattr(dialogs.subprocess, "run", run)
    return shown


BUTTONS = ["Don't Allow", "Always Allow", "Allow for 12 Hours"]


@pytest.mark.parametrize(
    ("out", "answer"),
    [
        ("2", "Allow for 12 Hours"),  # Enter, or that button
        ("1", "Always Allow"),
        ("closed", "Don't Allow"),  # Esc or the window's X: the cancel answer
        ("", None),  # timed out: nobody answered
        ("7", None),
    ],
)
def test_ask_on_windows(popups, out, answer):
    popups["out"] = out
    assert dialogs.ask("Let Claude use github.com?", BUTTONS, "Allow for 12 Hours", "Don't Allow") == answer
    spec = popups["specs"][0]
    assert spec["kind"] == "ask" and spec["items"] == BUTTONS and spec["default"] == 2
    assert spec["message"].startswith("Let Claude use github.com?") and spec["timeout"] == dialogs.TIMEOUT


def test_page_text_reaches_the_popup_as_data_never_as_script(popups):
    """The script is fixed; a site name with quotes or PowerShell syntax only travels in the environment."""
    popups["out"] = "0"
    nasty = "evil.test'; Remove-Item -Recurse C:\\ #\"$(calc)"
    dialogs.ask(nasty, BUTTONS, "Allow for 12 Hours", "Don't Allow")
    dialogs.ask("other", BUTTONS, "Allow for 12 Hours", "Don't Allow")
    assert popups["cmds"][0] == popups["cmds"][1]  # the same command line, whatever the text
    assert popups["cmds"][0][:2] == ["powershell.exe", "-NoProfile"]
    assert nasty in popups["specs"][0]["message"]


@pytest.mark.parametrize(("out", "answer"), [("1", "Default (release)"), ("closed", None), ("", None)])
def test_choose_on_windows(popups, out, answer):
    popups["out"] = out
    assert dialogs.choose("Which Zen profile?", ["zenpilot", "Default (release)"]) == answer
    assert popups["specs"][0]["kind"] == "choose" and popups["specs"][0]["default"] == 0


def test_a_popup_that_couldnt_run_is_unanswered(popups):
    popups["returncode"] = 1
    popups["out"] = "2"
    assert dialogs.ask("?", BUTTONS, "Allow for 12 Hours") is None
    assert dialogs.available()


@pytest.fixture
def windows(monkeypatch):
    monkeypatch.setattr(zen, "WINDOWS", True)
    monkeypatch.setattr(zen, "MAC", False)
    procs: dict[int, tuple[str | None, bool]] = {}  # pid -> (image, runs as this user)

    class FakeWinproc:
        @staticmethod
        def image(pid):
            return procs[pid][0]

        @staticmethod
        def file_holders(path):
            return [pid for pid, (img, _) in procs.items() if img and img.endswith("zen.exe")]

    import sys

    import zenpilot

    # Both ways zen.py imports it, and so the real one (ctypes on Windows DLLs) is never loaded elsewhere.
    monkeypatch.setitem(sys.modules, "zenpilot.winproc", FakeWinproc)
    monkeypatch.setattr(zenpilot, "winproc", FakeWinproc, raising=False)
    return procs


def test_windows_finds_the_zen_holding_a_profile(windows, tmp_path):
    procs = windows
    assert zen.holder(tmp_path) is None  # no parent.lock: never opened
    (tmp_path / "parent.lock").touch()  # left behind after Zen quit
    assert zen.holder(tmp_path) is None
    procs[60] = (r"C:\Program Files\Zen Browser\zen.exe", True)
    assert zen.holder(tmp_path) == 60


def test_windows_quits_only_a_zen(windows, monkeypatch, tmp_path):
    procs = windows
    procs[70] = (r"C:\Tools\notepad.exe", True)
    with pytest.raises(ZenError, match="can't stop it"):
        zen.quit_zen(70, tmp_path)
    calls = []
    monkeypatch.setattr(
        zen.subprocess, "run", lambda cmd, **kw: calls.append(cmd) or subprocess.CompletedProcess(cmd, 0)
    )
    procs[71] = (r"C:\Program Files\Zen Browser\zen.exe", True)
    zen.quit_zen(71, tmp_path, timeout=0)  # no parent.lock: gone at once
    assert calls == [["taskkill", "/PID", "71"]]  # no /F: Zen closes its windows and saves its session


def test_zenpilot_zen_points_at_zen_exe(windows, monkeypatch, tmp_path):
    exe = tmp_path / "Zen Portable" / "zen.exe"
    exe.parent.mkdir()
    exe.touch()
    monkeypatch.setenv("ZENPILOT_ZEN", str(exe))
    assert zen.command() == [str(exe)]  # a path with a space stays one argument
    assert "zen.exe" in zen.not_installed() and zen.quit_keys() == "Ctrl+Shift+Q"


def test_windows_reads_zens_version_from_its_install_folder(windows, monkeypatch, tmp_path):
    (tmp_path / "zen.exe").touch()
    (tmp_path / "application.ini").write_text("[App]\nName=Zen\nVersion=1.25b\n", encoding="utf-8")
    monkeypatch.setenv("ZENPILOT_ZEN", str(tmp_path / "zen.exe"))
    assert zen.version() == "1.25b"


def test_windows_starts_zen_as_a_new_detached_instance(windows, monkeypatch):
    started = []

    # Windows' values, set here so the test runs on any system.
    flags = {"DETACHED_PROCESS": 0x8, "CREATE_NEW_PROCESS_GROUP": 0x200, "CREATE_BREAKAWAY_FROM_JOB": 0x01000000}
    for name, value in flags.items():
        monkeypatch.setattr(zen.subprocess, name, value, raising=False)

    class Popen:  # inside a job that doesn't allow breaking away, as some MCP clients start zenpilot
        def __init__(self, cmd, creationflags=0, **kw):
            if creationflags & flags["CREATE_BREAKAWAY_FROM_JOB"]:
                raise PermissionError("the job doesn't allow breaking away")
            started.append((cmd, creationflags))

    monkeypatch.setattr(zen.subprocess, "Popen", Popen)
    zen._start([r"C:\Program Files\Zen Browser\zen.exe"], "zenpilot", 9222)
    cmd, started_flags = started[0]
    assert cmd == [
        r"C:\Program Files\Zen Browser\zen.exe",
        "--new-instance",
        "-P",
        "zenpilot",
        "--remote-debugging-port",
        "9222",
    ]
    assert started_flags == 0x8 | 0x200  # detached, in its own group: the retry without breaking away


def test_describe_dates_work_with_windows_strftime(monkeypatch, tmp_path):
    (tmp_path / "prefs.js").write_text("", encoding="utf-8")
    monkeypatch.setattr(zen, "profile_path", lambda name: tmp_path)
    monkeypatch.setattr(zen, "holder", lambda path: None)
    assert zen.describe("x").startswith("last used ")
    assert Path(tmp_path / "prefs.js").exists()
