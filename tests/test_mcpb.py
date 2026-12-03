"""The Claude Desktop bundle in mcpb/ and the registry's server.json must match the package."""

import json
import os
import runpy
import shutil
import subprocess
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
    # Pinned, so the bundle runs the version it was built with unless the user turns on updates.
    assert bundle["dependencies"] == [f"zenpilot=={version}"]
    server = json.loads((ROOT / "server.json").read_text())
    assert server["version"] == server["packages"][0]["version"] == version
    # Every registered tool, also those the config hides from the client's list.
    assert [t["name"] for t in manifest["tools"]] == [t.name for t in await mcp.all_tools()]


def test_desktop_settings_reach_the_server():
    """Each setting on the extension's screen in Claude Desktop is passed to zenpilot."""
    manifest = json.loads((ROOT / "mcpb/manifest.json").read_text())
    settings = manifest["user_config"]
    assert {k: v["type"] for k, v in settings.items()} == {
        "allowed_sites": "string",
        "read_only": "boolean",
        "upload_dirs": "directory",
        "auto_update": "boolean",
    }
    assert settings["auto_update"]["default"] is False
    assert settings["upload_dirs"]["multiple"] is True and settings["read_only"]["default"] is False
    mcp_config = manifest["server"]["mcp_config"]
    assert mcp_config["env"] == {
        "ZENPILOT_DESKTOP": "1",
        "ZENPILOT_EXTRA_ALLOWLIST": "${user_config.allowed_sites}",
        "ZENPILOT_READ_ONLY": "${user_config.read_only}",
        "ZENPILOT_AUTO_UPDATE": "${user_config.auto_update}",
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


@pytest.mark.parametrize(
    ("value", "updates"), [(None, False), ("false", False), ("${user_config.auto_update}", False), ("true", True)]
)
def test_bundle_updates_zenpilot_only_when_the_user_turns_it_on(monkeypatch, value, updates):
    runs = []
    environ = {k: v for k, v in os.environ.items() if k not in ("UV", "ZENPILOT_AUTO_UPDATE")}
    if value is not None:
        environ["ZENPILOT_AUTO_UPDATE"] = value
    monkeypatch.setattr(os, "environ", environ)
    monkeypatch.setattr(shutil, "which", lambda name: "/opt/bin/uv")
    monkeypatch.setattr(subprocess, "run", lambda cmd, **kw: runs.append(cmd))
    monkeypatch.setattr(sys, "argv", ["server.py"])
    monkeypatch.setattr(zenpilot, "main", lambda: None)
    runpy.run_path(str(ROOT / "mcpb/server.py"))
    assert bool(runs) is updates
    if updates:
        assert "--upgrade-package" in runs[0]
