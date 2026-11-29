"""Profile handling, config editing and client registration, without touching the real Zen or Claude."""

import argparse
import json
import os
import subprocess
import sys

import pytest

from zenpilot import cli, safety, zen
from zenpilot.safety import load_config, set_config_value


@pytest.fixture
def zen_dir(tmp_path, monkeypatch):
    (tmp_path / "Profiles/abc.zenpilot").mkdir(parents=True)
    (tmp_path / "profiles.ini").write_text(
        "[General]\nVersion=2\n\n"
        "[Profile0]\nName=Default (release)\nIsRelative=1\nPath=Profiles/x.Default (release)\n\n"
        "[Profile1]\nName=zenpilot\nIsRelative=1\nPath=Profiles/abc.zenpilot\n\n"
        "[Install123]\nDefault=Profiles/abc.zenpilot\n"
    )
    monkeypatch.setattr(zen, "ZEN_DIR", tmp_path)
    return tmp_path


def test_profile_path(zen_dir):
    assert zen.profile_path("zenpilot") == zen_dir / "Profiles/abc.zenpilot"
    assert zen.profile_path("Default (release)") == zen_dir / "Profiles/x.Default (release)"
    assert zen.profile_path("nope") is None


def test_describe(zen_dir, monkeypatch):
    monkeypatch.setattr(zen, "holder", lambda path: None)
    assert zen.describe("Default (release)") == "never used"
    profile = zen_dir / "Profiles/abc.zenpilot"
    (profile / "prefs.js").write_text('user_pref("services.sync.username", "me@example.com");\n')
    assert zen.describe("zenpilot").startswith("last used ")
    monkeypatch.setattr(zen, "holder", lambda path: 123)
    assert zen.describe("zenpilot") == "open now, signed in as me@example.com"


def test_ensure_prefs_is_idempotent(zen_dir):
    profile = zen_dir / "Profiles/abc.zenpilot"
    (profile / "user.js").write_text('user_pref("zen.welcome-screen.seen", true);\n')
    assert not zen.is_safe(profile)
    assert zen.ensure_prefs(profile, [zen.SAFE_PREF, zen.WELCOME_PREF]) == ["remote.prefs.recommended"]
    assert zen.ensure_prefs(profile, [zen.SAFE_PREF, zen.WELCOME_PREF]) == []
    assert zen.is_safe(profile)
    assert zen.prefs(profile) == {"zen.welcome-screen.seen": "true", "remote.prefs.recommended": "false"}


def test_resolve_never_creates_a_mistyped_profile(zen_dir, monkeypatch):
    monkeypatch.setattr(zen, "create_profile", lambda name: pytest.fail("created a profile"))
    with pytest.raises(zen.ZenError) as e:
        zen.resolve("Default")
    assert "no Zen profile named 'Default' (profiles: 'Default (release)', 'zenpilot')" in str(e.value)


def test_resolve_creates_the_dedicated_profile(zen_dir, monkeypatch):
    (zen_dir / "profiles.ini").write_text("[General]\nVersion=2\n")
    created = zen_dir / "Profiles/new.zenpilot"
    monkeypatch.setattr(zen, "create_profile", lambda name: created.mkdir() or created)
    assert zen.resolve("zenpilot") == created
    assert zen.is_safe(created) and zen.prefs(created)["zen.welcome-screen.seen"] == "true"


@pytest.fixture
def fake_launch(zen_dir, monkeypatch):
    """launch() with the port, the profile lock, quitting and `open` faked."""
    calls = []
    monkeypatch.setattr(zen, "command", lambda: ["zen"])  # like an installed Zen
    monkeypatch.setattr(zen, "port_open", lambda port: bool(calls and calls[-1][0] == "open"))
    monkeypatch.setattr(zen, "holder", lambda path: 123)
    monkeypatch.setattr(zen, "quit_zen", lambda pid, path: calls.append(("quit", pid)))
    monkeypatch.setattr(zen, "_start", lambda cmd, name, port: calls.append(("open", name)))
    return calls


def test_launch_reopens_an_open_profile_only_when_confirmed(zen_dir, fake_launch):
    profile = zen_dir / "Profiles/abc.zenpilot"
    with pytest.raises(zen.ZenError, match="open without remote control"):
        zen.launch("zenpilot", 9222, lambda question: False)
    assert fake_launch == [] and zen.is_safe(profile)  # the safety pref is written before anything else
    questions = []
    assert zen.launch("zenpilot", 9222, lambda q: questions.append(q) or True) is True
    assert fake_launch == [("quit", 123), ("open", "zenpilot")]
    assert "Quit and reopen Zen" in questions[0]


needs_proc = pytest.mark.skipif(sys.platform != "linux", reason="needs /proc")


@needs_proc
def test_holder_reads_the_linux_lock_symlink(tmp_path, monkeypatch):
    monkeypatch.setattr(zen, "MAC", False)
    assert zen.holder(tmp_path) is None
    (tmp_path / "lock").symlink_to(f"127.0.0.1:+{os.getpid()}")
    assert zen.holder(tmp_path) == os.getpid()
    (tmp_path / "lock").unlink()
    (tmp_path / "lock").symlink_to("127.0.0.1:+4194303")  # a stale lock left by a crash
    assert zen.holder(tmp_path) is None


@needs_proc
def test_quit_zen_leaves_other_processes_alone(tmp_path, monkeypatch):
    monkeypatch.setattr(zen, "MAC", False)
    killed = []
    monkeypatch.setattr(zen.os, "kill", lambda pid, sig: killed.append(pid))
    monkeypatch.setattr(zen, "holder", lambda profile: None)
    with pytest.raises(zen.ZenError, match="can't stop it"):
        zen.quit_zen(os.getpid(), tmp_path)  # this is pytest, not Zen
    assert killed == []


def test_command_finds_zen_on_linux(tmp_path, monkeypatch):
    monkeypatch.setattr(zen, "MAC", False)
    monkeypatch.setattr(zen, "LINUX_BINS", [tmp_path / "zen"])
    monkeypatch.setattr(zen.shutil, "which", lambda name: None)
    monkeypatch.delenv("ZENPILOT_ZEN", raising=False)
    monkeypatch.setattr(zen.Path, "home", lambda: tmp_path)
    assert zen.command() is None
    (tmp_path / "zen").touch()
    assert zen.command() == [str(tmp_path / "zen")]
    monkeypatch.setenv("ZENPILOT_ZEN", "flatpak run app.zen_browser.zen")
    assert zen.command() == ["flatpak", "run", "app.zen_browser.zen"]


def test_launch_skips_when_port_is_taken(monkeypatch):
    monkeypatch.setattr(zen, "port_open", lambda port: True)
    assert zen.launch("anything", 9222) is False


def test_launch_command_says_what_it_is_doing(config, fake_launch, monkeypatch, capsys):
    monkeypatch.setattr(zen, "holder", lambda path: None)  # Zen isn't open
    assert cli.launch(argparse.Namespace(profile=None)) == 0
    assert capsys.readouterr().out == (
        "Starting Zen on profile “zenpilot”…\n✓ Started Zen on profile “zenpilot” with remote control on port 9222.\n"
    )
    assert cli.launch(argparse.Namespace(profile=None)) == 0  # Zen is listening now
    assert "Something is already listening on port 9222" in capsys.readouterr().out
    assert fake_launch[-1] == ("open", "zenpilot") and fake_launch.count(("open", "zenpilot")) == 1


def test_set_config_value_keeps_comments(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text('# mine\nallowlist = [\n  "localhost",  # dev\n]\nread_only = false\n')
    set_config_value("allowlist", ["localhost", "github.com"], path)
    set_config_value("profile", "Default (release)", path)
    text = path.read_text()
    assert text.startswith("# mine\n") and "read_only = false" in text
    cfg = load_config(path)
    assert cfg.allowlist == ["localhost", "github.com"] and cfg.profile == "Default (release)"


@pytest.fixture
def config(tmp_path, monkeypatch):
    """A config file in tmp_path for the commands to read and change."""
    path = tmp_path / "config.toml"
    monkeypatch.setattr(cli, "CONFIG_PATH", path)
    monkeypatch.setattr(cli, "load_config", lambda: load_config(path))
    monkeypatch.setattr(cli, "set_config_value", lambda k, v: set_config_value(k, v, path))
    return path


def allow(*domains, remove=False):
    return cli.allow(argparse.Namespace(domains=list(domains), remove=remove))


def test_allow(config, capsys):
    assert allow("https://GitHub.com/beSaif", "*.example.org", "localhost", "[::1]") == 0
    assert load_config(config).allowlist == ["localhost", "127.0.0.1", "github.com", "example.org", "::1"]
    assert capsys.readouterr().out.splitlines() == [
        "✓ Added github.com (and its subdomains)",
        "✓ Added example.org (and its subdomains)",
        "· localhost was already allowed",
        "✓ Added ::1",
    ]
    assert allow("127.0.0.1", remove=True) == 0
    assert load_config(config).allowlist == ["localhost", "github.com", "example.org", "::1"]
    assert capsys.readouterr().out == "✓ Removed 127.0.0.1\n"
    assert allow() == 0
    assert capsys.readouterr().out == "Allowlist: localhost, github.com, example.org, ::1\n"


def test_allow_says_when_nothing_changed(config, capsys):
    allow("example.org")
    capsys.readouterr()
    before = config.read_text()
    assert allow("mail.example.org", "192.168.1.10") == 0
    assert allow("nope.com", "mail.example.org", remove=True) == 0
    assert capsys.readouterr().out.splitlines() == [
        "· mail.example.org was already allowed (through example.org)",
        "✓ Added 192.168.1.10",
        "· nope.com wasn't allowed; nothing changed",
        "· mail.example.org is allowed through example.org, so nothing changed. Remove example.org to block it.",
    ]
    assert "192.168.1.10" in config.read_text() and before != config.read_text()


def test_allow_saves_the_valid_sites_and_fails_on_the_rest(config, capsys):
    assert allow("not a domain", "github.com", "github") == 1
    assert load_config(config).allowlist == ["localhost", "127.0.0.1", "github.com"]
    assert capsys.readouterr().out.splitlines() == [
        '✗ "not a domain" isn\'t a site name. Try a hostname like example.com',
        "✓ Added github.com (and its subdomains)",
        '✗ "github" isn\'t a site name. Try a hostname like example.com'
        " (to allow a name without a dot, add it with `zenpilot config edit`)",
    ]
    assert allow("", remove=True) == 1


def test_allow_lists_and_removes_sites_allowed_for_a_while(config, capsys):
    safety.grant("jobs.example.org")
    safety.grant("other.example.org")
    allow()
    assert "For now: jobs.example.org (until " in capsys.readouterr().out
    assert allow("jobs.example.org", remove=True) == 0
    assert list(safety.grants()) == ["other.example.org"]
    assert capsys.readouterr().out == "✓ Removed jobs.example.org\n"
    allow()
    assert "For now: other.example.org" in capsys.readouterr().out


def test_allow_remove_keeps_a_site_granted_meanwhile(config, monkeypatch, capsys):
    safety.grant("jobs.example.org")
    allow("github.com")
    write = cli.set_config_value

    def write_while_the_server_grants(key, value):
        write(key, value)
        safety.grant("new.example.org")  # a popup answered in a running server

    monkeypatch.setattr(cli, "set_config_value", write_while_the_server_grants)
    assert allow("github.com", "jobs.example.org", "jobs.example.org", remove=True) == 0
    assert list(safety.grants()) == ["new.example.org"]
    assert capsys.readouterr().out.splitlines()[-3:] == [
        "✓ Removed github.com",
        "✓ Removed jobs.example.org",
        "· jobs.example.org wasn't allowed; nothing changed",
    ]


def zenpilot(monkeypatch, *argv) -> int:
    """Run the command line; returns its exit code."""
    monkeypatch.setattr(sys, "argv", ["zenpilot", *argv])
    with pytest.raises(SystemExit) as e:
        cli.main()
    if isinstance(e.value.code, str):  # Python prints it to stderr on the way out
        print(e.value.code, file=sys.stderr)
        return 1
    return e.value.code or 0


def test_config_path_and_get(config, monkeypatch, capsys, tmp_path):
    assert zenpilot(monkeypatch, "config", "path") == 0
    assert capsys.readouterr().out == f"{config}\n"
    assert not config.exists()  # a query doesn't write the default file
    assert zenpilot(monkeypatch, "config", "get", "read_only") == 0
    assert capsys.readouterr().out == "read_only = false\n"
    assert zenpilot(monkeypatch, "config", "get") == 0
    out = capsys.readouterr().out.splitlines()
    assert out[0] == 'allowlist = ["localhost", "127.0.0.1"]' and len(out) == len(safety.SETTINGS)
    assert "profile = (not set)" in out and f'audit_log = "{tmp_path / "state/audit.jsonl"}"' in out
    assert zenpilot(monkeypatch, "config", "get", "reed_only") == 1
    assert "unknown setting 'reed_only' (did you mean 'read_only'?)" in capsys.readouterr().err
    config.write_text("read_only = false\n")  # no allowlist in the file means no sites
    assert zenpilot(monkeypatch, "config", "get", "allowlist") == 0
    assert capsys.readouterr().out == "allowlist = []\n"


def test_config_says_an_unknown_setting_once(config, monkeypatch, capsys):
    config.write_text("reed_only = true\nprompt = false\n")
    for action in ["get", "set"]:
        assert zenpilot(monkeypatch, "config", action, "reed_only", *(["true"] if action == "set" else [])) == 1
        assert capsys.readouterr().err.splitlines() == [
            f"zenpilot: unknown setting 'prompt' (did you mean 'prompts'?) in {config}",  # still says the others
            "zenpilot: unknown setting 'reed_only' (did you mean 'read_only'?)",
        ]


def test_config_set(config, monkeypatch, capsys):
    for argv, out in [
        (["read_only", "true"], "✓ read_only = true"),
        (["read_only", "true"], "· read_only was already true"),
        (["port", "9333"], "✓ port = 9333"),
        (["profile", "Default (release)"], '✓ profile = "Default (release)"'),
        (["allowlist", "localhost", "https://GitHub.com/x", "github.com"], '✓ allowlist = ["localhost", "github.com"]'),
        (["upload_dirs"], "· upload_dirs was already []"),
        (["upload_dirs", "~/Documents/CV"], '✓ upload_dirs = ["~/Documents/CV"]'),
    ]:
        assert zenpilot(monkeypatch, "config", "set", *argv) == 0, argv
        assert capsys.readouterr().out == out + "\n"
    cfg = load_config(config)
    assert cfg.read_only is True and cfg.port == 9333 and cfg.profile == "Default (release)"
    assert cfg.allowlist == ["localhost", "github.com"]
    assert "# true lets Claude look" in config.read_text()  # comments survive


@pytest.mark.parametrize(
    "argv, error",
    [
        (["read_only", "yes"], 'read_only must be true or false (got "yes")'),
        (["read_only", "True"], 'read_only must be true or false (got "True")'),
        (["read_only"], "read_only takes one value"),
        (["read_only", "true", "false"], "read_only takes one value"),
        (["port", "abc"], 'port must be a number from 1 to 65535 (got "abc")'),
        (["port", "99999"], "port must be a number from 1 to 65535 (got 99999)"),
        (["profile", "Default", "(release)"], "profile takes one value, in quotes if it has spaces"),
        (["allowlist", "not a domain"], '"not a domain" isn\'t a site name'),
        (["prompt", "false"], "unknown setting 'prompt' (did you mean 'prompts'?)"),
    ],
)
def test_config_set_rejects_bad_values(config, monkeypatch, capsys, argv, error):
    load_config(config)
    before = config.read_text()
    assert zenpilot(monkeypatch, "config", "set", *argv) == 1
    assert error in capsys.readouterr().err
    assert config.read_text() == before


def test_config_set_fixes_a_bad_setting(config, monkeypatch, capsys):
    config.write_text('read_only = "false"\nport = "abc"\n')
    assert zenpilot(monkeypatch, "config", "set", "read_only", "false") == 1
    assert capsys.readouterr().out.splitlines() == [
        "✓ read_only = false",
        f'✗ {config}: port must be a number from 1 to 65535 (got "abc")',
    ]
    assert zenpilot(monkeypatch, "config", "set", "port", "9222") == 0
    assert load_config(config).read_only is False


@pytest.mark.parametrize(
    "line, argv, fixed",
    [
        ("read_only = 1", ["read_only", "true"], "read_only = true"),
        ("read_only = 0", ["read_only", "false"], "read_only = false"),
        ("port = true", ["port", "1"], "port = 1"),
    ],
)
def test_config_set_fixes_a_value_of_the_wrong_type(config, monkeypatch, capsys, line, argv, fixed):
    config.write_text(line + "\n")  # equal in Python (1 == True), but not a valid setting
    assert zenpilot(monkeypatch, "config", "set", *argv) == 0
    assert capsys.readouterr().out == f"✓ {fixed}\n"
    assert config.read_text() == fixed + "\n"


def test_config_edit(config, monkeypatch, capsys, tmp_path):
    edits = []

    def editor(cmd, **kw):
        edits.append(cmd)
        config.write_text("reed_only = true\n")
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(cli.subprocess, "run", editor)
    monkeypatch.setenv("VISUAL", "code --wait")
    assert zenpilot(monkeypatch, "config", "edit") == 0
    assert edits == [["code", "--wait", str(config)]]
    out = capsys.readouterr()
    assert "✓ Settings are valid" in out.out and "did you mean 'read_only'" in out.err
    monkeypatch.setattr(cli.subprocess, "run", lambda cmd, **kw: config.write_text("port = 0\n"))
    assert zenpilot(monkeypatch, "config", "edit") == 1
    assert "port must be a number" in capsys.readouterr().out


def test_config_edit_without_an_editor_prints_the_path(config, monkeypatch, capsys):
    monkeypatch.delenv("VISUAL", raising=False)
    monkeypatch.delenv("EDITOR", raising=False)
    monkeypatch.setattr(cli.subprocess, "run", lambda *a, **kw: pytest.fail("ran an editor"))
    assert zenpilot(monkeypatch, "config", "edit") == 0
    assert capsys.readouterr().out.endswith(f"any text editor:\n{config}\n") and config.exists()
    monkeypatch.setenv("EDITOR", "no-such-editor")

    def missing(cmd, **kw):
        raise FileNotFoundError(cmd[0])

    monkeypatch.setattr(cli.subprocess, "run", missing)
    assert zenpilot(monkeypatch, "config", "edit") == 0
    assert "Couldn't run no-such-editor" in capsys.readouterr().out


def test_commands_print_config_warnings(config, monkeypatch, capsys):
    config.write_text("reed_only = true\n")
    assert zenpilot(monkeypatch, "allow") == 0
    err = capsys.readouterr().err
    assert err == f"zenpilot: unknown setting 'reed_only' (did you mean 'read_only'?) in {config}\n"


def test_version_and_help(monkeypatch, capsys):
    assert zenpilot(monkeypatch, "--version") == 0
    assert capsys.readouterr().out == f"zenpilot {cli.importlib.metadata.version('zenpilot')}\n"
    assert zenpilot(monkeypatch, "--help") == 0
    out = capsys.readouterr().out
    assert "zenpilot allow github.com" in out and f"settings: {cli.CONFIG_PATH}" in out and "docs: https://" in out


def test_zenpilot_in_a_terminal_prints_help(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["zenpilot"])
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(cli, "_update", lambda: pytest.fail("would start the server"))
    cli.main()
    assert "zenpilot setup" in capsys.readouterr().out


@pytest.fixture
def fake_setup(config, zen_dir, tmp_path, monkeypatch):
    """setup() in a terminal, with Zen already listening, no `claude` on PATH and Claude Desktop installed."""
    answers = []
    monkeypatch.setattr(cli, "_interactive", lambda: True)
    monkeypatch.setattr("builtins.input", lambda prompt="": print(prompt) or answers.pop(0))
    monkeypatch.setattr(zen, "command", lambda: ["zen"])
    monkeypatch.setattr(zen, "holder", lambda path: None)
    monkeypatch.setattr(zen, "port_open", lambda port: True)
    monkeypatch.setattr(cli.shutil, "which", lambda name: None)
    monkeypatch.setattr(cli, "server_command", lambda: ["/opt/bin/zenpilot"])
    (tmp_path / "Claude").mkdir()
    monkeypatch.setattr(cli, "DESKTOP_CONFIG", tmp_path / "Claude/claude_desktop_config.json")

    async def tabs(port):
        print("✓ Connected to Zen")
        return True

    monkeypatch.setattr(cli, "_print_tabs", tabs)
    (zen_dir / "Profiles/x.Default (release)").mkdir(parents=True)
    return answers


def setup(**kw):
    return cli.setup(argparse.Namespace(**{"profile": None, "no_register": False, "no_launch": False} | kw))


def test_setup_checks_the_choice_and_confirms_the_everyday_profile(fake_setup, config, capsys):
    fake_setup += ["5", "x", "2", "n", "2", "yes", ""]  # then Enter: no sites to allow now
    assert setup() == 0
    out = capsys.readouterr().out
    assert out.count("Pick a number from 1 to 2.") == 2
    assert out.count("Use your everyday profile? Claude can then act on sites you're logged into") == 2
    assert load_config(config).profile == "Default (release)"


def test_setup_says_what_it_did_and_what_to_do_next(fake_setup, zen_dir, config, capsys):
    fake_setup += ["", "github.com"]  # the recommended profile, then a site
    assert setup() == 0
    out = capsys.readouterr().out
    assert "Use your everyday profile?" not in out
    assert "✓ Prepared the profile for Claude (kept Zen's protections on, skipped the welcome screen)" in out
    assert "remote.prefs.recommended" not in out and zen.is_safe(zen_dir / "Profiles/abc.zenpilot")
    assert "✓ Added github.com" in out
    assert (
        "isn't on PATH, skipped. Once it is, run:\n    claude mcp add --scope user zenpilot -- /opt/bin/zenpilot" in out
    )
    assert out.endswith(
        "✓ Connected to Zen\n\nNext: ask Claude to open example.com in Zen.\n"
        "Using Claude Desktop? Restart Claude Desktop first.\n"
    )
    fake_setup += ["", ""]
    assert setup(no_launch=True) == 0
    out = capsys.readouterr().out
    assert "✓ The profile is already prepared for Claude" in out and "Claude Desktop: already registered" in out
    assert out.endswith("\nNext: ask Claude to open example.com in Zen.\n")


def test_server_command(tmp_path, monkeypatch):
    monkeypatch.setenv("UV_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setattr(sys, "argv", ["/home/me/.local/bin/zenpilot", "setup"])
    assert cli.server_command() == ["/home/me/.local/bin/zenpilot"]
    monkeypatch.setattr(sys, "prefix", str(tmp_path / "cache/archive-v0/abc"))
    monkeypatch.setattr(cli.shutil, "which", lambda name: f"/opt/bin/{name}")
    assert cli.server_command() == ["/opt/bin/uvx", "zenpilot"]


def test_register_desktop_keeps_other_settings(tmp_path):
    path = tmp_path / "claude_desktop_config.json"
    path.write_text(json.dumps({"mcpServers": {"other": {"command": "x"}}, "preferences": {"a": 1}}))
    assert "registered;" in cli.register_desktop(["/opt/bin/uvx", "zenpilot"], path)
    assert "already" in cli.register_desktop(["/opt/bin/uvx", "zenpilot"], path)
    data = json.loads(path.read_text())
    assert data["preferences"] == {"a": 1} and data["mcpServers"]["other"] == {"command": "x"}
    assert data["mcpServers"]["zenpilot"] == {"command": "/opt/bin/uvx", "args": ["zenpilot"]}
    assert "not installed" in cli.register_desktop(["x"], tmp_path / "missing/config.json")


@pytest.fixture
def browser_and_clipboard(monkeypatch):
    """webbrowser.open and the clipboard tools, faked. Set "browser" to False for a machine without one."""
    env = {"browser": True, "clipboard": True, "opened": [], "copied": []}

    def open_url(url):
        env["opened"].append(url)
        if env["browser"] is None:
            raise cli.webbrowser.Error("no browser")
        return env["browser"]

    def run(cmd, input=None, **kw):
        if not env["clipboard"]:
            raise subprocess.CalledProcessError(1, cmd)
        env["copied"].append(input)
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(cli.webbrowser, "open", open_url)
    monkeypatch.setattr(cli.subprocess, "run", run)
    monkeypatch.setattr(cli.shutil, "which", lambda name: f"/usr/bin/{name}")
    return env


def report(file, issue=True):
    return cli.report(argparse.Namespace(list=False, file=str(file), issue=issue))


def test_report_issue_opens_the_link_and_prints_it(config, tmp_path, browser_and_clipboard, capsys):
    (tmp_path / "r.md").write_text("### 1. upload a file\nno tool\n")
    assert report(tmp_path / "r.md") == 0
    url = browser_and_clipboard["opened"][0]
    out = capsys.readouterr().out
    assert url.startswith("https://github.com/beSaif/zenpilot/issues/new?title=Couldn%27t%3A%20upload%20a%20file")
    assert out.endswith(f"Opened the issue in your browser:\n{url}\n") and "anything private" in out
    assert browser_and_clipboard["copied"] == []


@pytest.mark.parametrize("browser", [False, None])  # webbrowser.open said no, or raised
def test_report_issue_without_a_browser_prints_the_link(config, tmp_path, browser_and_clipboard, capsys, browser):
    browser_and_clipboard["browser"] = browser
    (tmp_path / "r.md").write_text("### 1. upload a file\nno tool\n")
    assert report(tmp_path / "r.md") == 0
    assert capsys.readouterr().out.endswith(
        f"Couldn't open a browser. Open this link:\n{browser_and_clipboard['opened'][0]}\n"
    )


def test_report_issue_too_long_for_a_link(config, tmp_path, browser_and_clipboard, capsys):
    long = "### 1. upload a file\n" + "x" * 10_000 + "\n"
    (tmp_path / "r.md").write_text(long)
    assert report(tmp_path / "r.md") == 0
    assert browser_and_clipboard["copied"] == [long]
    assert "so it's on your clipboard: paste it into the issue." in capsys.readouterr().out
    browser_and_clipboard["clipboard"] = False  # every clipboard tool fails
    assert report(tmp_path / "r.md") == 0
    out = capsys.readouterr().out
    assert f"so paste it from {tmp_path / 'r.md'} into the issue." in out and "issues/new?" in out


def test_report_of_a_missing_or_unreadable_file(config, tmp_path, capsys):
    assert report(tmp_path / "nope.md", issue=False) == 1
    assert capsys.readouterr().out == f"No report at {tmp_path / 'nope.md'}\n"
    assert report(tmp_path, issue=False) == 1
    assert capsys.readouterr().out == f"Can't read {tmp_path}: Is a directory\n"
    (tmp_path / "bin.md").write_bytes(b"\xff\xfe\x00")
    assert report(tmp_path / "bin.md", issue=False) == 1
    assert capsys.readouterr().out == f"Can't read {tmp_path / 'bin.md'}: not a text file\n"


def test_log_prints_a_timeline(tmp_path, monkeypatch, capsys):
    path = tmp_path / "config.toml"
    log = tmp_path / "audit.jsonl"
    path.write_text(f'audit_log = "{log}"\n')
    monkeypatch.setattr(cli, "load_config", lambda: load_config(path))
    site = "career55.sapsf.eu"
    calls = [
        {"tool": "click", "params": {"ref": "r55", "element": 'button "Next"'}, "domain": site, "ok": True},
        {"tool": "upload", "params": {"ref": "r9", "paths": ["/d/cv.pdf"], "element": 'file "CV"'}, "domain": site},
        {"tool": "read_page", "params": {"tab_id": "t5"}, "ok": False, "error": "Unknown tab id 't5'. Call list_tabs."},
    ]
    lines = [json.dumps({"ts": f"2026-10-28T06:4{i}:00+00:00", "ms": 1, "ok": True} | c) for i, c in enumerate(calls)]
    log.write_text("\n".join([lines[0], "not json", *lines[1:]]) + "\n")
    cli.log(type("Args", (), {"n": 50, "errors": False}))
    out = capsys.readouterr().out.splitlines()
    assert len(out) == 4
    assert out[0].split() == ["Time", "Tool", "Target", "Site", "Result"]
    assert out[0].index("Tool") == out[1].index("click") and out[0].index("Site") == out[1].index(site)
    assert 'click      r55 button "Next"' in out[1] and out[1].endswith(f"{site}  ok")
    assert 'upload     r9 file "CV": cv.pdf' in out[2]
    assert out[3].endswith("✗ Unknown tab id 't5'")
    cli.log(type("Args", (), {"n": 1, "errors": True}))
    assert capsys.readouterr().out.count("\n") == 2  # the header and the call


def test_log_fits_long_calls_in_120_columns(tmp_path, monkeypatch, capsys):
    path, log = tmp_path / "config.toml", tmp_path / "audit.jsonl"
    path.write_text(f'audit_log = "{log}"\n')
    monkeypatch.setattr(cli, "load_config", lambda: load_config(path))
    record = {
        "ts": "2026-10-28T06:40:00+00:00",
        "tool": "read_network_requests",
        "params": {"url": "https://example.com/" + "a" * 200},
        "domain": "a-very-long-subdomain.of.some-site.example.com",
        "ok": False,
        "error": "x" * 300,
    }
    log.write_text(json.dumps(record) + "\n")
    cli.log(type("Args", (), {"n": 0, "errors": False}))
    out = capsys.readouterr().out.splitlines()
    assert max(len(line) for line in out) == 120 and out[1].endswith("…")
    assert "read_network_requests  https://example.com/aaa" in out[1]
    cli.log(type("Args", (), {"n": 0, "errors": True}))
    log.write_text(json.dumps(record | {"ok": True}) + "\n")
    capsys.readouterr()
    cli.log(type("Args", (), {"n": 0, "errors": True}))
    assert capsys.readouterr().out == "No failed calls.\n"


@pytest.fixture
def tool_env(tmp_path, monkeypatch):
    """zenpilot running from a `uv tool install` of 0.4.1, with uv, the upgrade and the restart faked."""
    tools = tmp_path / "tools"
    monkeypatch.setenv("UV_TOOL_DIR", str(tools))
    monkeypatch.delenv("ZENPILOT_UPDATED", raising=False)
    monkeypatch.setattr(sys, "prefix", str(tools / "zenpilot"))
    monkeypatch.setattr(cli.shutil, "which", lambda name: "/opt/bin/uv")
    env = {"installed": "0.4.1", "on_pypi": "0.4.1", "calls": []}
    monkeypatch.setattr(cli.importlib.metadata, "version", lambda name: env["installed"])
    monkeypatch.setattr(cli.os, "execv", lambda path, argv: env["calls"].append(("restart", path)))

    def run(cmd, **kw):
        env["calls"].append(("run", cmd[1:]))
        env["installed"] = env["on_pypi"]
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(cli.subprocess, "run", run)
    return env


def test_update_restarts_into_a_newer_version(tool_env):
    tool_env["on_pypi"] = "0.4.3"
    cli._update()
    assert tool_env["calls"] == [("run", ["tool", "upgrade", "zenpilot"]), ("restart", sys.argv[0])]
    assert cli.os.environ["ZENPILOT_UPDATED"] == "1"  # the restarted one doesn't check again


def test_update_runs_the_installed_version_when_nothing_is_newer(tool_env):
    cli._update()
    assert tool_env["calls"] == [("run", ["tool", "upgrade", "zenpilot"])]


def test_update_leaves_a_clone_or_the_desktop_extension_alone(tool_env, monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "prefix", str(tmp_path / "zenpilot-clone/.venv"))
    cli._update()
    assert tool_env["calls"] == []


def test_update_offline_or_slow_runs_the_installed_version(tool_env, monkeypatch):
    def slow(cmd, **kw):
        raise subprocess.TimeoutExpired(cmd, 20)

    monkeypatch.setattr(cli.subprocess, "run", slow)
    cli._update()
    assert tool_env["calls"] == [] and tool_env["installed"] == "0.4.1"


@pytest.fixture
def desktop(tmp_path, monkeypatch):
    """A Claude Desktop folder holding the extension: manifest 0.5.1, updated itself to 0.6.0."""
    base = tmp_path / "Claude"
    ext = base / "Claude Extensions/local.mcpb.besaif.zenpilot"
    (ext / ".venv/lib/python3.14/site-packages/zenpilot-0.6.0.dist-info").mkdir(parents=True)
    (ext / "manifest.json").write_text(json.dumps({"name": "zenpilot", "version": "0.5.1"}))
    (base / "Claude Extensions Settings").mkdir()
    monkeypatch.setattr(cli, "DESKTOP_CONFIG", base / "claude_desktop_config.json")
    monkeypatch.setattr(cli, "CLAUDE_CODE_CONFIG", tmp_path / "claude.json")
    monkeypatch.setattr(cli, "load_config", lambda: load_config(tmp_path / "config.toml"))
    monkeypatch.setattr(zen, "command", lambda: ["zen"])
    monkeypatch.setattr(zen, "installed_at", lambda: "/zen")
    monkeypatch.setattr(zen, "port_open", lambda port: False)
    return base


def set_extension_enabled(base, enabled):
    (base / "Claude Extensions Settings/local.mcpb.besaif.zenpilot.json").write_text(json.dumps({"isEnabled": enabled}))


def register_on_desktop(base):
    (base / "claude_desktop_config.json").write_text(json.dumps({"mcpServers": {"zenpilot": {"command": "zp"}}}))


def test_doctor_shows_the_version_the_extension_really_runs(desktop, capsys):
    set_extension_enabled(desktop, True)
    assert cli.doctor(None) == 0
    out = capsys.readouterr().out
    assert "extension local.mcpb.besaif.zenpilot: zenpilot 0.6.0" in out
    assert f"zenpilot {cli.importlib.metadata.version('zenpilot')} in {sys.prefix}" in out


def test_doctor_flags_two_zenpilots_in_claude_desktop(desktop, capsys):
    set_extension_enabled(desktop, True)
    register_on_desktop(desktop)
    assert cli.doctor(None) == 1
    assert "more than one zenpilot" in capsys.readouterr().out


def test_doctor_ignores_a_disabled_extension(desktop, capsys):
    set_extension_enabled(desktop, False)
    register_on_desktop(desktop)
    assert cli.doctor(None) == 0
    out = capsys.readouterr().out
    assert "disabled" in out and "more than one" not in out
