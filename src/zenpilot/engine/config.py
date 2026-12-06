"""The chat's settings (the sidebar protocol's settings object) and which Zen it drives.

Settings live in STATE_DIR/engine/settings.json. The profile and port come from the config's [chat]
table, so the sidebar never changes what Claude Code uses: the same profile as MCP's shares MCP's port
(one Zen listens on one port), another profile gets its own (CHAT_PORT unless [chat] sets one).
"""

import json
import os
from dataclasses import replace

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
    "profile": None,
    "use_clean_window": True,  # the owner chose the clean window as the default, not the user's own profile
}


def folder():
    return safety.STATE_DIR / "engine"


def load() -> dict:
    try:
        saved = json.loads((folder() / "settings.json").read_text())
    except (OSError, ValueError):
        saved = {}
    return DEFAULTS | {k: v for k, v in saved.items() if k in DEFAULTS} if isinstance(saved, dict) else dict(DEFAULTS)


def save(values: dict) -> dict:
    """Merge a partial settings object into the saved one; unknown keys are dropped. Returns the result."""
    settings = load() | {k: v for k, v in values.items() if k in DEFAULTS}
    folder().mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = folder() / f".settings.{os.getpid()}.tmp"
    tmp.write_text(json.dumps(settings))
    tmp.replace(folder() / "settings.json")
    return settings


def zen(settings: dict, cfg: safety.Config, detected: str | None = None) -> tuple[str | None, int]:
    """The chat's Zen profile and port. detected: the profile the sidebar runs in, from the host."""
    # No sidebar to say (`zenpilot chat`): MCP's profile and port.
    if detected is None and not cfg.chat_profile and not settings.get("profile"):
        return cfg.profile, cfg.port
    if settings.get("use_clean_window"):
        return safety.chat_target(replace(cfg, chat_profile="zenpilot"))
    return safety.chat_target(cfg, settings.get("profile") or detected)
