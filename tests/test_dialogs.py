"""The dialog backends (osascript, zenity and kdialog), with the commands faked."""

import subprocess

import pytest

from zenpilot import dialogs


@pytest.fixture
def linux(monkeypatch):
    monkeypatch.setattr(dialogs, "MAC", False)
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", "GNOME")
    seen = {}

    def fake(tool, code=0, out=""):
        monkeypatch.setattr(dialogs, "MAC", False)
        monkeypatch.setattr(dialogs.shutil, "which", lambda name: f"/bin/{name}" if name == tool else None)

        def run(cmd, timeout=None):
            seen["cmd"] = cmd
            return None if code is None else subprocess.CompletedProcess(cmd, code, out, "")

        monkeypatch.setattr(dialogs, "_run", run)
        return seen

    return fake


BUTTONS = ["Don't Allow", "Always Allow", "Allow for 12 Hours"]
SITE = ("Allow?", BUTTONS, "Allow for 12 Hours", "Don't Allow")  # Enter allows, Esc doesn't


@pytest.mark.parametrize(
    ("code", "out", "answer"),
    [
        (0, "", "Allow for 12 Hours"),  # Enter, or the OK button
        (1, "", "Don't Allow"),  # Esc, closing it, or the cancel button
        (1, "Always Allow\n", "Always Allow"),
        (1, "Something else\n", None),
        (255, "", None),
        (None, "", None),  # it timed out or couldn't start
    ],
)
def test_zenity_maps_enter_and_escape(linux, code, out, answer):
    seen = linux("zenity", code, out)
    assert dialogs.ask(*SITE) == answer
    cmd = seen["cmd"]
    assert "--ok-label=Allow for 12 Hours" in cmd and "--cancel-label=Don't Allow" in cmd
    assert [a for a in cmd if a.startswith("--extra-button")] == ["--extra-button=Always Allow"]
    assert not any(a.startswith("--timeout") for a in cmd)
    assert next(a for a in cmd if a.startswith("--text=")).endswith("\n\nThis closes in 45 seconds.")


@pytest.mark.parametrize(("code", "answer"), [(0, "Not Now"), (1, "Not Now")])
def test_zenity_with_one_safe_answer_for_enter_and_escape(linux, code, answer):
    seen = linux("zenity", code, "")
    assert dialogs.ask("Restart?", ["Not Now", "Restart Zen"], "Not Now") == answer
    assert "--ok-label=Not Now" in seen["cmd"] and "--cancel-label=Cancel" in seen["cmd"]
    assert "--extra-button=Restart Zen" in seen["cmd"]


@pytest.mark.parametrize(
    ("code", "out", "answer"),
    [
        (0, "Always Allow\n", "Always Allow"),
        (0, "Allow for 12 Hours\n", "Allow for 12 Hours"),
        (1, "", "Don't Allow"),
        (0, "", None),
        (255, "", None),
    ],
)
def test_kdialog_lists_the_default_first(linux, code, out, answer):
    seen = linux("kdialog", code, out)
    assert dialogs.ask(*SITE) == answer
    assert seen["cmd"][-9:-6] == ["Allow for 12 Hours", "Allow for 12 Hours", "on"]
    assert seen["cmd"][-6:] == ["Don't Allow", "Don't Allow", "off", "Always Allow", "Always Allow", "off"]


@pytest.fixture
def mac(monkeypatch):
    monkeypatch.setattr(dialogs, "MAC", True)
    seen = {}

    def fake(code=0, out="", err=""):
        monkeypatch.setattr(dialogs, "MAC", True)

        def run(cmd, timeout=None):
            seen["cmd"] = cmd
            return None if code is None else subprocess.CompletedProcess(cmd, code, out, err)

        monkeypatch.setattr(dialogs, "_run", run)
        return seen

    return fake


@pytest.mark.parametrize(
    ("code", "out", "err", "answer"),
    [
        (0, "button returned:Allow for 12 Hours, gave up:false\n", "", "Allow for 12 Hours"),
        (0, "button returned:Always Allow, gave up:false\n", "", "Always Allow"),
        (1, "", "execution error: User canceled. (-128)\n", "Don't Allow"),  # Esc or Don't Allow
        (0, "button returned:, gave up:true\n", "", None),
        (1, "", "execution error: No user interaction allowed. (-1713)\n", None),
        (None, "", "", None),
    ],
)
def test_mac_dialog(mac, code, out, err, answer):
    seen = mac(code, out, err)
    assert dialogs.ask(*SITE) == answer
    script, args = " ".join(seen["cmd"][:7]), seen["cmd"][7:]
    assert "default button (item 2 of argv) cancel button (item 3 of argv)" in script
    assert "with icon note giving up after 45" in script and "caution" not in script
    # Text goes in as arguments; the cancel button is leftmost and the default rightmost.
    assert args == ["Allow?\n\nThis closes in 45 seconds.", "Allow for 12 Hours", "Don't Allow", *BUTTONS]


def test_mac_dialog_without_a_separate_cancel_button(mac):
    seen = mac(0, "button returned:Not Now, gave up:false\n")
    assert dialogs.ask("Restart?", ["Not Now", "Restart Zen"], "Not Now") == "Not Now"
    assert "cancel button" not in " ".join(seen["cmd"][:7])
    assert seen["cmd"][-2:] == ["Restart Zen", "Not Now"]


def test_available(linux, mac, monkeypatch):
    linux("zenity")
    assert dialogs.available()
    linux("none")
    assert not dialogs.available()
    linux("kdialog")
    monkeypatch.delenv("WAYLAND_DISPLAY")
    monkeypatch.delenv("DISPLAY", raising=False)
    assert not dialogs.available()
    mac()
    assert dialogs.available()


def test_notify(linux, mac):
    seen = linux("notify-send")
    dialogs.notify("Claude is done in Zen.", "github.com")
    assert seen["cmd"][-3:] == ["--", "zenpilot", "github.com\nClaude is done in Zen."]
    dialogs.notify("Claude is done in Zen.")
    assert seen["cmd"][-2:] == ["zenpilot", "Claude is done in Zen."]
    seen = mac()
    dialogs.notify("Claude is done in Zen.", "")
    assert seen["cmd"][-2:] == ["Claude is done in Zen.", ""]


def test_no_tool_or_screen_means_nobody_answered(linux, monkeypatch):
    linux("none")
    assert dialogs.ask(*SITE) is None
    assert dialogs.choose("Which?", ["a", "b"]) is None
    linux("zenity")
    monkeypatch.delenv("WAYLAND_DISPLAY")
    monkeypatch.delenv("DISPLAY", raising=False)
    assert dialogs.ask(*SITE) is None


def test_a_timed_out_dialog_is_none(linux):
    linux("kdialog", None)
    assert dialogs.ask(*SITE) is None


def test_choose(linux):
    seen = linux("zenity", 0, "b\n")
    assert dialogs.choose("Which?", ["a", "b"]) == "b"
    assert seen["cmd"][-4:] == ["TRUE", "a", "FALSE", "b"]
    linux("zenity", 1, "")
    assert dialogs.choose("Which?", ["a", "b"]) is None
