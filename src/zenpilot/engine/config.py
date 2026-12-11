"""The chat's settings (the sidebar protocol's settings object) and which Zen it drives.

Settings live in STATE_DIR/engine/settings.json. The profile and port come from the config's [chat]
table, so the sidebar never changes what Claude Code uses: the same profile as MCP's shares MCP's port
(one Zen listens on one port), another profile gets its own (CHAT_PORT unless [chat] sets one).
"""

import json
import os

from .. import safety
from .providers import DEFAULT_MODEL

CHAT_PORT = safety.CHAT_PORT
DEFAULTS = {
    "provider": "anthropic",
    "model": DEFAULT_MODEL,
    "base_url": None,
    "spend_cap_usd": 1.0,
    "step_cap": 60,
    "save_chats": True,
    "restart_without_asking": False,
    "ask_before": "nothing",  # hands-off by default; "sending" asks before sends, "sites" also before new sites
    "profile": None,  # informational: the profile the sidebar last ran in
}


def folder():
    return safety.STATE_DIR / "engine"


def load() -> dict:
    try:
        saved = json.loads((folder() / "settings.json").read_text())
    except (OSError, ValueError):
        saved = {}
    if not isinstance(saved, dict):
        return dict(DEFAULTS)
    return DEFAULTS | {k: v for k, v in saved.items() if k in DEFAULTS and _valid(k, v)}


def save(values: dict) -> dict:
    """Merge a partial settings object into the saved one; unknown keys are dropped. Returns the result."""
    settings = load() | {k: v for k, v in values.items() if k in DEFAULTS and _valid(k, v)}
    folder().mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = folder() / f".settings.{os.getpid()}.tmp"
    tmp.write_text(json.dumps(settings))
    tmp.replace(folder() / "settings.json")
    return settings


ASK_BEFORE = ("nothing", "sending", "sites")


def _valid(key: str, value) -> bool:
    return value in ASK_BEFORE if key == "ask_before" else True


def zen(settings: dict, cfg: safety.Config, detected: str | None = None) -> tuple[str | None, int]:
    """The chat's Zen profile and port: the window the sidebar is in (detected, from the host), so what the
    user asks for happens where they asked. Only the config's [chat] table can point it elsewhere."""
    if detected is None and not cfg.chat_profile:  # no sidebar to say (`zenpilot chat`): MCP's profile and port
        return cfg.profile, cfg.port
    return safety.chat_target(cfg, detected)
