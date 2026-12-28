"""The Claude Desktop bundle in mcpb/, the Claude Code plugin and the registry's server.json must match the package."""

import json
import os
import runpy
import shutil
import sys
import tomllib
from pathlib import Path

import pytest

import zenpilot
from zenpilot.server import mcp

ROOT = Path(__file__).parent.parent


async def test_bundle_matches_package():
    version = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
    manifest = json.loads((ROOT / "mcpb/manifest.json").read_text())
    bundle = tomllib.loads((ROOT / "mcpb/pyproject.toml").read_text())["project"]
    assert manifest["version"] == bundle["version"] == version
    # A fixed floor, not a pin: the bundle's server.py updates zenpilot on each start.
    assert bundle["dependencies"] == ["zenpilot>=0.4.1"]
    server = json.loads((ROOT / "server.json").read_text())
    assert server["version"] == server["packages"][0]["version"] == version
    # Every registered tool, also those the config hides from the client's list.
    assert [t["name"] for t in manifest["tools"]] == [t.name for t in await mcp.all_tools()]


def test_plugin_runs_the_zenpilot_it_locks():
    """The directory takes only pinned code, and Claude Code updates a plugin when its version changes."""
    plugin = json.loads((ROOT / "plugin/.claude-plugin/plugin.json").read_text())
    project = tomllib.loads((ROOT / "plugin/pyproject.toml").read_text())["project"]
    lock = tomllib.loads((ROOT / "plugin/uv.lock").read_text())
    locked = next(p["version"] for p in lock["package"] if p["name"] == "zenpilot")
    assert plugin["version"] == project["version"] == locked
    assert project["dependencies"] == [f"zenpilot=={locked}"]
    server = plugin["mcpServers"]["zenpilot"]
    assert server["command"] == "uv" and "--frozen" in server["args"]
    assert "network" not in plugin  # the directory refuses it from organizations that aren't Verified


def test_desktop_settings_reach_the_server():
    """Each setting on the extension's screen in Claude Desktop is passed to zenpilot."""
    manifest = json.loads((ROOT / "mcpb/manifest.json").read_text())
    settings = manifest["user_config"]
    assert {k: v["type"] for k, v in settings.items()} == {
        "allowed_sites": "string",
        "read_only": "boolean",
        "upload_dirs": "directory",
    }
    assert settings["upload_dirs"]["multiple"] is True and settings["read_only"]["default"] is False
    mcp_config = manifest["server"]["mcp_config"]
    assert mcp_config["env"] == {
        "ZENPILOT_DESKTOP": "1",
        "ZENPILOT_EXTRA_ALLOWLIST": "${user_config.allowed_sites}",
        "ZENPILOT_READ_ONLY": "${user_config.read_only}",
    }
    # Claude Desktop expands a list only when it's a whole argument, into one argument per folder.
    assert mcp_config["args"][-2:] == ["--upload-dirs", "${user_config.upload_dirs}"]


def test_listing_images_are_in_the_bundle():
    manifest = json.loads((ROOT / "mcpb/manifest.json").read_text())
    for path in [manifest["icon"], *manifest["screenshots"]]:
        assert (ROOT / "mcpb" / path).is_file()  # mcpb pack takes everything in mcpb/ not in .mcpbignore


@pytest.mark.parametrize(
    ("args", "dirs"),
    [
        (["--upload-dirs", "/Users/sam/My Files", "/tmp/x"], "/Users/sam/My Files\n/tmp/x"),
        (["--upload-dirs"], ""),
        (["--upload-dirs", "${user_config.upload_dirs}"], ""),
        ([], None),
    ],
)
def test_bundle_passes_upload_folders_in_the_environment(monkeypatch, args, dirs):
    seen = {}
    environ = {k: v for k, v in os.environ.items() if k not in ("UV", "ZENPILOT_EXTRA_UPLOAD_DIRS")}
    monkeypatch.setattr(os, "environ", environ)  # server.py sets a variable; keep it out of other tests
    monkeypatch.setattr(shutil, "which", lambda name: None)  # no uv, so no update from PyPI
    monkeypatch.setattr(sys, "argv", ["server.py", *args])
    monkeypatch.setattr(zenpilot, "main", lambda: seen.update(argv=list(sys.argv), env=dict(os.environ)))
    runpy.run_path(str(ROOT / "mcpb/server.py"))
    assert seen["argv"][1:] == []  # zenpilot's command line would take them for a command
    assert seen["env"].get("ZENPILOT_EXTRA_UPLOAD_DIRS") == dirs
