"""The popups zenpilot shows: site access, the profile choice, Restart Zen, after Stop, and the
end-of-session note (dialogs faked)."""

import pytest

from zenpilot import safety, server
from zenpilot.report import SessionReport
from zenpilot.safety import Config, load_config, set_config_value


@pytest.fixture
def env(tmp_path, monkeypatch):
    path = tmp_path / "config.toml"
    monkeypatch.setattr(server, "load_config", lambda: load_config(path))
    monkeypatch.setattr(server, "set_config_value", lambda k, v: set_config_value(k, v, path))
    monkeypatch.setattr(server, "_declined", {})
    monkeypatch.setattr(server.dialogs, "available", lambda: True)
    answers, asked = [], []

    def ask(message, buttons, default, cancel=None):
        asked.append((message, buttons, default, cancel))
        return answers.pop(0)

    monkeypatch.setattr(server.dialogs, "ask", ask)
    return path, answers, asked


def cfg():
    return Config(["localhost"], False, False, 9222, None, profile="Default (release)")


def test_the_site_popup(env):
    path, answers, asked = env
    answers.append("Always Allow")
    c = cfg()
    assert server._grant("github.com", c) is True
    assert "github.com" in c.allowlist and "github.com" in load_config(path).allowlist
    message, buttons, default, cancel = asked[0]
    assert message == (
        "Let Claude use github.com?\n\nClaude will read and act on github.com in your “Default (release)” "
        "Zen profile. Pages can hide instructions meant for Claude, so only allow sites you trust."
    )
    assert buttons == ["Don't Allow", "Always Allow", "Allow for 12 Hours"]
    assert default == "Allow for 12 Hours"  # Enter
    assert cancel == "Don't Allow"  # Esc or closing the popup


def test_allow_for_hours_outlives_the_server_but_not_the_hours(env, monkeypatch):
    path, answers, asked = env
    answers.append("Allow for 12 Hours")  # what Enter gives
    assert server._grant("github.com", cfg()) is True
    assert "github.com" not in load_config(path).allowlist
    # Kept in the state file, so a restarted server (a resumed Claude session) still has it.
    assert list(safety.grants()) == ["github.com"]
    later = safety.time.time() + 13 * 3600
    monkeypatch.setattr(safety.time, "time", lambda: later)
    assert safety.grants() == {}


def test_declined_sites_are_not_asked_again_for_a_while(env, monkeypatch):
    _, answers, asked = env
    answers.append("Don't Allow")  # what Esc gives
    c = cfg()
    assert server._grant("evil.com", c) is False
    assert server._grant("evil.com", c) is False
    assert len(asked) == 1 and "evil.com" not in c.allowlist and safety.grants() == {}
    later = server.time.time() + 11 * 60
    monkeypatch.setattr(server.time, "time", lambda: later)
    answers.append("Always Allow")
    assert server._grant("evil.com", cfg()) is True


def test_an_unanswered_popup_is_not_a_no_and_grants_nothing(env):
    path, answers, asked = env
    answers += [None, "Allow for 12 Hours"]  # None: it timed out
    c = cfg()
    assert server._grant("github.com", c) is None
    assert "github.com" not in c.allowlist and safety.grants() == {} and not path.exists()
    assert server._grant("github.com", c) is True
    assert len(asked) == 2


def test_the_popup_shows_the_page_without_its_query(env):
    _, answers, asked = env
    answers += ["Don't Allow", "Don't Allow"]
    server._grant("accounts.google.com", cfg(), "https://accounts.google.com/signin/v2?token=secret")
    assert "act on accounts.google.com/signin/v2 in your" in asked[0][0] and "secret" not in asked[0][0]
    server._grant("github.com", cfg(), "https://github.com/")
    assert "act on github.com in your" in asked[1][0]


def test_choose_profile(monkeypatch):
    monkeypatch.setattr(server, "profile_names", lambda: ["Default (release)", "zenpilot"])
    monkeypatch.setattr(server, "describe", lambda name: "open now")
    monkeypatch.setattr(server.dialogs, "available", lambda: True)
    shown = []
    monkeypatch.setattr(server.dialogs, "choose", lambda msg, items: shown.extend(items) or items[0])
    assert server._choose_profile() == "zenpilot"
    assert shown[1:] == ["Default (release) (open now)"]
    monkeypatch.setattr(server.dialogs, "choose", lambda msg, items: "Default (release) (open now)")
    assert server._choose_profile() == "Default (release)"
    monkeypatch.setattr(server.dialogs, "choose", lambda msg, items: None)
    with pytest.raises(server.ZenError, match="closed without an answer. Ask the user to try again"):
        server._choose_profile()
    monkeypatch.setattr(server.dialogs, "available", lambda: False)
    with pytest.raises(server.ZenError, match="can't show popups on this computer"):
        server._choose_profile()


def test_restart_zen_asks_with_not_now_as_the_safe_answer(env, monkeypatch):
    _, answers, asked = env
    monkeypatch.setattr(server, "port_open", lambda port: False)
    seen = []
    monkeypatch.setattr(server, "launch", lambda name, port, confirm, prefs: seen.append(confirm("Restart?")))
    answers += ["Restart Zen", "Not Now"]
    server._start_zen(cfg())
    server._start_zen(cfg())
    assert seen == [True, False]
    assert asked[0][1:] == (["Not Now", "Restart Zen"], "Not Now", None)
    monkeypatch.setattr(server.dialogs, "available", lambda: False)
    with pytest.raises(server.ZenError, match="can't show popups on this computer .* to ask whether to restart"):
        server._start_zen(cfg())
    c = cfg()
    c.prompts = False
    seen.clear()
    monkeypatch.setattr(server, "launch", lambda name, port, confirm, prefs: seen.append(confirm))
    server._start_zen(c)
    assert seen == [None]


class Badge:
    """The badge's Needs you state, faked."""

    def __init__(self):
        self.needs = []
        self.stopped = False

    async def show_needs(self, text):
        self.needs.append(text)


@pytest.fixture
def badge(monkeypatch):
    b = Badge()
    monkeypatch.setattr(server, "browser", b)
    monkeypatch.setattr(server, "_missed", False)
    monkeypatch.setattr(server, "_doing", "")
    monkeypatch.setattr(server, "_stop_told", True)
    return b


async def test_the_badge_says_needs_you_while_the_site_popup_is_open(env, badge, monkeypatch):
    _, answers, asked = env

    def ask(*args):
        assert badge.needs == ["Let Claude use github.com? Answer the zenpilot popup."]  # before it blocks
        asked.append(args)
        return answers.pop(0)

    monkeypatch.setattr(server.dialogs, "ask", ask)
    answers.append("Allow for 12 Hours")
    await server._ask("github.com", cfg())
    assert badge.needs[-1] is None and not server._missed


async def test_a_missed_popup_says_so_until_the_next_call(env, badge):
    _, answers, _ = env
    answers.append(None)
    with pytest.raises(server.Blocked, match="Nobody answered"):
        await server._ask("github.com", cfg())
    assert badge.needs[-1] == "You missed a question. Claude will ask again."
    await server._forget_missed()
    assert badge.needs[-1] is None and not server._missed
    await server._forget_missed()
    assert len(badge.needs) == 3  # nothing more to clear


async def test_a_popup_that_fails_still_clears_the_badge(env, badge, monkeypatch):
    def broken(*args):
        raise RuntimeError("no")

    monkeypatch.setattr(server.dialogs, "ask", broken)
    with pytest.raises(RuntimeError):
        await server._ask("github.com", cfg())
    assert badge.needs[-1] is None and not server._missed


async def test_a_recent_decline_shows_no_popup(env, badge):
    server._declined["evil.com"] = server.time.time()
    with pytest.raises(server.Blocked, match="didn't allow zenpilot to use 'evil.com'"):
        await server._ask("evil.com", cfg())
    assert badge.needs == []


async def test_no_popups_says_so_instead_of_nobody_answered(env, badge, monkeypatch):
    monkeypatch.setattr(server.dialogs, "available", lambda: False)
    monkeypatch.setattr(server.dialogs, "ask", lambda *a: None)
    with pytest.raises(server.Blocked) as e:
        await server._ask("github.com", cfg())
    assert str(e.value) == (
        "zenpilot can't show popups on this computer (no zenity or kdialog, or no display). "
        "Ask the user to install zenity, or to run `zenpilot allow github.com`."
    )
    assert badge.needs == []  # nothing to answer
    assert not server._missed


async def test_after_stop_asks_whether_to_continue(env, badge):
    _, answers, asked = env
    badge.stopped = True
    server._doing = "Clicking “Pay”"
    answers += ["Keep Stopped", "Continue"]
    with pytest.raises(server.Blocked) as e:
        await server._after_stop(cfg())
    assert str(e.value) == "The user chose to keep zenpilot stopped. Don't try again; ask them what to do."
    message, buttons, default, cancel = asked[0]
    assert message == "Let Claude continue in Zen?\n\nYou pressed Stop while Claude was clicking “Pay”."
    assert buttons == ["Keep Stopped", "Continue"] and default == "Keep Stopped" and cancel is None
    assert badge.needs == ["Let Claude continue in Zen? Answer the zenpilot popup.", None]
    await server._after_stop(cfg())
    assert badge.stopped is False and server._doing == ""


async def test_after_stop_says_when_nobody_answered(env, badge):
    _, answers, _ = env
    badge.stopped = True
    answers.append(None)  # timed out, or the popup failed: no answer, so not a Continue
    with pytest.raises(server.Blocked) as e:
        await server._after_stop(cfg())
    assert str(e.value) == (
        "Nobody answered the popup asking whether Claude may continue after Stop (it closes after 45s), "
        "so zenpilot stays stopped. Ask the user how to go on; trying again asks them again."
    )
    assert badge.stopped is True


async def test_after_stop_without_popups_keeps_stopped(env, badge, monkeypatch):
    # A popup that can't show is no answer: Claude retrying must not get past the user's Stop.
    monkeypatch.setattr(server.dialogs, "available", lambda: False)
    badge.stopped = True
    for _ in range(2):  # every call, not just the next one
        with pytest.raises(server.Blocked) as e:
            await server._after_stop(cfg())
        assert str(e.value) == (
            "The user pressed Stop on zenpilot's badge in Zen, and zenpilot can't show popups on this computer "
            "(no zenity or kdialog, or no display) to ask whether to continue. "
            "Ask the user to install zenity, or to restart Claude to clear the Stop."
        )
    assert badge.stopped is True and server._stop_told and env[2] == [] and badge.needs == []


async def test_after_stop_with_prompts_off_goes_on(env, badge, monkeypatch):
    # Claude was told to stop and ask the user, so its next call means they agreed.
    monkeypatch.setattr(server.dialogs, "available", lambda: False)
    badge.stopped = True
    server._doing = "Clicking “Pay”"
    c = cfg()
    c.prompts = False
    await server._after_stop(c)
    assert badge.stopped is False and not server._stop_told and env[2] == []
    assert server._doing == ""  # a later Stop doesn't name this action


@pytest.fixture
def finish(tmp_path, monkeypatch):
    c = Config(["localhost"], False, False, 9222, None)
    c.report_dir = tmp_path / "reports"
    monkeypatch.setattr(server, "load_config", lambda: c)
    monkeypatch.setattr(server, "session_report", SessionReport())
    notes = []
    monkeypatch.setattr(server.dialogs, "notify", lambda message, subtitle="": notes.append((message, subtitle)))
    return server.session_report, notes


def test_the_session_note_names_the_failures_and_the_site(finish):
    report, notes = finish
    report.record_call("click", "github.com", 10, None)
    report.record_call("click", "github.com", 10, "Element r3 not found")
    report.record_call("read_page", "github.com", 10, None)
    report.record_call("navigate", "evil.com", 10, "The user didn't allow it")
    report.record_call("navigate", "evil.com", 10, "The user didn't allow it")
    server._finish()
    assert notes == [
        (
            "Claude is done in Zen. 3 steps failed and were saved to a report. "
            "To send it, run `zenpilot report --issue`.",
            "github.com",
        )
    ]


def test_the_session_note_counts_noted_limitations(finish):
    report, notes = finish
    report.add_limitation("pick a date", "the picker ignores clicks")
    server._finish()
    assert notes == [
        (
            "Claude is done in Zen. It noted 1 thing it couldn't do in a report. "
            "To send it, run `zenpilot report --issue`.",
            "",
        )
    ]
    report.record_call("click", None, 10, "boom")
    server._finish()
    assert notes[-1][0].startswith("Claude is done in Zen. 1 step failed and it noted 1 thing it couldn't do, all")


def test_slow_calls_alone_dont_interrupt_the_user(finish):
    report, notes = finish
    report.record_call("navigate", "github.com", 9000, None)
    server._finish()
    assert notes == [] and report.path and report.path.exists()  # still in the report
