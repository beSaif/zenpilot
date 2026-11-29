"""Command line: with no command, the MCP server; otherwise setup, launch, doctor, allow and log."""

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
from datetime import datetime
from pathlib import Path

from . import report as reports
from . import zen
from .safety import (
    CONFIG_PATH,
    SETTINGS,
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
CLAUDE_CODE_CONFIG = Path("~/.claude.json").expanduser()
DESKTOP_REGISTERED = "✓ Claude Desktop: registered; restart Claude Desktop to load it"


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
    added = zen.ensure_prefs(path, [zen.SAFE_PREF, zen.WELCOME_PREF, zen.DIALOG_PREF, *_prefs(cfg)])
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


def _launch(name: str, cfg, confirm) -> bool:
    """zen.launch, saying so first: waiting for Zen can take 20s."""
    if zen.port_open(cfg.port):
        return False
    print(f"Starting Zen on profile “{name}”…", flush=True)
    return zen.launch(name, cfg.port, confirm, prefs=_prefs(cfg))


def launch(args) -> int:
    cfg = load_config()
    name = args.profile or cfg.profile or zen.DEFAULT_PROFILE
    if _launch(name, cfg, _yes if _interactive() else None):
        print(f"✓ Started Zen on profile “{name}” with remote control on port {cfg.port}.")
    else:
        print(f"· Something is already listening on port {cfg.port}, probably Zen with remote control. Nothing to do.")
    return 0


def doctor(args) -> int:
    problems = 0
    print(f"✓ zenpilot {importlib.metadata.version(NAME)} in {sys.prefix}")

    def report(ok: bool, good: str, bad: str) -> bool:
        nonlocal problems
        problems += not ok
        print(f"✓ {good}" if ok else f"✗ {bad}")
        return ok

    try:
        cfg = load_config()
    except (OSError, ValueError) as e:
        print(f"✗ Config error in {CONFIG_PATH}: {e}")
        return 1
    modes = [m for m, on in [("read-only", cfg.read_only), ("ALL SITES ALLOWED", cfg.allow_all_sites)] if on]
    print(f"✓ Config {CONFIG_PATH}" + (f" ({', '.join(modes)})" if modes else ""))
    print(f"  allowlist: {', '.join(cfg.allowlist) or '(empty)'}")
    if granted := _grants():
        print(f"  for now: {granted}")
    report(bool(zen.command()), f"Zen installed: {zen.installed_at()}", zen.not_installed())
    path = zen.profile_path(cfg.profile) if cfg.profile else None
    if cfg.profile is None:
        print("· No Zen profile chosen yet; you'll be asked on first use, or run `zenpilot setup`")
    elif report(bool(path), f"Zen profile '{cfg.profile}'", f"No Zen profile '{cfg.profile}'. Run `zenpilot setup`."):
        report(
            zen.is_safe(path),
            f"{zen.SAFE_PREF[0]} is off in its user.js",
            f"{zen.SAFE_PREF[0]} isn't set to false in {path / 'user.js'}. Run `zenpilot setup`.",
        )
        seen = {**zen.prefs(path, "prefs.js"), **zen.prefs(path)}.get(zen.WELCOME_PREF[0]) == "true"
        report(seen, "Welcome screen dismissed", "Zen's welcome screen isn't dismissed yet. Run `zenpilot setup`.")
        if cfg.upload_dirs:
            report(
                zen.prefs(path).get(zen.UPLOAD_PREF[0]) == "true",
                f"{zen.UPLOAD_PREF[0]} is on, so uploads work",
                f"Uploads need {zen.UPLOAD_PREF[0]} in its user.js. Run `zenpilot setup`, then restart Zen.",
            )
    if zen.port_open(cfg.port):
        problems += not asyncio.run(_print_tabs(cfg.port))
    elif path and zen.holder(path):
        report(False, "", f"Zen is open on '{cfg.profile}' without remote debugging. `zenpilot launch` reopens it.")
    elif cfg.auto_launch:
        print(f"· Zen isn't listening on port {cfg.port}; zenpilot will start it on the first tool call")
    else:
        report(False, "", f"Zen isn't listening on port {cfg.port}. Run `zenpilot launch`.")
    for client, file in [("Claude Code", CLAUDE_CODE_CONFIG), ("Claude Desktop", DESKTOP_CONFIG)]:
        cmd = _registered(file)
        print(f"✓ {client}: {cmd}" if cmd else f"· {client}: not registered (`zenpilot setup` does it)")
    extensions = _desktop_extensions(DESKTOP_CONFIG.parent)
    for ext, version, enabled in extensions:
        print(f"✓ Claude Desktop extension {ext}: zenpilot {version}" if enabled else f"· {ext}: disabled")
    if bool(_registered(DESKTOP_CONFIG)) + sum(enabled for *_, enabled in extensions) > 1:
        report(
            False,
            "",
            f"Claude Desktop has more than one zenpilot. Remove the extension or the entry in {DESKTOP_CONFIG}.",
        )
    return 1 if problems else 0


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
        raise ValueError(unknown_setting(key))
    if args.action == "path":
        print(CONFIG_PATH)
    elif args.action == "get":
        load_config()  # a bad value is an error here too, saying which one
        values = defaults() | read_settings(CONFIG_PATH)
        for k in [key] if key else SETTINGS:
            print(f"{k} = {json.dumps(values[k])}" if k in values else f"{k} = (not set)")
    elif args.action == "set":
        return _set(key, args.values)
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
    sub.add_parser("doctor", help="check each part of the setup")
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
        sys.exit(commands[command](args))
    except (zen.ZenError, ValueError, OSError, subprocess.SubprocessError) as e:
        sys.exit(f"zenpilot: {e}")
    except (EOFError, KeyboardInterrupt):
        sys.exit("\nzenpilot: cancelled")
