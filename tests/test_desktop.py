"""The Claude Desktop extension's settings (passed in the environment) and the hints that name them."""

from pathlib import Path

import pytest

from zenpilot import server
from zenpilot.report import SessionReport
from zenpilot.safety import (
    Blocked,
    Config,
    allow_hint,
    check_upload,
    check_url,
    load_config,
    report_hint,
    set_config_value,
)

ENV = ("ZENPILOT_DESKTOP", "ZENPILOT_EXTRA_ALLOWLIST", "ZENPILOT_READ_ONLY", "ZENPILOT_EXTRA_UPLOAD_DIRS")


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for name in ENV:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def desktop(monkeypatch):
    monkeypatch.setenv("ZENPILOT_DESKTOP", "1")


def config(tmp_path, text='allowlist = ["localhost", "github.com"]\nupload_dirs = ["/srv/docs"]\n'):
    path = tmp_path / "config.toml"
    path.write_text(text)
    return path


def test_desktop_settings_add_to_the_file(tmp_path, monkeypatch):
    path = config(tmp_path)
    monkeypatch.setenv("ZENPILOT_EXTRA_ALLOWLIST", "example.com, GitHub.com\nhttps://news.ycombinator.com/item  ::1")
    monkeypatch.setenv("ZENPILOT_READ_ONLY", "true")
    # The file's folder again (a full path on this system: C:\srv\docs on Windows), and another.
    monkeypatch.setenv("ZENPILOT_EXTRA_UPLOAD_DIRS", f"{Path('/srv/docs').resolve()}\n{tmp_path}/My Files\n")
    c = load_config(path)
    assert c.allowlist == ["localhost", "github.com", "example.com", "news.ycombinator.com", "::1"]
    assert c.read_only is True
    assert c.upload_dirs == [Path("/srv/docs").resolve(), (tmp_path / "My Files").resolve()]
    assert "example.com" not in path.read_text()  # added on each load, never written


@pytest.mark.parametrize("value", ["", "false", "False", "${user_config.read_only}"])
def test_read_only_from_desktop_is_off_unless_true(tmp_path, monkeypatch, value):
    monkeypatch.setenv("ZENPILOT_READ_ONLY", value)
    assert load_config(config(tmp_path)).read_only is False
    # The file's true wins: either one turns read-only on.
    assert load_config(config(tmp_path, "read_only = true\n")).read_only is True


def test_unset_desktop_settings_change_nothing(tmp_path, monkeypatch):
    # An older Claude Desktop may leave the placeholder of a setting that has no value.
    monkeypatch.setenv("ZENPILOT_EXTRA_ALLOWLIST", "${user_config.allowed_sites}")
    monkeypatch.setenv("ZENPILOT_EXTRA_UPLOAD_DIRS", "")
    c = load_config(config(tmp_path))
    assert c.allowlist == ["localhost", "github.com"] and c.upload_dirs == [Path("/srv/docs").resolve()]


@pytest.mark.parametrize(
    ("name", "value", "error"),
    [
        ("ZENPILOT_EXTRA_ALLOWLIST", "github.com, not a site", 'Allowed sites in Claude Desktop: "not" isn\'t a site'),
        ("ZENPILOT_READ_ONLY", "yes", 'ZENPILOT_READ_ONLY must be true or false \\(got "yes"\\)'),
        ("ZENPILOT_EXTRA_UPLOAD_DIRS", "Documents", 'Upload folders in Claude Desktop: "Documents" isn\'t a full'),
    ],
)
def test_a_wrong_desktop_setting_is_a_clear_error(tmp_path, monkeypatch, name, value, error):
    monkeypatch.setenv(name, value)
    with pytest.raises(ValueError, match=error):
        load_config(config(tmp_path))


def test_saving_the_allowlist_leaves_out_desktop_sites(tmp_path, monkeypatch):
    path = config(tmp_path)
    monkeypatch.setenv("ZENPILOT_EXTRA_ALLOWLIST", "example.com,github.com")
    # What the "Always Allow" button saves: everything load_config allows, plus the new site.
    set_config_value("allowlist", [*load_config(path).allowlist, "wikipedia.org"], path)
    monkeypatch.delenv("ZENPILOT_EXTRA_ALLOWLIST")
    assert load_config(path).allowlist == ["localhost", "github.com", "wikipedia.org"]


def test_hints_outside_claude_desktop():
    assert allow_hint("github.com") == "run `zenpilot allow github.com`"
    assert report_hint() == "run `zenpilot report --issue`"


def test_hints_in_claude_desktop(desktop):
    hint = allow_hint("github.com")
    assert "Settings → Extensions → zenpilot → Allowed sites" in hint
    assert "`uvx zenpilot allow github.com` in a terminal" in hint
    assert report_hint() == "run uvx zenpilot report --issue in a terminal"


def test_blocked_site_names_the_desktop_setting(tmp_path, desktop):
    with pytest.raises(Blocked, match="ask the user to allow it in Claude Desktop under Settings") as e:
        check_url("https://evil.com", Config([], False, False, 9222, tmp_path / "audit.jsonl"))
    assert "uvx zenpilot allow evil.com" in str(e.value)


def test_uploads_off_names_the_desktop_setting(tmp_path, monkeypatch):
    c = Config([], False, False, 9222, tmp_path / "audit.jsonl")
    with pytest.raises(Blocked) as e:
        check_upload("/tmp/cv.pdf", c)
    assert "Claude Desktop" not in str(e.value) and "upload_dirs in" in str(e.value)
    monkeypatch.setenv("ZENPILOT_DESKTOP", "1")
    with pytest.raises(Blocked, match="Upload folders in Claude Desktop"):
        check_upload("/tmp/cv.pdf", c)


@pytest.mark.parametrize("answer", [None, False])
async def test_dialog_fallbacks_name_the_desktop_setting(desktop, monkeypatch, answer):
    monkeypatch.setattr(server, "_grant", lambda domain, cfg, url: answer)
    with pytest.raises(Blocked) as e:
        await server._ask("github.com", Config([], False, False, 9222, None))
    assert "allow it in Claude Desktop under Settings" in str(e.value)
    assert "`uvx zenpilot allow github.com`" in str(e.value)


@pytest.mark.parametrize(
    ("on_desktop", "words"),
    [(False, "To send it, run `zenpilot report --issue`."), (True, "To send it, run uvx zenpilot report --issue in a")],
)
def test_end_of_session_notice(tmp_path, monkeypatch, on_desktop, words):
    if on_desktop:
        monkeypatch.setenv("ZENPILOT_DESKTOP", "1")
    notes = []
    monkeypatch.setattr(server, "load_config", lambda: Config([], False, False, 9222, None))
    monkeypatch.setattr(server, "_save_report", lambda cfg: tmp_path / "report.md")
    monkeypatch.setattr(server.dialogs, "notify", lambda text, title: notes.append(text))
    monkeypatch.setattr(server, "session_report", SessionReport())
    server.session_report.add_limitation("pick a date", "the picker ignores clicks")
    server._finish()
    assert words in notes[0]
