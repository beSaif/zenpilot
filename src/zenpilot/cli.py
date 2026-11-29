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
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path

from . import report as reports
from . import safety, zen
from .safety import CONFIG_PATH, grants, load_config, normalize_domain, revoke, set_config_value

NAME = "zenpilot"
DESKTOP_CONFIG = Path(
    "~/Library/Application Support/Claude/claude_desktop_config.json"
    if zen.MAC
    else "~/.config/Claude/claude_desktop_config.json"  # no official Linux app; community builds use this
).expanduser()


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
        return "· Claude Code: `claude` isn't on PATH, skipped"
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
    return "✓ Claude Desktop: registered; restart Claude Desktop to load it"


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
    except BrowserError as e:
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
        if answer.isdigit() and 1 <= int(answer) <= len(names):
            return names[int(answer) - 1]


def setup(args) -> int:
    cfg = load_config()
    if not zen.command():
        raise zen.ZenError(zen.not_installed())
    interactive = _interactive() and not args.profile
    name = args.profile or (_pick_profile(cfg.profile) if interactive else cfg.profile or zen.DEFAULT_PROFILE)
    existed = zen.profile_path(name) is not None
    path = zen.resolve(name)  # creates only the dedicated profile, so a typo can't make a new one
    print(f"✓ Zen profile '{name}'" + ("" if existed else " created"))
    added = zen.ensure_prefs(path, [zen.SAFE_PREF, zen.WELCOME_PREF, zen.DIALOG_PREF, *_prefs(cfg)])
    print(f"✓ Set {', '.join(added)} in its user.js" if added else "✓ Its user.js already has zenpilot's prefs")
    if name != cfg.profile:
        set_config_value("profile", name)
        print(f'✓ Set profile = "{name}" in {CONFIG_PATH}')
    if interactive:
        print(f"\nClaude may use: {', '.join(cfg.allowlist) or '(no sites)'}.")
        print("When it needs another site, a dialog asks you.")
        if sites := input("Sites to allow now, separated by spaces (Enter to skip): ").split():
            allow(argparse.Namespace(domains=sites, remove=False))
        print()
    if not args.no_register:
        cmd = server_command()
        print(register_claude_code(cmd))
        print(register_desktop(cmd))
    if args.no_launch:
        return 0
    if zen.launch(name, cfg.port, _yes if interactive else None, prefs=_prefs(cfg)):
        print(f"✓ Started Zen on profile '{name}'")
    return 0 if asyncio.run(_print_tabs(cfg.port)) else 1


def _prefs(cfg) -> list[tuple[str, str]]:
    return [zen.UPLOAD_PREF] if cfg.upload_dirs else []


def launch(args) -> int:
    cfg = load_config()
    name = args.profile or cfg.profile or zen.DEFAULT_PROFILE
    if zen.launch(name, cfg.port, _yes if _interactive() else None, prefs=_prefs(cfg)):
        print(f"Started Zen on profile '{name}' with remote debugging on port {cfg.port}.")
    else:
        print(f"Something is already listening on port {cfg.port}, probably Zen with remote debugging.")
    return 0


@dataclass
class Check:
    section: str
    name: str
    status: str  # "ok", "problem", "warning" or "na" (not applicable)
    detail: str = ""
    fix: str | None = None


SECTIONS = ["zenpilot", "Settings", "Zen", "Popups", "Claude"]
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
        except BrowserError as e:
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

    installed, cmd, scope = _claude_code()
    if cmd:
        add("Claude", "Claude Code", "ok", f"{cmd} ({scope} scope)")
    elif installed:
        # setup skips Claude Code without `claude` on PATH
        fix = setup if shutil.which("claude") else "Put `claude` on your PATH, then run `zenpilot setup`."
        add("Claude", "Claude Code", "warning", "zenpilot isn't registered", fix)
    else:
        add("Claude", "Claude Code", "na", "not installed")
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
    return checks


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


def _uv_tool() -> bool:
    """Whether this zenpilot was installed with `uv tool install`."""
    data = Path(os.environ.get("XDG_DATA_HOME") or "~/.local/share").expanduser()
    tools = Path(os.environ.get("UV_TOOL_DIR") or data / "uv/tools").expanduser().resolve()
    return Path(sys.prefix).resolve() == tools / NAME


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


def uninstall(args) -> int:
    try:
        cfg = load_config() if CONFIG_PATH.exists() else None  # load_config would create it
    except (OSError, ValueError):
        cfg = None
    steps, keeps, later = [], [], []  # (what, how) to remove; what stays; what's left to the user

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
        reset = [k for k in (zen.DIALOG_PREF[0], zen.UPLOAD_PREF[0]) if k in zen.own_prefs(path)]
        if reset and cfg.profile != zen.DEFAULT_PROFILE:
            later.append(f"Zen keeps the values zenpilot set: reset {' and '.join(reset)} in about:config.")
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
    elif gone:
        keeps.append(f"settings and logs in {', '.join(map(str, gone))} (--purge deletes them)")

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
    domains = [normalize_domain(d) for d in args.domains]
    if "" in domains:
        raise ValueError("not a domain: " + args.domains[domains.index("")])
    if args.remove:
        new = [d for d in cfg.allowlist if d not in domains]
        if set(domains) & set(grants()):
            revoke(domains)
    else:
        new = list(dict.fromkeys(cfg.allowlist + domains))
    if new != cfg.allowlist:
        set_config_value("allowlist", new)
    print(f"Allowlist: {', '.join(new) or '(empty)'}")
    if granted := _grants():
        print(f"For now: {granted}")
    return 0


def _grants() -> str:
    """Sites allowed for a while from the dialog, with when that ends."""
    today = datetime.now().date()

    def until(ts: float) -> str:
        end = datetime.fromtimestamp(ts)
        return end.strftime("%H:%M" if end.date() == today else "%a %H:%M")

    return ", ".join(f"{d} (until {until(ts)})" for d, ts in sorted(grants().items()))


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
    text = path.read_text()
    if not args.issue:
        print(f"{path}\n\n{text}", end="")
        return 0
    url, fits = reports.issue_url(text)
    if not fits:
        if _copy(text):
            print("The report is too long for a link, so it's on your clipboard: paste it into the issue.")
        else:
            print("The report is too long for a link: paste it into the issue from the file above.")
    print(f"Opening a new GitHub issue for {path}. Check it for anything private before you submit.")
    subprocess.run(["open" if zen.MAC else "xdg-open", url], check=True)
    return 0


def _copy(text: str) -> bool:
    """Put text on the clipboard. False if this machine has no tool for it."""
    tools = [["pbcopy"]] if zen.MAC else [["wl-copy"], ["xclip", "-selection", "clipboard"], ["xsel", "-ib"]]
    for cmd in tools:
        if shutil.which(cmd[0]):
            subprocess.run(cmd, input=text, text=True, check=True)
            return True
    return False


def _target(r: dict) -> str:
    """What a logged call acted on, in a few words."""
    p = r.get("params", {})
    if "ref" not in p:
        return p.get("url") or p.get("tab_id") or ""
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
    for r in records[-args.n :] if args.n else records:
        when = datetime.fromisoformat(r["ts"]).astimezone().strftime("%Y-%m-%d %H:%M:%S")
        target = _target(r)
        target = target if len(target) <= 60 else target[:59] + "…"
        status = "ok" if r.get("ok") else "✗ " + r.get("error", "").split(". ")[0]
        print(f"{when}  {r['tool']:<10} {target:<60}  {r.get('domain') or '':<24} {status}")
    return 0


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


def main() -> None:
    parser = argparse.ArgumentParser(prog=NAME, description="With no command, runs the MCP server that Claude starts.")
    parser.add_argument("--check", action="store_true", help=argparse.SUPPRESS)  # old name for doctor
    sub = parser.add_subparsers(dest="command", metavar="command")
    p = sub.add_parser("setup", help="create the Zen profile, register with Claude, start Zen")
    p.add_argument("--profile", help="Zen profile to set up (default: the config's, 'zenpilot')")
    p.add_argument("--no-register", action="store_true", help="don't register with Claude Code or Claude Desktop")
    p.add_argument("--no-launch", action="store_true", help="don't start Zen at the end")
    p = sub.add_parser("launch", help="start Zen with remote debugging")
    p.add_argument("profile", nargs="?", help="Zen profile (default: the config's)")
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
    p = sub.add_parser("uninstall", help="undo setup: unregister from Claude, take zenpilot's prefs out of Zen")
    p.add_argument("--yes", action="store_true", help="don't ask before removing")
    p.add_argument("--purge", action="store_true", help="also delete settings, the audit log and reports")
    p.add_argument("--delete-profile", action="store_true", help="also delete the 'zenpilot' Zen profile")
    args = parser.parse_args()

    command = "doctor" if args.check else args.command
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
        commands = {"setup": setup, "launch": launch, "doctor": doctor, "allow": allow, "report": report, "log": log}
        commands["uninstall"] = uninstall
        sys.exit(commands[command](args))
    except (zen.ZenError, ValueError, OSError, subprocess.SubprocessError) as e:
        sys.exit(f"zenpilot: {e}")
    except (EOFError, KeyboardInterrupt):
        sys.exit("\nzenpilot: cancelled")
