"""Command line: with no command, the MCP server; otherwise setup, launch, doctor, allow, log and uninstall."""

import argparse
import asyncio
import importlib.metadata
import json
import os
import shlex
import shutil
import subprocess
import sys
import webbrowser
from dataclasses import asdict, dataclass, replace
from datetime import datetime
from pathlib import Path

from . import enginesock, host, safety, updater, zen
from . import report as reports
from .safety import (
    CONFIG_PATH,
    SETTINGS,
    chat_target,
    check_value,
    defaults,
    grants,
    load_config,
    read_settings,
    revoke,
    set_config_value,
    site_name,
    unknown_setting,
)

NAME = "zenpilot"
DESKTOP_CONFIG = Path(
    "~/Library/Application Support/Claude/claude_desktop_config.json"
    if zen.MAC
    else "~/.config/Claude/claude_desktop_config.json"  # no official Linux app; community builds use this
).expanduser()
DESKTOP_REGISTERED = "✓ Claude Desktop: registered; restart Claude Desktop to load it"
AMO_URL = "https://addons.mozilla.org/firefox/addon/zenpilot/"  # the sidebar extension; listed in Phase 4


def _claude_code_config() -> Path:
    """Where Claude Code keeps its settings: CLAUDE_CONFIG_DIR moves them."""
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or "~", ".claude.json").expanduser()


CLAUDE_CODE_CONFIG = _claude_code_config()


def server_command() -> list[str]:
    """The command MCP clients should run to start this zenpilot."""
    cache = Path(os.environ.get("UV_CACHE_DIR", "~/.cache/uv")).expanduser().resolve()
    if Path(sys.prefix).resolve().is_relative_to(cache):  # `uvx zenpilot`: this environment is temporary
        uvx = shutil.which("uvx")
        if not uvx:
            raise zen.ZenError("can't find uvx on PATH")
        return [uvx, NAME]
    return [os.path.abspath(sys.argv[0])]  # not resolved: uv tool's ~/.local/bin symlink survives upgrades


def register_claude_code(cmd: list[str]) -> str:
    claude = shutil.which("claude")
    if not claude:
        cmd_line = shlex.join(["claude", "mcp", "add", "--scope", "user", NAME, "--", *cmd])
        return f"· Claude Code: `claude` isn't on PATH, skipped. Once it is, run:\n    {cmd_line}"
    subprocess.run([claude, "mcp", "remove", "--scope", "user", NAME], capture_output=True)
    r = subprocess.run([claude, "mcp", "add", "--scope", "user", NAME, "--", *cmd], capture_output=True, text=True)
    if r.returncode:
        return f"✗ Claude Code: `claude mcp add` failed: {(r.stderr or r.stdout).strip()}"
    return "✓ Claude Code: registered (user scope)"


def register_desktop(cmd: list[str], path: Path = DESKTOP_CONFIG) -> str:
    if not path.parent.exists():
        return "· Claude Desktop: not installed, skipped"
    data = json.loads(path.read_text()) if path.exists() else {}
    entry = {"command": cmd[0], "args": cmd[1:]}
    servers = data.setdefault("mcpServers", {})
    if servers.get(NAME) == entry:
        return "✓ Claude Desktop: already registered"
    servers[NAME] = entry
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n")
    tmp.replace(path)
    return DESKTOP_REGISTERED


def _registered(path: Path) -> str | None:
    try:
        entry = json.loads(path.read_text()).get("mcpServers", {}).get(NAME)
    except (OSError, ValueError):
        return None
    return " ".join([entry["command"], *entry.get("args", [])]) if entry else None


def _desktop_extensions(base: Path) -> list[tuple[str, str, bool]]:
    """(id, version, enabled) of each zenpilot extension in Claude Desktop's folder `base`."""
    found = []
    for manifest in sorted(base.glob("Claude Extensions/*/manifest.json")):
        try:
            data = json.loads(manifest.read_text())
        except (OSError, ValueError):
            continue
        if data.get("name") != NAME:
            continue
        # The bundle updates itself, so the manifest can be older than the package that actually runs.
        installed = sorted(manifest.parent.glob(f".venv/lib/*/site-packages/{NAME}-*.dist-info"))
        version = installed[-1].name[len(NAME) + 1 : -len(".dist-info")] if installed else data.get("version", "?")
        try:
            settings = json.loads((base / "Claude Extensions Settings" / f"{manifest.parent.name}.json").read_text())
        except (OSError, ValueError):
            settings = {}
        found.append((manifest.parent.name, version, settings.get("isEnabled", True)))
    return found


async def _print_tabs(port: int) -> bool:
    from .browser import Browser, BrowserError

    browser = Browser()
    try:
        await browser.connect(port)
        tabs = await browser.tabs()
        print(f"✓ Connected to Zen on port {port}. Tabs (* = active):")
        for t in tabs:
            print(("   *" if t["active"] else "    ") + f"{t['id']}  {t['url']}  {t['title']}")
        return True
    except (BrowserError, zen.ZenError) as e:  # ZenError: the port isn't held by the user's Zen
        print(f"✗ {e}")
        return False
    finally:
        await browser.close()


def _interactive() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


def _yes(question: str) -> bool:
    return input(f"{question} [Y/n] ").strip().lower() in ("", "y", "yes")


def _pick_profile(current: str | None) -> str:
    names = [zen.DEFAULT_PROFILE, *(n for n in zen.profile_names() if n != zen.DEFAULT_PROFILE)]
    print("Which Zen profile should Claude use?")
    for i, n in enumerate(names, 1):
        note = "separate and logged out of everything; recommended" if n == zen.DEFAULT_PROFILE else zen.describe(n)
        print(f"  {i}) {n} ({note})")
    print("Your everyday profile is usually the one open now. With it, Claude can use sites")
    print("you're logged into, after you allow each one.")
    default = names.index(current) + 1 if current in names else 1
    while True:
        answer = input(f"Choose [{default}]: ").strip() or str(default)
        if not (answer.isdigit() and 1 <= int(answer) <= len(names)):
            print(f"Pick a number from 1 to {len(names)}.")
            continue
        name = names[int(answer) - 1]
        if name == zen.DEFAULT_PROFILE or name == current:
            return name
        question = (
            "Use your everyday profile? Claude can then act on sites you're logged into "
            "(only after you allow each one), and pages could try to steer it. [y/N] "
        )
        if input(question).strip().lower() in ("y", "yes"):
            return name


def setup(args) -> int:
    cfg = load_config()
    if not zen.command():
        raise zen.ZenError(zen.not_installed())
    interactive = _interactive() and not args.profile
    name = args.profile or (_pick_profile(cfg.profile) if interactive else cfg.profile or zen.DEFAULT_PROFILE)
    existed = zen.profile_path(name) is not None
    path = zen.resolve(name)  # creates only the dedicated profile, so a typo can't make a new one
    print(f"✓ Zen profile '{name}'" + ("" if existed else " created"))
    added = zen.ensure_prefs(
        path, [zen.SAFE_PREF, zen.WELCOME_PREF, zen.DIALOG_PREF, *zen.BACKGROUND_PREFS, *_prefs(cfg)]
    )
    done = "Prepared the profile" if added else "The profile is already prepared"
    print(f"✓ {done} for Claude (kept Zen's protections on, skipped the welcome screen)")
    if name != cfg.profile:
        set_config_value("profile", name)
        print(f'✓ Set profile = "{name}" in {CONFIG_PATH}')
    if interactive:
        print(f"\nClaude may use: {', '.join(cfg.allowlist) or '(no sites)'}.")
        print("When it needs another site, a popup asks you.")
        if sites := input("Sites to allow now, separated by spaces (Enter to skip): ").split():
            allow(argparse.Namespace(domains=sites, remove=False))
        print()
    restart_desktop = False
    if not args.no_register:
        cmd = server_command()
        print(register_claude_code(cmd))
        print(desktop := register_desktop(cmd, DESKTOP_CONFIG))
        restart_desktop = desktop == DESKTOP_REGISTERED
        print(register_host())
        print(f"  To chat with zenpilot in Zen's sidebar, add the extension: {AMO_URL}")
    if not args.no_launch:
        if _launch(name, cfg, _yes if interactive else None):
            print(f"✓ Started Zen on profile “{name}”")
        if not asyncio.run(_print_tabs(cfg.port)):
            return 1
    print("\nNext: ask Claude to open example.com in Zen.")
    if restart_desktop:
        print("Using Claude Desktop? Restart Claude Desktop first.")
    return 0


def _prefs(cfg) -> list[tuple[str, str]]:
    return [zen.UPLOAD_PREF] if cfg.upload_dirs else []


def _launch(name: str, cfg, confirm, port: int | None = None) -> bool:
    """zen.launch, saying so first: waiting for Zen can take 20s."""
    port = port or cfg.port
    if zen.port_open(port):
        return False
    print(f"Starting Zen on profile “{name}”…", flush=True)
    return zen.launch(name, port, confirm, prefs=_prefs(cfg))


def _ask_restart(question: str) -> bool:
    """For the "Zen with zenpilot" launcher, which has no terminal to ask in."""
    from . import dialogs

    return dialogs.ask(question, ["Restart Zen", "Cancel"], "Restart Zen", "Cancel") == "Restart Zen"


def launch(args) -> int:
    cfg = load_config()
    chat = getattr(args, "chat", False)
    if chat:  # the sidebar chat's profile and port
        if args.profile:
            cfg = replace(cfg, chat_profile=args.profile)
        name, port = chat_target(cfg, zen.default_profile())
        name = name or zen.DEFAULT_PROFILE
    else:
        name, port = args.profile or cfg.profile or zen.DEFAULT_PROFILE, cfg.port
    confirm = _yes if _interactive() else _ask_restart if chat else None
    if _launch(name, cfg, confirm, port):
        print(f"✓ Started Zen on profile “{name}” with remote control on port {port}.")
    else:
        print(f"· Something is already listening on port {port}, probably Zen with remote control. Nothing to do.")
        if chat and zen.MAC:
            subprocess.run(["/usr/bin/open", "-a", str(zen.ZEN_APP)])  # bring it to the front
    return 0


def register_host() -> str:
    """Register the native host that connects the sidebar extension to zenpilot."""
    if host.temporary_install():
        return (
            "· Sidebar: zenpilot runs from uvx's cache, which can vanish, so the sidebar helper isn't registered.\n"
            "  For the sidebar, install zenpilot with `uv tool install zenpilot` (or the .pkg) and run setup again."
        )
    if not (path := host.launcher()):
        return f"✗ Sidebar: can't find {host.LAUNCHER} next to {os.path.abspath(sys.argv[0])}; reinstall zenpilot"
    return f"✓ Sidebar: registered the helper with Zen ({host.register(path)})"


def _extension_profiles() -> list[str]:
    """The Zen profiles that have the sidebar extension installed."""
    found = []
    for name, path in zen._profiles().items():
        try:
            if host.EXTENSION_ID in (path / "extensions.json").read_text():
                found.append(name)
        except OSError:
            continue
    return found


def sidebar(args) -> int:
    """`zenpilot sidebar register|unregister`."""
    if args.action == "register":
        print(line := register_host())
        return 1 if line.startswith("✗") else 0
    print("✓ Unregistered the sidebar helper" if host.unregister() else "· The sidebar helper wasn't registered")
    return 0


def chat_engine(args) -> int:
    """`zenpilot chat-engine`: started by the native host, detached. --fake runs the stand-in for tests."""
    if args.fake:
        from .fake_engine import serve
    else:
        try:
            from .engine import serve  # the real engine, src/zenpilot/engine/
        except ImportError:
            print("zenpilot: this version has no chat engine yet", file=sys.stderr)
            return 1
    return serve() or 0


@dataclass
class Check:
    section: str
    name: str
    status: str  # "ok", "problem", "warning" or "na" (not applicable)
    detail: str = ""
    fix: str | None = None


SECTIONS = ["zenpilot", "Settings", "Zen", "Popups", "Claude", "Sidebar"]
SYMBOLS = {"ok": "✓", "problem": "✗", "warning": "!", "na": "–"}


def _claude_code() -> tuple[bool, str | None, str]:
    """Whether Claude Code is installed, the command zenpilot is registered with there, and its scope.

    Asks `claude mcp get`, which knows every scope and CLAUDE_CONFIG_DIR. Without `claude`, or if
    it doesn't answer in time, reads the config file instead.
    """
    claude = shutil.which("claude")
    try:
        r = subprocess.run([claude, "mcp", "get", NAME], capture_output=True, text=True, timeout=10) if claude else None
    except (OSError, subprocess.SubprocessError):
        r = None
    if r and r.returncode:
        # "No MCP server named ..." now, "No MCP server found with name: ..." in older versions
        if "No MCP server" in r.stdout + r.stderr:
            return True, None, ""
        r = None  # failed some other way: the file may still tell
    if r:
        fields = dict(line.strip().split(": ", 1) for line in r.stdout.splitlines() if ": " in line.strip())
        cmd = " ".join(filter(None, [fields.get("Command"), fields.get("Args")]))
        return True, cmd or NAME, fields.get("Scope", "user").split()[0].lower()
    try:
        data = json.loads(CLAUDE_CODE_CONFIG.read_text())
    except (OSError, ValueError):
        return bool(claude), None, ""
    local = data.get("projects", {}).get(os.getcwd(), {})
    for scope, servers in [("user", data.get("mcpServers")), ("local", local.get("mcpServers"))]:
        if entry := (servers or {}).get(NAME):
            return True, " ".join([entry.get("command", ""), *entry.get("args", [])]), scope
    return True, None, ""


def _claude_code_plugins() -> list[dict]:
    """The zenpilot plugins Claude Code has installed, from any marketplace, as `claude plugin list` gives them."""
    claude = shutil.which("claude")
    if not claude:
        return []
    try:
        r = subprocess.run([claude, "plugin", "list", "--json"], capture_output=True, text=True, timeout=10)
        plugins = json.loads(r.stdout) if r.returncode == 0 else []
    except (OSError, subprocess.SubprocessError, ValueError):
        return []
    return [p for p in plugins if isinstance(p, dict) and str(p.get("id", "")).startswith(f"{NAME}@")]


async def _tab_lines(port: int) -> list[str]:
    from .browser import Browser

    browser = Browser()
    try:
        await browser.connect(port)
        return [("* " if t["active"] else "  ") + f"{t['id']}  {t['url']}  {t['title']}" for t in await browser.tabs()]
    finally:
        await browser.close()


def _checks() -> list[Check]:
    checks = []

    def add(section: str, name: str, status: str, detail: str = "", fix: str | None = None) -> None:
        checks.append(Check(section, name, status, detail, fix))

    add("zenpilot", "Version", "ok", f"{importlib.metadata.version(NAME)} in {sys.prefix}")

    try:
        cfg = load_config()
    except (OSError, ValueError) as e:
        cfg = None
        add("Settings", "Config", "problem", str(e), f"Fix {CONFIG_PATH}, or delete it to start over.")
    if cfg:
        add("Settings", "Config", "ok", f"{CONFIG_PATH}" + (" (read-only)" if cfg.read_only else ""))
        for warning in getattr(cfg, "warnings", []):
            add("Settings", "Config", "warning", warning, f"Edit {CONFIG_PATH}.")
        add("Settings", "Allowlist", "ok", ", ".join(cfg.allowlist) or "(empty)")
        if granted := _grants():
            add("Settings", "Allowed for now", "ok", granted)
        if cfg.allow_all_sites:
            add(
                "Settings",
                "All sites",
                "warning",
                "dangerously_allow_all_sites is on, so Claude can use any site, including ones you're logged into",
                "Set dangerously_allow_all_sites = false unless you mean it.",
            )

    if zen.command():
        add("Zen", "Installed", "ok", zen.installed_at())
    else:
        add("Zen", "Installed", "problem", "not found", zen.not_installed())
    path = zen.profile_path(cfg.profile) if cfg and cfg.profile else None
    setup = "Run `zenpilot setup`."
    if cfg and cfg.profile is None:
        add(
            "Zen",
            "Profile",
            "warning",
            "not chosen yet; Claude asks on first use",
            "Run `zenpilot setup` to choose now.",
        )
    elif cfg and not path:
        add("Zen", "Profile", "problem", f"there's no Zen profile named '{cfg.profile}'", setup)
    elif cfg:
        add("Zen", "Profile", "ok", f"'{cfg.profile}'")
        if zen.is_safe(path):
            add("Zen", "Protections", "ok", f"{zen.SAFE_PREF[0]} is false in its user.js")
        else:
            why = "so remote control can switch off Safe Browsing and the popup blocker"
            add("Zen", "Protections", "problem", f"{zen.SAFE_PREF[0]} isn't false in {path / 'user.js'}, {why}", setup)
        if {**zen.prefs(path, "prefs.js"), **zen.prefs(path)}.get(zen.WELCOME_PREF[0]) == "true":
            add("Zen", "Welcome screen", "ok", "dismissed")
        else:
            add("Zen", "Welcome screen", "problem", "not dismissed yet, so pages have no size", setup)
        if cfg.upload_dirs and zen.prefs(path).get(zen.UPLOAD_PREF[0]) == "true":
            add("Zen", "Uploads", "ok", f"{zen.UPLOAD_PREF[0]} is on")
        elif cfg.upload_dirs:
            add(
                "Zen",
                "Uploads",
                "problem",
                f"uploads need {zen.UPLOAD_PREF[0]} in its user.js",
                "Run `zenpilot setup`, then restart Zen.",
            )
    if cfg and zen.port_open(cfg.port):
        from .browser import BrowserError

        try:
            tabs = asyncio.run(_tab_lines(cfg.port))
            add("Zen", "Remote control", "ok", f"on port {cfg.port}. Tabs (* = active):\n" + "\n".join(tabs))
        except (BrowserError, zen.ZenError) as e:
            add("Zen", "Remote control", "problem", str(e), f"Quit Zen ({zen.quit_keys()}) and run `zenpilot launch`.")
    elif cfg and path and zen.holder(path):
        add(
            "Zen",
            "Remote control",
            "problem",
            f"Zen is open on '{cfg.profile}' without remote control",
            "Run `zenpilot launch` to reopen it with remote control.",
        )
    elif cfg and cfg.auto_launch:
        add(
            "Zen", "Remote control", "na", f"nothing on port {cfg.port} yet; zenpilot starts Zen on the first tool call"
        )
    elif cfg:
        add("Zen", "Remote control", "problem", f"Zen isn't listening on port {cfg.port}", "Run `zenpilot launch`.")

    # Without a way to ask, every "Allow this site?" question goes unanswered and the tool fails.
    if cfg and not cfg.prompts:
        add("Popups", "Questions", "na", "off (prompts = false), so blocked sites just fail")
    elif zen.MAC:
        add("Popups", "Questions", "ok", "macOS dialogs")
    else:
        display = os.environ.get("WAYLAND_DISPLAY") or os.environ.get("DISPLAY")
        kde = "KDE" in os.environ.get("XDG_CURRENT_DESKTOP", "")
        tool = next((t for t in (("kdialog", "zenity") if kde else ("zenity", "kdialog")) if shutil.which(t)), None)
        ahead = "allow sites ahead of time: zenpilot allow <site>"
        if not tool:
            add(
                "Popups",
                "Questions",
                "problem",
                "no zenity or kdialog, so nobody can answer when zenpilot asks to allow a site",
                f"sudo apt install zenity (or {ahead})",
            )
        elif not display:
            add(
                "Popups",
                "Questions",
                "problem",
                f"{tool} is installed, but there's no display to show it on (DISPLAY isn't set)",
                f"Start Claude from your desktop session (or {ahead})",
            )
        else:
            add("Popups", "Questions", "ok", f"{tool} on display {display}")
        if shutil.which("notify-send"):
            add("Popups", "Notifications", "ok", "notify-send")
        else:
            add(
                "Popups",
                "Notifications",
                "warning",
                "no notify-send, so you won't hear when a session report is saved",
                "sudo apt install libnotify-bin",
            )

    if custom := _custom_settings():
        add("Claude", "Note", "na", f"{custom}, but these registrations are the whole computer's, not only theirs")
    installed, cmd, scope = _claude_code()
    plugins = _claude_code_plugins()
    for p in plugins:
        server = p.get("mcpServers", {}).get(NAME, {})
        run = " ".join([server.get("command", ""), *server.get("args", [])]).strip() or NAME
        add(
            "Claude",
            f"Claude Code plugin {p['id']}",
            *(("ok", f"{run} ({p.get('scope', 'user')} scope)") if p.get("enabled") else ("na", "disabled")),
        )
    on = [p["id"] for p in plugins if p.get("enabled")]
    if cmd:
        add("Claude", "Claude Code", "ok", f"{cmd} ({scope} scope)")
    elif on:
        pass  # the plugin is how Claude Code runs zenpilot
    elif installed:
        # setup skips Claude Code without `claude` on PATH
        fix = setup if shutil.which("claude") else "Put `claude` on your PATH, then run `zenpilot setup`."
        add("Claude", "Claude Code", "warning", "zenpilot isn't registered", fix)
    else:
        add("Claude", "Claude Code", "na", "not installed")
    if bool(cmd) + len(on) > 1:
        keep = f"`claude plugin uninstall {on[-1]}`"
        fix = f"Run `claude mcp remove --scope {scope} {NAME}`, or {keep}." if cmd else f"Run {keep}."
        add("Claude", "Claude Code", "problem", "it has more than one zenpilot", fix)
    desktop = _registered(DESKTOP_CONFIG)
    extensions = _desktop_extensions(DESKTOP_CONFIG.parent)
    if desktop:
        add("Claude", "Claude Desktop", "ok", desktop)
    for ext, version, enabled in extensions:
        add(
            "Claude",
            f"Claude Desktop extension {ext}",
            *(("ok", f"zenpilot {version}") if enabled else ("na", "disabled")),
        )
    if not desktop and not any(enabled for *_, enabled in extensions):
        if extensions:
            add(
                "Claude",
                "Claude Desktop",
                "warning",
                "the zenpilot extension is off",
                "Turn it on in Claude Desktop → Settings → Extensions.",
            )
        elif DESKTOP_CONFIG.parent.exists():
            add(
                "Claude",
                "Claude Desktop",
                "warning",
                "zenpilot isn't registered",
                "Install the extension, or run `zenpilot setup`.",
            )
        else:
            add("Claude", "Claude Desktop", "na", "not installed")
    if bool(desktop) + sum(enabled for *_, enabled in extensions) > 1:
        add(
            "Claude",
            "Claude Desktop",
            "problem",
            "it has more than one zenpilot",
            f"Remove the extension, or the zenpilot entry in {DESKTOP_CONFIG}.",
        )
    _sidebar_checks(cfg, add)
    return checks


def _sidebar_checks(cfg, add) -> None:
    manifest, in_profiles = host.registered(), _extension_profiles()
    if (updater.BUNDLE / "bin" / NAME).exists() and _uv_tool_dir().is_dir():
        add(
            "Sidebar",
            "Installs",
            "warning",
            f"zenpilot is installed twice: the helper .pkg ({updater.BUNDLE}) and uv ({_uv_tool_dir()})",
            "Keep one: `uv tool uninstall zenpilot`, or remove the helper folder.",
        )
    if not manifest and not in_profiles:
        add("Sidebar", "Sidebar", "na", f"not set up (optional). The extension: {AMO_URL}")
        return
    path = Path(manifest["path"]) if manifest and manifest.get("path") else None
    if not manifest:
        add("Sidebar", "Helper", "problem", "not registered with Zen", "Run `zenpilot setup`.")
    elif not path or not os.access(path, os.X_OK):
        add("Sidebar", "Helper", "problem", f"registered, but {path} isn't there", "Run `zenpilot setup` again.")
    elif host.EXTENSION_ID not in manifest.get("allowed_extensions", []):
        why = f"{host.manifest_path()} doesn't allow the extension"
        add("Sidebar", "Helper", "problem", why, "Run `zenpilot setup` again.")
    else:
        add("Sidebar", "Helper", "ok", str(path))
    if in_profiles:
        add("Sidebar", "Extension", "ok", "in " + ", ".join(f"'{n}'" for n in in_profiles))
    else:
        add("Sidebar", "Extension", "warning", "not in any Zen profile", f"Add it from {AMO_URL}")
    pid = enginesock.running_pid()
    add("Sidebar", "Engine", *(("ok", f"running (pid {pid})") if pid else ("na", "not running; the sidebar starts it")))
    if not cfg:
        return
    profile, port = chat_target(cfg, in_profiles[0] if len(in_profiles) == 1 else None)
    if cfg.chat_profile and not zen.profile_path(cfg.chat_profile):
        why = f"[chat] profile '{cfg.chat_profile}' isn't a Zen profile"
        add("Sidebar", "Profile", "problem", why, f"Fix [chat] in {CONFIG_PATH}.")
    else:
        add("Sidebar", "Profile", "ok", f"'{profile}'" if profile else "the profile the sidebar runs in")
    if zen.port_open(port):
        add("Sidebar", "Port", "ok", f"Zen listens on port {port}")
    else:
        add("Sidebar", "Port", "na", f"nothing on port {port}; the sidebar offers to restart Zen with remote control")


def doctor(args) -> int:
    checks = _checks()
    if getattr(args, "json", False):
        print(json.dumps([asdict(c) for c in checks], indent=2, ensure_ascii=False))
        return 1 if any(c.status == "problem" for c in checks) else 0
    for n, section in enumerate(SECTIONS):
        print(("\n" if n else "") + section)
        for c in (c for c in checks if c.section == section):
            first, *more = c.detail.split("\n")
            print(f"  {SYMBOLS[c.status]} {c.name}" + (f": {first}" if first else ""))
            for line in more:
                print(f"      {line}")
            if c.fix:
                print(f"    → {c.fix}")
    return 1 if any(c.status == "problem" for c in checks) else 0


def unregister_desktop(path: Path = DESKTOP_CONFIG) -> None:
    """Take zenpilot out of Claude Desktop's config, keeping its other servers and settings."""
    data = json.loads(path.read_text())
    data.get("mcpServers", {}).pop(NAME, None)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n")
    tmp.replace(path)


def _uv_tool_dir() -> Path:
    """Where `uv tool install zenpilot` puts it."""
    data = Path(os.environ.get("XDG_DATA_HOME") or "~/.local/share").expanduser()
    return Path(os.environ.get("UV_TOOL_DIR") or data / "uv/tools").expanduser().resolve() / NAME


def _uv_tool() -> bool:
    """Whether this zenpilot was installed with `uv tool install`."""
    return Path(sys.prefix).resolve() == _uv_tool_dir()


def _own_folder(path: Path) -> bool:
    """Whether a folder is zenpilot's own, to delete whole. A checkout of zenpilot has the same name."""
    return path.name == NAME and path != Path.home() and not (path / ".git").exists() and path.is_dir()


def _settings_and_logs(cfg) -> tuple[list[Path], list[Path]]:
    """What --purge deletes: zenpilot's folders whole, or else only its files. And folders it leaves."""
    folders = [CONFIG_PATH.parent, safety.STATE_DIR] + ([cfg.audit_log.parent, cfg.report_dir] if cfg else [])
    files = [CONFIG_PATH] + ([cfg.audit_log] if cfg else [])
    gone = list(dict.fromkeys(f for f in folders if _own_folder(f)))
    gone = [f for f in gone if not any(f != o and f.is_relative_to(o) for o in gone)]
    gone += [f for f in files if f.exists() and not any(f.is_relative_to(o) for o in gone)]
    state = [safety.STATE_DIR] + ([cfg.report_dir] if cfg else [])
    kept = [f for f in dict.fromkeys(state) if f.exists() and not any(f.is_relative_to(o) for o in gone)]
    return gone, kept


def _custom_settings() -> str | None:
    """Which of ZENPILOT_CONFIG and ZENPILOT_STATE is set, as said to the user; None if neither."""
    names = [n for n in ("ZENPILOT_CONFIG", "ZENPILOT_STATE") if os.environ.get(n)]
    if not names:
        return None
    return f"{' and '.join(names)} {'is' if len(names) == 1 else 'are'} set to other settings"


def _unregister_steps(steps: list, later: list) -> None:
    """Add taking zenpilot out of Claude Code and Claude Desktop to an uninstall plan."""
    _, code, scope = _claude_code()
    claude = shutil.which("claude")
    if code and claude and scope in ("user", "local"):
        remove = [claude, "mcp", "remove", "--scope", scope, NAME]

        def from_claude_code():
            r = subprocess.run(remove, capture_output=True, text=True, timeout=30)
            if r.returncode:
                raise ValueError((r.stderr or r.stdout).strip())

        steps.append((f"zenpilot from Claude Code (`claude {shlex.join(remove[1:])}`)", from_claude_code))
    elif code:
        later.append(f"Claude Code: run `claude mcp remove --scope {scope} zenpilot`.")
    if _registered(DESKTOP_CONFIG):
        steps.append((f"the zenpilot entry in {DESKTOP_CONFIG}", lambda: unregister_desktop(DESKTOP_CONFIG)))
        later.append("Claude Desktop: restart it, so it stops starting zenpilot.")
    if _desktop_extensions(DESKTOP_CONFIG.parent):
        later.append("The Claude Desktop extension: remove it in Claude Desktop → Settings → Extensions.")
    if host.registered():
        steps.append((f"the sidebar helper's registration with Zen ({host.manifest_path()})", host.unregister))


def uninstall(args) -> int:
    try:
        cfg = load_config() if CONFIG_PATH.exists() else None  # load_config would create it
    except (OSError, ValueError):
        cfg = None
    steps, keeps, later = [], [], []  # (what, how) to remove; what stays; what's left to the user

    if custom := _custom_settings():
        # Claude's registrations belong to the whole machine, not to these settings: a test run with
        # its own ZENPILOT_CONFIG must not unregister the zenpilot the user works with.
        keeps.append(
            f"zenpilot in Claude Code and Claude Desktop, because {custom}."
            " Run uninstall without them to remove it there too."
        )
    else:
        _unregister_steps(steps, later)

    dedicated = zen.profile_path(zen.DEFAULT_PROFILE)
    deleting = bool(dedicated and args.delete_profile)
    if args.delete_profile and not dedicated:
        print(f"There's no '{zen.DEFAULT_PROFILE}' Zen profile to delete.")
    if deleting:
        try:
            zen.delete_profile(zen.DEFAULT_PROFILE, dry_run=True)  # refuses now, before anything changes
        except zen.ZenRunning:
            raise
        except zen.ZenError as e:  # Zen's default, or outside its folder: the user removes it in Zen
            deleting = False
            later.append(str(e))
    path = zen.profile_path(cfg.profile) if cfg and cfg.profile else None
    if path and zen.own_prefs(path) and not (deleting and path == dedicated):
        steps.append(
            (f"zenpilot's prefs from user.js in the Zen profile '{cfg.profile}'", lambda: zen.remove_prefs(path))
        )
        # user.js only sets prefs at startup; Zen keeps the values in prefs.js after that.
        resettable = [zen.DIALOG_PREF[0], *(k for k, _ in zen.BACKGROUND_PREFS), zen.UPLOAD_PREF[0]]
        reset = [k for k in resettable if k in zen.own_prefs(path)]
        if reset and cfg.profile != zen.DEFAULT_PROFILE:
            later.append(f"Zen keeps the values zenpilot set: reset {', '.join(reset)} in about:config.")
    if deleting:
        what = f"the '{zen.DEFAULT_PROFILE}' Zen profile, with its history and logins, at {dedicated}"
        steps.append((what, lambda: zen.delete_profile(zen.DEFAULT_PROFILE)))
    elif dedicated:
        hint = "" if args.delete_profile else " (--delete-profile deletes it)"
        keeps.append(f"the '{zen.DEFAULT_PROFILE}' Zen profile{hint}")

    gone, kept = _settings_and_logs(cfg)
    if args.purge:
        for p in gone:
            what = f"zenpilot's settings and logs in {p}" if p.is_dir() else str(p)
            steps.append((what, lambda p=p: shutil.rmtree(p) if p.is_dir() else p.unlink()))
        later += [f"{p}: it isn't only zenpilot's, so delete what you want from it yourself." for p in kept]
    else:
        if gone:
            keeps.append(f"settings and logs in {', '.join(map(str, gone))} (--purge deletes them)")
        if kept:  # not zenpilot's own folders, so --purge leaves them too
            keeps.append(f"tab ids, site grants and reports in {', '.join(map(str, kept))}")

    if steps:
        print("This removes:")
        print("".join(f"  - {what}\n" for what, _ in steps), end="")
    else:
        print("Nothing to remove.")
    if keeps:
        print("It keeps:")
        print("".join(f"  - {what}\n" for what in keeps), end="")
    if later:  # in the plan too, so it's all there before the question
        print("Left for you:")
        print("".join(f"  - {what}\n" for what in later), end="")
    if steps:
        if not args.yes and not _interactive():
            print("Run `zenpilot uninstall --yes` to go ahead.")
            return 1
        if not args.yes and input("Continue? [y/N] ").strip().lower() not in ("y", "yes"):
            print("Nothing changed.")
            return 1
    failed = False
    for what, how in steps:
        try:
            how()
            print(f"✓ Removed {what}")
        except (zen.ZenError, OSError, ValueError, subprocess.SubprocessError) as e:
            failed = True
            print(f"✗ Couldn't remove {what}: {e}")
    if _uv_tool():
        print("Finally: uv tool uninstall zenpilot")
    return 1 if failed else 0


def allow(args) -> int:
    cfg = load_config()
    if not args.domains:
        print(f"Allowlist: {', '.join(cfg.allowlist) or '(empty)'}")
        if granted := _grants():
            print(f"For now: {granted}")
        return 0
    new, granted, ungrant, bad = list(cfg.allowlist), grants(), [], False
    for text in args.domains:
        site = site_name(text)
        parent = site and next((d for d in new if site.endswith("." + d)), None)
        if site is None:
            print(f"✗ {_not_a_site(text)}")
            bad = True
        elif args.remove and (site in new or site in granted):
            new = [d for d in new if d != site]
            if granted.pop(site, None):
                ungrant.append(site)
            print(f"✓ Removed {site}")
        elif args.remove and parent:
            print(f"· {site} is allowed through {parent}, so nothing changed. Remove {parent} to block it.")
        elif args.remove:
            print(f"· {site} wasn't allowed; nothing changed")
        elif site in new or parent:
            print(f"· {site} was already allowed" + (f" (through {parent})" if parent else ""))
        else:
            new.append(site)
            is_ip = ":" in site or site.replace(".", "").isdigit()
            print(f"✓ Added {site}" + (" (and its subdomains)" if "." in site and not is_ip else ""))
    if new != cfg.allowlist:
        set_config_value("allowlist", new)
    if ungrant:  # only these: a running server may grant another site meanwhile
        revoke(ungrant)
    return 1 if bad else 0


def _not_a_site(text: str) -> str:
    why = f'"{text}" isn\'t a site name. Try a hostname like example.com'
    if text.isascii() and text.replace("-", "").replace("_", "").isalnum():  # one word: a typo, or a home server
        why += " (to allow a name without a dot, add it with `zenpilot config edit`)"
    return why


def _grants() -> str:
    """Sites allowed for a while from the dialog, with when that ends."""
    today = datetime.now().date()

    def until(ts: float) -> str:
        end = datetime.fromtimestamp(ts)
        return end.strftime("%H:%M" if end.date() == today else "%a %H:%M")

    return ", ".join(f"{d} (until {until(ts)})" for d, ts in sorted(grants().items()))


def _warn(cfg, skip: str | None = None) -> None:
    for warning in cfg.warnings:
        if warning != skip:
            print(f"zenpilot: {warning} in {CONFIG_PATH}", file=sys.stderr)


def config(args) -> int:
    """`zenpilot config path|get|set|edit`."""
    key = getattr(args, "key", None)
    if key is not None and key not in SETTINGS:
        print(f"✗ {unknown_setting(key)}")
        return 1
    if args.action == "path":
        print(CONFIG_PATH)
    elif args.action == "get":
        load_config()  # a bad value is an error here too, saying which one
        values = defaults() | read_settings(CONFIG_PATH)
        for k in [key] if key else SETTINGS:
            print(f"{k} = {json.dumps(values[k])}" if k in values else f"{k} = (not set)")
    elif args.action == "set":
        try:
            return _set(key, args.values)
        except ValueError as e:  # a value that doesn't fit: said like allow says a bad site
            print(f"✗ {e}")
            return 1
    else:
        return _edit()
    return 0


def _set(key: str, values: list[str]) -> int:
    kind = SETTINGS[key]
    if kind == "list":
        value = values
        if key == "allowlist":
            if bad := [v for v in values if site_name(v) is None]:
                raise ValueError(_not_a_site(bad[0]))
            value = list(dict.fromkeys(site_name(v) for v in values))
    elif len(values) != 1:
        raise ValueError(f"{key} takes one value" + (", in quotes if it has spaces" if kind == "text" else ""))
    elif kind == "bool":
        value = {"true": True, "false": False}.get(values[0], values[0])
    elif kind == "port":
        value = int(values[0]) if values[0].isdigit() else values[0]
    else:
        value = values[0]
    check_value(key, value)
    current = (defaults() | read_settings(CONFIG_PATH)).get(key)
    if type(current) is type(value) and current == value:  # 1 == True, but `read_only = 1` still needs fixing
        print(f"· {key} was already {json.dumps(value)}")
    else:
        set_config_value(key, value)
        print(f"✓ {key} = {json.dumps(value)}")
        if key == "dangerously_allow_all_sites" and value:
            print("  Claude can now read and act on any site, including ones you're logged into. Pages can")
            print("  try to steer it. Set it back with `zenpilot config set dangerously_allow_all_sites false`.")
    try:  # another setting may still be wrong
        load_config()
    except ValueError as e:
        print(f"✗ {e}")
        return 1
    return 0


def _edit() -> int:
    try:
        read_settings(CONFIG_PATH)  # writes the default file if there's none
    except ValueError:
        pass  # broken, which is what the editor is for
    editor = os.environ.get("VISUAL") or os.environ.get("EDITOR")
    try:
        if not editor:
            raise OSError
        subprocess.run([*shlex.split(editor), str(CONFIG_PATH)])
    except OSError:
        why = f"Couldn't run {editor}" if editor else "No editor set ($VISUAL or $EDITOR)"
        print(f"{why}. Open this file in any text editor:\n{CONFIG_PATH}")
        return 0
    try:
        cfg = load_config()
    except ValueError as e:
        print(f"✗ {e}\nRun `zenpilot config edit` again to fix it.")
        return 1
    _warn(cfg)
    print("✓ Settings are valid. Changes apply on Claude's next action.")
    return 0


def report(args) -> int:
    saved = reports.reports(load_config().report_dir)
    if args.list:
        for path in saved:
            print(path)
        return 0
    path = Path(args.file).expanduser() if args.file else next(iter(saved), None)
    if path is None:
        print("No session reports yet. zenpilot writes one when Claude runs into trouble.")
        return 0
    try:
        text = path.read_text()
    except FileNotFoundError:
        print(f"No report at {path}")
        return 1
    except (OSError, UnicodeError) as e:  # a folder, a file we may not read, or not text
        why = (e.strerror or str(e)) if isinstance(e, OSError) else "not a text file"
        print(f"Can't read {path}: {why}")
        return 1
    if not args.issue:
        print(f"{path}\n\n{text}", end="")
        return 0
    url, fits = reports.issue_url(text)
    print(f"Filing {path} as a GitHub issue. Check it for anything private before you submit.")
    if not fits:
        where = "it's on your clipboard: paste it" if _copy(text) else f"paste it from {path}"
        print(f"The report is too long for a link, so {where} into the issue.")
    try:
        opened = webbrowser.open(url)
    except webbrowser.Error:
        opened = False
    print(("Opened the issue in your browser:" if opened else "Couldn't open a browser. Open this link:") + f"\n{url}")
    return 0


def _copy(text: str) -> bool:
    """Put text on the clipboard. False if this machine has no tool for it, or it failed."""
    tools = [["pbcopy"]] if zen.MAC else [["wl-copy"], ["xclip", "-selection", "clipboard"], ["xsel", "-ib"]]
    for cmd in tools:
        if shutil.which(cmd[0]):
            try:
                subprocess.run(cmd, input=text, text=True, check=True, timeout=5)
                return True
            except (OSError, subprocess.SubprocessError):
                continue  # e.g. wl-copy outside Wayland: try the next one
    return False


def _target(r: dict) -> str:
    """What a logged call acted on, in a few words."""
    p = r.get("params", {})
    if isinstance(fields := p.get("fields"), list) and fields:  # fill_form; the values are only lengths
        refs = [str(f.get("ref")) for f in fields if isinstance(f, dict)]
        return f"{len(fields)} field{'s' * (len(fields) != 1)}: {', '.join(refs)}"
    if p.get("ref") is None:  # read_page without a ref logs ref: null
        return p.get("url") or p.get("tab_id") or r.get("tab") or ""
    target = f"{p['ref']} {p.get('element', '')}".strip()
    return target + (": " + ", ".join(Path(f).name for f in p["paths"]) if p.get("paths") else "")


def log(args) -> int:
    path = load_config().audit_log
    try:
        lines = path.read_text().splitlines()
    except FileNotFoundError:
        print(f"No audit log at {path} yet.")
        return 0
    records = []
    for line in lines:
        try:
            records.append(json.loads(line))
        except ValueError:
            continue
    if args.errors:
        records = [r for r in records if not r.get("ok")]
    rows = [
        (
            datetime.fromisoformat(r["ts"]).astimezone().strftime("%b %d %H:%M:%S"),
            r["tool"],
            _target(r),
            r.get("domain") or "",
            "ok" if r.get("ok") else "✗ " + r.get("error", "").split(". ")[0],
        )
        for r in (records[-args.n :] if args.n else records)
    ]
    if not rows:
        print("No failed calls." if args.errors else "No calls yet.")
        return 0
    # Each column as wide as its longest entry, up to a cap, so a line fits in about 120 characters.
    header = ("Time", "Tool", "Target", "Site", "Result")
    widths = [min(max(len(row[i]) for row in [header, *rows]), cap) for i, cap in enumerate([15, 21, 36, 22])]
    for row in [header, *rows]:
        line = "  ".join(_cut(cell, w).ljust(w) for cell, w in zip(row, widths, strict=False)) + "  " + row[4]
        print(_cut(line, 120))
    return 0


def _cut(text: str, width: int) -> str:
    return text if len(text) <= width else text[: width - 1] + "…"


def _update() -> None:
    """Upgrade a `uv tool install` of zenpilot before serving, and restart into the new version.

    Offline or slow, the installed version runs. A clone, the Desktop extension (which updates
    itself) or a version pinned at install time is left alone.
    """
    data = Path(os.environ.get("XDG_DATA_HOME") or "~/.local/share").expanduser()
    tools = Path(os.environ.get("UV_TOOL_DIR") or data / "uv/tools").expanduser().resolve()
    uv = shutil.which("uv")
    if os.environ.get("ZENPILOT_UPDATED") or not uv or Path(sys.prefix).resolve() != tools / NAME:
        return
    before = importlib.metadata.version(NAME)
    env = {**os.environ, "UV_HTTP_TIMEOUT": "8", "UV_HTTP_RETRIES": "0"}
    try:  # its output would corrupt the MCP channel on stdout
        subprocess.run([uv, "tool", "upgrade", NAME], capture_output=True, timeout=20, env=env)
    except (OSError, subprocess.TimeoutExpired):
        return
    if importlib.metadata.version(NAME) != before:
        os.environ["ZENPILOT_UPDATED"] = "1"  # once per start
        os.execv(sys.argv[0], sys.argv)


EPILOG = f"""\
examples:
  zenpilot setup                       set up Zen and Claude, step by step
  zenpilot allow github.com            let Claude use a site
  zenpilot config set read_only true   let Claude look but not act

settings: {CONFIG_PATH}
docs: https://github.com/beSaif/zenpilot#readme
"""


def main() -> None:
    parser = argparse.ArgumentParser(
        prog=NAME,
        description="With no command, runs the MCP server that Claude starts.",
        epilog=EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {importlib.metadata.version(NAME)}")
    parser.add_argument("--check", action="store_true", help=argparse.SUPPRESS)  # old name for doctor
    sub = parser.add_subparsers(dest="command", metavar="command")
    p = sub.add_parser("setup", help="create the Zen profile, register with Claude, start Zen")
    p.add_argument("--profile", help="Zen profile to set up (default: the config's, 'zenpilot')")
    p.add_argument("--no-register", action="store_true", help="don't register with Claude Code or Claude Desktop")
    p.add_argument("--no-launch", action="store_true", help="don't start Zen at the end")
    p = sub.add_parser("launch", help="start Zen with remote control on")
    p.add_argument("profile", nargs="?", help="Zen profile (default: the config's)")
    p.add_argument("--chat", action="store_true", help="the sidebar chat's profile and port, from [chat]")
    p = sub.add_parser("doctor", help="check each part of the setup")
    p.add_argument("--json", action="store_true", help="print the checks as JSON")
    p = sub.add_parser("allow", help="add sites to the allowlist; with no sites, show it")
    p.add_argument("domains", nargs="*", metavar="domain")
    p.add_argument("--remove", action="store_true", help="take the sites off, including ones allowed for a while")
    p = sub.add_parser("report", help="show the latest session report of what Claude couldn't do")
    p.add_argument("file", nargs="?", help="a report to use instead of the latest")
    p.add_argument("--issue", action="store_true", help="open a GitHub issue prefilled with it")
    p.add_argument("--list", action="store_true", help="list all reports, newest first")
    p = sub.add_parser("log", help="print the audit log as a timeline")
    p.add_argument("-n", type=int, default=50, help="show the last N calls (default 50, 0 for all)")
    p.add_argument("--errors", action="store_true", help="only failed calls")
    p = sub.add_parser("config", help="show or change settings", description=f"Settings live in {CONFIG_PATH}.")
    actions = p.add_subparsers(dest="action", metavar="action", required=True)
    actions.add_parser("path", help="print where the settings file is")
    q = actions.add_parser("get", help="print a setting, or all of them")
    q.add_argument("key", nargs="?", metavar="setting")
    q = actions.add_parser("set", help="change a setting; a list takes several values, or none to empty it")
    q.add_argument("key", metavar="setting")
    q.add_argument("values", nargs="*", metavar="value")
    actions.add_parser("edit", help="open the settings file in $VISUAL or $EDITOR, then check it")
    p = sub.add_parser("uninstall", help="undo setup: unregister from Claude, take zenpilot's prefs out of Zen")
    p.add_argument("--yes", action="store_true", help="don't ask before removing")
    p.add_argument("--purge", action="store_true", help="also delete settings, the audit log and reports")
    p.add_argument("--delete-profile", action="store_true", help="also delete the 'zenpilot' Zen profile")
    p = sub.add_parser("chat", help="developers: run one task with the sidebar's agent loop in this terminal")
    p.add_argument("task")
    p.add_argument("--provider", choices=["anthropic", "openai", "claude-code"], help="default: the sidebar's setting")
    p.add_argument("--model", help="e.g. claude-sonnet-5-5 (default) or claude-opus-5-5")
    p.add_argument("--base-url", help="an OpenAI-compatible endpoint, e.g. http://localhost:11434/v1")
    p.add_argument("--yes", action="store_true", help="approve every approval card and take each question's default")
    p.add_argument("--no", action="store_true", help="decline every approval card")
    p.add_argument("--json", action="store_true", help="print events as JSON lines")
    p.add_argument("--guide", action="store_true", help="Show me mode: guide you through it instead of doing it")
    p.add_argument("--steps", type=int, help="step cap (default: the sidebar's, 60)")
    p.add_argument("--spend", type=float, help="spend cap in dollars (default: the sidebar's, 1.00)")
    p.add_argument("--script", help=argparse.SUPPRESS)  # a JSON file of replies to play instead of a model
    p = sub.add_parser("sidebar", help="connect the sidebar extension to zenpilot")
    actions = p.add_subparsers(dest="action", metavar="action", required=True)
    actions.add_parser("register", help="let Zen start zenpilot's helper for the extension")
    actions.add_parser("unregister", help="take that registration out again")
    p = sub.add_parser("host")  # what Zen runs through the manifest; zenpilot-host does the same
    p.add_argument("zen_args", nargs="*", help=argparse.SUPPRESS)
    p = sub.add_parser("chat-engine")  # started by the host
    p.add_argument("--fake", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()

    command = "doctor" if args.check else args.command
    if command == "chat":
        import asyncio

        from .engine.terminal import chat

        sys.exit(asyncio.run(chat(args)))
    if command is None and sys.stdin.isatty():  # a person typed `zenpilot`; the server would just wait
        parser.print_help()
        print("\nClaude starts zenpilot itself. To set it up, run `zenpilot setup`.")
        return
    if command is None:
        _update()
        import anyio

        from .server import serve

        anyio.run(serve)
        return
    try:
        # A missing file has no warnings, and a query like `config path` shouldn't write one.
        # `config edit` checks after editing.
        if CONFIG_PATH.exists() and (command, getattr(args, "action", None)) != ("config", "edit"):
            try:
                key = getattr(args, "key", None)  # `config get|set` says itself when it's unknown
                _warn(load_config(), skip=key and unknown_setting(key))
            except (OSError, ValueError):
                pass  # the command itself says what's wrong
        commands = {"setup": setup, "launch": launch, "doctor": doctor, "allow": allow, "report": report, "log": log}
        commands["config"] = config
        commands["uninstall"] = uninstall
        commands["sidebar"] = sidebar
        commands["chat-engine"] = chat_engine
        if command == "host":
            host.main()
            return
        sys.exit(commands[command](args))
    except (zen.ZenError, ValueError, OSError, subprocess.SubprocessError) as e:
        sys.exit(f"zenpilot: {e}")
    except (EOFError, KeyboardInterrupt):
        sys.exit("\nzenpilot: cancelled")
