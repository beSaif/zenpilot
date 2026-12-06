"""The native host: framing, chunks, socket checks, keys, manifests, profile detection and the relay."""

import base64
import io
import json
import os
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest

from zenpilot import cli, enginesock, host, keychain, safety, zen
from zenpilot.safety import load_config, set_config_value

REAL_MANIFEST_DIR = host.manifest_dir  # before conftest points it at a temp folder


def frames_of(msg) -> io.BytesIO:
    buf = io.BytesIO()
    host.write_message(buf, msg)
    buf.seek(0)
    return buf


# --- framing and chunks --------------------------------------------------------------------------


def test_a_message_round_trips_with_native_length_framing():
    buf = frames_of({"type": "hello", "id": "1", "versions": [1, 1], "text": "héllo"})
    head = buf.getvalue()[:4]
    assert int.from_bytes(head, sys.byteorder) == len(buf.getvalue()) - 4
    assert host.read_message(buf) == {"type": "hello", "id": "1", "versions": [1, 1], "text": "héllo"}
    assert host.read_message(buf) is None  # end of input


def test_a_cut_off_message_reads_as_the_end():
    data = frames_of({"type": "ok", "re": "1"}).getvalue()
    assert host.read_message(io.BytesIO(data[:-2])) is None
    assert host.read_message(io.BytesIO(data[:3])) is None


def test_big_messages_go_out_in_chunks_under_one_megabyte():
    big = {"type": "chat", "re": "7", "messages": [{"role": "assistant", "text": "é" * 1_500_000}]}
    buf = frames_of(big)
    chunks = []
    while (m := host.read_message(buf)) is not None:
        chunks.append(m)
    assert len(chunks) == 5 and all(c["type"] == "chunk" for c in chunks)
    assert [c["seq"] for c in chunks] == [0, 1, 2, 3, 4] and [c["last"] for c in chunks] == [False] * 4 + [True]
    assert len({c["of"] for c in chunks}) == 1
    assert all(len(json.dumps(c)) + 4 <= host.MAX_MESSAGE for c in chunks)
    assert all("=" not in c["data"] for c in chunks[:-1])  # slices of 3n bytes: no padding inside
    joiner = host.Joiner()
    assert [joiner.add(c) for c in chunks[:-1]] == [None] * 4
    assert joiner.add(chunks[-1]) == big


def test_joiner_takes_slices_of_the_base64_too():
    text = json.dumps({"type": "key.set", "id": "3", "provider": "openai", "key": "sk-" + "a" * 50}).encode()
    b64 = base64.b64encode(text).decode()
    pieces = [b64[i : i + 7] for i in range(0, len(b64), 7)]  # cut anywhere, as JS might slice the string
    joiner = host.Joiner()
    out = [
        joiner.add({"type": "chunk", "of": "x", "seq": n, "last": n == len(pieces) - 1, "data": p})
        for n, p in enumerate(pieces)
    ]
    assert out[-1] == json.loads(text) and out[:-1] == [None] * (len(pieces) - 1)
    # Each slice base64'd on its own, padding and all.
    padded = [base64.b64encode(text[i : i + 10]).decode() for i in range(0, len(text), 10)]
    out = [
        joiner.add({"type": "chunk", "of": "y", "seq": n, "last": n == len(padded) - 1, "data": p})
        for n, p in enumerate(padded)
    ]
    assert out[-1] == json.loads(text)


def test_joiner_passes_other_messages_and_refuses_broken_series():
    joiner = host.Joiner()
    assert joiner.add({"type": "hello", "id": "1"}) == {"type": "hello", "id": "1"}
    assert joiner.add({"type": "chunk", "of": "z", "seq": 1, "last": False, "data": "e30="}) is None
    with pytest.raises(ValueError, match="missing"):
        joiner.add({"type": "chunk", "of": "z", "seq": 2, "last": True, "data": "e30="})
    with pytest.raises(ValueError, match="of, seq and data"):
        joiner.add({"type": "chunk", "seq": 0})


# --- socket folder checks ------------------------------------------------------------------------


def test_socket_lives_in_state_unless_the_path_is_too_long(state_dir, monkeypatch):
    monkeypatch.setattr(safety, "STATE_DIR", Path("/s"))
    assert enginesock.socket_path() == Path("/s/engine/engine.sock")
    monkeypatch.setattr(safety, "STATE_DIR", Path("/" + "x" * 90))
    monkeypatch.setattr(tempfile, "tempdir", "/short")
    assert enginesock.socket_path() == Path(f"/short/zenpilot-{os.getuid()}/engine.sock")


def test_socket_folder_is_made_private_and_symlinks_are_refused(tmp_path):
    made = enginesock.secure_dir(tmp_path / "a" / "engine")
    assert stat.S_IMODE(made.stat().st_mode) == 0o700
    os.chmod(made, 0o755)
    enginesock.secure_dir(made)
    assert stat.S_IMODE(made.stat().st_mode) == 0o700
    (tmp_path / "link").symlink_to(made)
    with pytest.raises(enginesock.SocketDirError, match="symlink"):
        enginesock.secure_dir(tmp_path / "link")
    (tmp_path / "file").write_text("")
    with pytest.raises(enginesock.SocketDirError, match="not a plain folder"):
        enginesock.secure_dir(tmp_path / "file")


def test_someone_elses_socket_folder_is_refused(tmp_path, monkeypatch):
    (tmp_path / "theirs").mkdir(mode=0o700)
    monkeypatch.setattr(os, "getuid", lambda: os.stat(tmp_path).st_uid + 1)
    with pytest.raises(enginesock.SocketDirError, match="another user"):
        enginesock.secure_dir(tmp_path / "theirs")


def test_token_is_private_and_a_symlinked_token_is_refused(state_dir):
    token = enginesock.write_token()
    assert len(token) == 64 and enginesock.read_token() == token
    assert stat.S_IMODE(enginesock.token_path().stat().st_mode) == 0o600
    enginesock.token_path().unlink()
    enginesock.token_path().symlink_to(state_dir / "elsewhere")
    with pytest.raises(enginesock.SocketDirError):
        enginesock.read_token()


def test_one_engine_holds_the_lock(state_dir):
    assert enginesock.running_pid() is None
    lock = enginesock.take_lock()
    assert lock and enginesock.running_pid() == os.getpid()
    lock.close()
    assert enginesock.running_pid() is None


# --- keychain (mocked) ---------------------------------------------------------------------------


class Commands:
    """Stands in for keychain._run, keeping a fake store keyed by account."""

    def __init__(self):
        self.calls, self.store = [], {}

    def __call__(self, cmd, stdin=None):
        self.calls.append((cmd, stdin))
        if cmd[1:2] == ["-i"]:  # security -i: the command arrives on stdin
            account = stdin.split(" -a ")[1].split()[0]
            self.store[account] = stdin.split(' -w "')[1].split('"')[0]
            out, code = "", 0
        elif "find-generic-password" in cmd or "lookup" in cmd:
            account = cmd[cmd.index("-a" if "-a" in cmd else "account") + 1]
            out, code = (self.store[account] + "\n", 0) if account in self.store else ("", 44)
        elif "store" in cmd:
            self.store[cmd[-1]] = stdin
            out, code = "", 0
        else:  # delete / clear
            out, code = "", 0 if self.store.pop(cmd[cmd.index("-a" if "-a" in cmd else "account") + 1], None) else 44
        return subprocess.CompletedProcess(cmd, code, out, "")


def test_mac_keychain_keeps_keys_off_the_command_line(monkeypatch):
    run = Commands()
    monkeypatch.setattr(keychain, "MAC", True)
    monkeypatch.setattr(keychain, "_run", run)
    assert keychain.get("anthropic") is None
    keychain.put("anthropic", "sk-ant-secret")
    assert keychain.get("anthropic") == "sk-ant-secret"
    assert all("sk-ant-secret" not in " ".join(cmd) for cmd, _ in run.calls)
    assert all(cmd[0] == "/usr/bin/security" for cmd, _ in run.calls)
    assert run.calls[1][0] == ["/usr/bin/security", "-i"] and "-s zenpilot -a anthropic" in run.calls[1][1]
    keychain.put("anthropic", None)
    keychain.put("anthropic", None)  # deleting what isn't there is fine
    assert keychain.get("anthropic") is None
    with pytest.raises(keychain.KeychainError):
        keychain.put("openai", 'sk" -A')


def test_linux_uses_secret_tool_when_it_is_there(monkeypatch):
    run = Commands()
    monkeypatch.setattr(keychain, "_secret_tool", lambda: "/usr/bin/secret-tool")
    monkeypatch.setattr(keychain, "_run", run)
    keychain.put("openai", "sk-open")
    assert keychain.get("openai") == "sk-open"
    assert run.calls[0] == (
        ["/usr/bin/secret-tool", "store", "--label=zenpilot openai", "service", "zenpilot", "account", "openai"],
        "sk-open",
    )


def test_without_secret_tool_keys_go_to_a_private_file(state_dir, capsys):
    keychain.put("openai", "sk-file")
    assert keychain.get("openai") == "sk-file"
    assert stat.S_IMODE((state_dir / "keys.json").stat().st_mode) == 0o600
    assert "no secret-tool" in capsys.readouterr().err
    keychain.put("openai", None)
    assert keychain.get("openai") is None


def test_storage_key_is_made_once_and_sent_with_the_keys(state_dir):
    keychain.put("anthropic", "sk-ant")
    first = keychain.keys_message()
    assert first == {"type": "keys", "anthropic": "sk-ant", "openai": None, "storage": first["storage"]}
    assert len(first["storage"]) == 64 and keychain.keys_message()["storage"] == first["storage"]


# --- manifest ------------------------------------------------------------------------------------


def test_register_writes_the_manifest_zen_reads(native_hosts, tmp_path):
    exe = tmp_path / "bin/zenpilot-host"
    exe.parent.mkdir()
    exe.write_text("#!/bin/sh\n")
    exe.chmod(0o755)
    path = host.register(exe)
    assert path == native_hosts / "zenpilot.json"
    assert json.loads(path.read_text()) == {
        "name": "zenpilot",
        "description": "zenpilot helper for the sidebar",
        "path": str(exe),
        "type": "stdio",
        "allowed_extensions": ["sidebar@zenpilot.codesaif.dev"],
    }
    assert host.registered()["path"] == str(exe)
    assert host.register(exe, name="zenpilot_test").name == "zenpilot_test.json"
    assert host.unregister() and not host.unregister() and host.registered() is None
    with pytest.raises(ValueError, match="absolute"):
        host.register(Path("bin/zenpilot-host"))
    with pytest.raises(ValueError):
        host.register(tmp_path / "missing")


def test_manifests_go_in_mozillas_folders(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr(zen, "MAC", True)
    assert REAL_MANIFEST_DIR() == tmp_path / "Library/Application Support/Mozilla/NativeMessagingHosts"
    monkeypatch.setattr(zen, "MAC", False)
    assert REAL_MANIFEST_DIR() == tmp_path / ".mozilla/native-messaging-hosts"


def test_uvx_installs_have_no_stable_path_to_register(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("UV_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setattr(sys, "prefix", str(tmp_path / "cache/archive-v0/abc"))
    assert host.temporary_install() and host.launcher() is None
    assert cli.register_host().startswith("· Sidebar: zenpilot runs from uvx's cache")
    assert host.registered() is None


def test_setup_registers_the_launcher_next_to_zenpilot(tmp_path, monkeypatch):
    monkeypatch.setenv("UV_CACHE_DIR", str(tmp_path / "cache"))
    (tmp_path / "bin").mkdir()
    for name in ("zenpilot", "zenpilot-host"):
        (tmp_path / "bin" / name).write_text("#!/bin/sh\n")
        (tmp_path / "bin" / name).chmod(0o755)
    monkeypatch.setattr(sys, "argv", [str(tmp_path / "bin/zenpilot"), "setup"])
    assert cli.register_host().startswith("✓ Sidebar: registered the helper with Zen")
    assert host.registered()["path"] == str(tmp_path / "bin/zenpilot-host")


# --- which browser and profile -------------------------------------------------------------------


def test_profile_detection_walks_past_shims_to_the_browser(monkeypatch, tmp_path):
    tree = {
        500: (400, "/bin/sh"),
        400: (300, "/Users/me/Library/Application Support/zenpilot/python/bin/python3"),
        300: (1, "/Applications/Zen.app/Contents/MacOS/zen"),
    }
    monkeypatch.setattr(host, "_parent", tree.get)
    assert host.browser_pid(500) == 300
    assert host.browser_pid(400) == 300
    monkeypatch.setattr(host, "_parent", {500: (1, "/usr/bin/login")}.get)
    assert host.browser_pid(500) is None


def test_profile_comes_from_the_lock_the_browser_holds(monkeypatch, tmp_path):
    a, b = tmp_path / "Profiles/a.default", tmp_path / "Profiles/b.zp-test-host"
    monkeypatch.setattr(zen, "_profiles", lambda: {"Default (release)": a, "zp-test-host": b})
    monkeypatch.setattr(zen, "MAC", True)
    monkeypatch.setattr(host, "_locked_profile", lambda pid: b if pid == 300 else None)
    monkeypatch.setattr(zen, "holder", lambda path: None)
    assert host.profile_of(300) == "zp-test-host"
    monkeypatch.setattr(zen, "MAC", False)  # Linux: the lock symlink, through zen.holder
    monkeypatch.setattr(zen, "holder", lambda path: 300 if path == a else None)
    assert host.profile_of(300) == "Default (release)"
    assert host.profile_of(301) is None


def test_detect_cross_checks_the_chat_port(monkeypatch, config, capsys):
    monkeypatch.setattr(host, "browser_pid", lambda: 300)
    monkeypatch.setattr(host, "profile_of", lambda pid: "zp-test-host")
    monkeypatch.setattr(host, "_port_holder", lambda port: 300)
    assert host.detect() == {
        "profile": "zp-test-host",
        "chat_profile": "zp-test-host",
        "browser_pid": 300,
        "port": 9223,
        "remote": True,
    }
    monkeypatch.setattr(host, "_port_holder", lambda port: 999)
    assert host.detect()["remote"] is False
    assert "held by another Zen (pid 999)" in capsys.readouterr().err


# --- [chat] config -------------------------------------------------------------------------------


@pytest.fixture
def config(tmp_path, monkeypatch):
    path = tmp_path / "config.toml"
    monkeypatch.setattr(safety, "CONFIG_PATH", path)
    monkeypatch.setattr(cli, "CONFIG_PATH", path)
    monkeypatch.setattr(load_config, "__defaults__", (path,))
    monkeypatch.setattr(set_config_value, "__defaults__", (path,))
    return path


def test_chat_shares_mcps_port_only_on_the_same_profile(config):
    config.write_text('profile = "zenpilot"\nport = 9300\n')
    cfg = load_config(config)
    assert safety.chat_target(cfg, "zenpilot") == ("zenpilot", 9300)
    assert safety.chat_target(cfg, "Default (release)") == ("Default (release)", 9223)
    assert safety.chat_target(cfg) == (None, 9223)
    config.write_text('profile = "zenpilot"\nport = 9300\n\n[chat]\nprofile = "zp-test-host"\nport = 9414\n')
    cfg = load_config(config)
    assert (cfg.chat_profile, cfg.chat_port, cfg.warnings) == ("zp-test-host", 9414, [])
    assert safety.chat_target(cfg, "zenpilot") == ("zp-test-host", 9414)


def test_chat_settings_are_checked(config):
    config.write_text('[chat]\nport = "x"\nprofle = "a"\n')
    with pytest.raises(ValueError, match=r"\[chat\] port must be a number"):
        load_config(config)
    config.write_text('[chat]\nprofle = "a"\n')
    assert load_config(config).warnings == ["[chat]: unknown setting 'profle'"]


def test_setting_a_top_level_key_never_lands_in_the_chat_table(config):
    config.write_text('port = 9222\n\n[chat]\nprofile = "zp-test-host"\nport = 9414\n')
    set_config_value("profile", "zenpilot")
    set_config_value("port", 9300)
    cfg = load_config(config)
    assert (cfg.profile, cfg.port, cfg.chat_profile, cfg.chat_port) == ("zenpilot", 9300, "zp-test-host", 9414)
    assert config.read_text().endswith('[chat]\nprofile = "zp-test-host"\nport = 9414\n')


# --- the relay, with the stand-in engine ---------------------------------------------------------


@pytest.fixture
def engine_env(monkeypatch):
    """A short STATE_DIR shared with the engine subprocess, which runs the fake engine."""
    state = Path(tempfile.mkdtemp(prefix="zph"))
    monkeypatch.setattr(safety, "STATE_DIR", state)
    monkeypatch.setenv("ZENPILOT_STATE", str(state))
    monkeypatch.setenv("ZENPILOT_FAKE_ENGINE", "1")
    yield state
    if pid := enginesock.running_pid():
        os.kill(pid, signal.SIGTERM)
        for _ in range(50):
            if enginesock.running_pid() is None:
                break
            time.sleep(0.1)


class Pipes:
    """The extension's end of the native port, with the host running in a thread."""

    def __init__(self, monkeypatch, info=None):
        r_in, self.w = os.pipe()
        self.r, w_out = os.pipe()
        self.to_host, self.from_host = os.fdopen(self.w, "wb"), os.fdopen(self.r, "rb")
        monkeypatch.setattr(host, "detect", lambda: info or {"profile": "zp-test-host", "browser_pid": 300})
        self.host = host.Host(os.fdopen(r_in, "rb"), os.fdopen(w_out, "wb"))
        self.host.exit = lambda: None
        self.thread = threading.Thread(target=self.host.run, daemon=True)
        self.thread.start()

    def send(self, msg):
        host.write_message(self.to_host, msg)

    def recv(self):
        return host.read_message(self.from_host)

    def close(self):
        self.to_host.close()
        self.thread.join(5)


def test_relay_starts_the_engine_and_carries_the_conversation(engine_env, monkeypatch):
    port = Pipes(monkeypatch)
    try:
        port.send({"type": "hello", "id": "1", "versions": [1, 1], "ext": "0.1.0"})
        hello = port.recv()
        assert hello["type"] == "hello" and hello["re"] == "1" and hello["version"] == 1
        assert hello["profile"] == "zp-test-host" and hello["host"] == host.version() and hello["has_key"] is False
        engine = enginesock.running_pid()
        assert engine and engine != os.getpid()
        assert os.getsid(engine) == engine  # its own session: Zen ending the host's group leaves it running

        port.send({"type": "key.set", "id": "2", "provider": "anthropic", "key": "sk-ant-test"})
        assert port.recv() == {"type": "ok", "re": "2"}
        assert keychain.get("anthropic") == "sk-ant-test"
        port.send({"type": "chat.send", "id": "3", "chat": None, "text": "hi"})
        assert [port.recv()["type"] for _ in range(3)] == ["chat.started", "text.delta", "turn.end"]

        port.send({"type": "fake.big", "id": "4"})
        joiner, whole = host.Joiner(), None
        while whole is None:
            whole = joiner.add(port.recv())
        assert len(whole["messages"][0]["text"]) == 3_000_000

        port.send({"type": "key.set", "id": "5", "provider": "nope", "key": "x"})
        assert port.recv()["code"] == "provider"
    finally:
        port.close()
    log = [json.loads(line) for line in (enginesock.engine_dir() / "fake-engine.log").read_text().splitlines()]
    assert {"auth": {"type": "auth", "host": host.version(), "profile": "zp-test-host", "browser_pid": 300}} in [
        {k: v for k, v in e.items() if k != "t"} for e in log
    ]
    keys = [e["keys"] for e in log if "keys" in e]
    assert keys[0]["anthropic"] is None and keys[-1]["anthropic"] == "***"  # a fresh keys message after key.set
    assert "sk-ant-test" not in json.dumps(log)
    assert enginesock.running_pid() == engine  # the engine outlives the host


def test_hello_gets_no_engine_when_it_cant_start(engine_env, monkeypatch):
    monkeypatch.setattr(host, "engine_command", lambda: [sys.executable, "-c", "pass"])
    monkeypatch.setattr(host, "ENGINE_WAIT", 1)
    port = Pipes(monkeypatch)
    try:
        port.send({"type": "hello", "id": "1", "versions": [1, 1]})
        reply = port.recv()
        assert reply["type"] == "error" and reply["re"] == "1" and reply["code"] == "no_engine"
    finally:
        port.close()


def test_a_bad_token_is_turned_away(engine_env, monkeypatch):
    port = Pipes(monkeypatch)
    try:
        port.send({"type": "hello", "id": "1", "versions": [1, 1]})
        assert port.recv()["type"] == "hello"
    finally:
        port.close()
    enginesock.token_path().write_text("0" * 64)  # the engine keeps its own; the host now reads a wrong one
    port = Pipes(monkeypatch)
    try:
        port.send({"type": "hello", "id": "1", "versions": [1, 1]})
        reply = port.recv()
        assert reply["type"] == "error" and reply["code"] == "no_engine" and reply["re"] == "1"
    finally:
        port.close()
    log = (enginesock.engine_dir() / "fake-engine.log").read_text()
    assert 1 <= log.count("bad token") <= 2  # refused at once, or again on the one retry


def test_doctor_sidebar_checks(native_hosts, tmp_path, monkeypatch, config):
    monkeypatch.setattr(zen, "_profiles", lambda: {"zp-test-host": tmp_path / "p"})
    monkeypatch.setattr(zen, "port_open", lambda port: False)
    checks = []
    cli._sidebar_checks(load_config(config), lambda *a: checks.append(a))
    assert [c[:3] for c in checks] == [("Sidebar", "Sidebar", "na")]
    (tmp_path / "p").mkdir()
    (tmp_path / "p/extensions.json").write_text(json.dumps({"addons": [{"id": host.EXTENSION_ID}]}))
    checks.clear()
    cli._sidebar_checks(load_config(config), lambda *a: checks.append(a))
    by_name = {c[1]: c for c in checks}
    assert by_name["Helper"][2] == "problem" and by_name["Extension"][3] == "in 'zp-test-host'"
    assert by_name["Engine"][2] == "na" and by_name["Profile"][3] == "'zp-test-host'"
    assert by_name["Port"][3].startswith("nothing on port 9223")


def test_doctor_warns_about_two_installs(tmp_path, monkeypatch, config):
    from zenpilot import updater

    (updater.BUNDLE / "bin").mkdir(parents=True)
    (updater.BUNDLE / "bin/zenpilot").write_text("")
    monkeypatch.setenv("UV_TOOL_DIR", str(tmp_path / "tools"))
    (tmp_path / "tools/zenpilot").mkdir(parents=True)
    checks = []
    cli._sidebar_checks(load_config(config), lambda *a: checks.append(a))
    assert checks[0][1:3] == ("Installs", "warning")


def test_clean_profile_preinstalls_the_extension(tmp_path, monkeypatch):
    profile = tmp_path / "Profiles/abc.zenpilot"
    profile.mkdir(parents=True)
    monkeypatch.setattr(zen, "_profiles", lambda: {"zenpilot": profile})
    xpi = tmp_path / "zenpilot.xpi"
    xpi.write_bytes(b"PK")
    assert cli.clean_profile(xpi) == "✓ Zen profile 'zenpilot' prepared for the sidebar"
    assert (profile / "extensions/sidebar@zenpilot.codesaif.dev.xpi").read_bytes() == b"PK"
    prefs = zen.prefs(profile)
    assert prefs["extensions.autoDisableScopes"] == "14" and prefs["sidebar.position_start"] == "false"
    assert zen.is_safe(profile)


def test_default_profile(tmp_path, monkeypatch):
    (tmp_path / "profiles.ini").write_text(
        "[Profile0]\nName=zenpilot\nIsRelative=1\nPath=Profiles/a\n\n"
        "[Profile1]\nName=Default (release)\nIsRelative=1\nPath=Profiles/b\nDefault=1\n"
    )
    monkeypatch.setattr(zen, "ZEN_DIR", tmp_path)
    assert zen.default_profile() == "Default (release)"
    (tmp_path / "installs.ini").write_text("[Install123]\nDefault=Profiles/a\n")
    assert zen.default_profile() == "zenpilot"


def test_launch_chat_uses_the_chat_profile_and_port(config, monkeypatch, capsys):
    import argparse

    config.write_text('profile = "zenpilot"\nport = 9300\n')
    calls = []
    monkeypatch.setattr(zen, "port_open", lambda port: False)
    monkeypatch.setattr(zen, "launch", lambda name, port, confirm, prefs=None: calls.append((name, port)) or True)
    monkeypatch.setattr(cli, "_interactive", lambda: False)
    monkeypatch.setattr(zen, "default_profile", lambda: "Default (release)")
    cli.launch(argparse.Namespace(profile=None, chat=True))
    monkeypatch.setattr(zen, "default_profile", lambda: "zenpilot")
    cli.launch(argparse.Namespace(profile=None, chat=True))
    cli.launch(argparse.Namespace(profile=None, chat=False))
    assert calls == [("Default (release)", 9223), ("zenpilot", 9300), ("zenpilot", 9300)]
