"""Finding, preparing and launching Zen profiles (macOS and Linux)."""

import configparser
import os
import plistlib
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path

MAC = sys.platform == "darwin"
ZEN_APP = Path("/Applications/Zen.app")
ZEN_BIN = ZEN_APP / "Contents/MacOS/zen"
FLATPAK_ID = "app.zen_browser.zen"
# Where Linux installs that aren't on PATH put the binary (tarball, AUR, distro packages).
LINUX_BINS = [
    Path("/opt/zen/zen"),
    Path("/opt/zen-browser-bin/zen-bin"),
    Path("/usr/lib/zen/zen"),
    Path("~/.local/share/zen/zen").expanduser(),
    Path("~/.local/zen/zen").expanduser(),
]


def _data_dir() -> Path:
    """Where Zen keeps profiles.ini. Linux has moved between ~/.zen and ~/.config/zen, so look."""
    home = Path.home()
    if MAC:
        return home / "Library/Application Support/zen"
    config = Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config")
    flatpak = home / ".var/app" / FLATPAK_ID
    candidates = [home / ".zen", config / "zen", flatpak / ".zen", flatpak / "config/zen"]
    return next((d for d in candidates if (d / "profiles.ini").exists()), candidates[0])


ZEN_DIR = _data_dir()
DEFAULT_PROFILE = "zenpilot"  # the dedicated, logged-out profile zenpilot creates

# With remote debugging, Firefox's remote agent rewrites ~40 prefs for test automation
# (Safe Browsing, password saving, popup blocker, ...) and Zen persists them. This stops it.
SAFE_PREF = ("remote.prefs.recommended", "false")
# Until Zen's welcome screen is dismissed, pages have a 0x0 viewport.
WELCOME_PREF = ("zen.welcome-screen.seen", "true")
# The one recommended automation pref uploads need: input.setFiles builds File objects in the
# page's process. Only written once the user lists upload_dirs.
UPLOAD_PREF = ("dom.file.createInChild", "true")
# Another recommended one: without it, a dialog that quickly follows another (a "Deleted" alert
# after a "Delete this?" confirm) gets a "Don't allow this site to prompt you again" checkbox,
# and BiDi can neither see nor answer that kind, so the page stays stuck until the user does.
DIALOG_PREF = ("dom.successive_dialog_time_limit", "0")
# Claude's tab stays in the background while the user is in another app, since selecting it would bring
# Zen to the front. Firefox runs a background tab's timers at most once a second, and its rendering
# (scroll events, IntersectionObserver, requestAnimationFrame) slower the longer it's hidden, which
# breaks pages that poll, debounce or load as they scroll. These give it foreground timers and 60 fps.
BACKGROUND_PREFS = [
    ("dom.min_background_timeout_value", "4"),
    ("dom.min_background_timeout_value_without_budget_throttling", "4"),
    ("layout.throttled_frame_rate", "60"),
]

_PREF_RE = re.compile(r'^\s*user_pref\(\s*"([^"]+)"\s*,\s*(.+?)\s*\)\s*;', re.M)
_PREF_LINE = re.compile(r'^\s*user_pref\(\s*"([^"]+)"\s*,\s*(.+?)\s*\)\s*;\s*$')
# zenpilot's prefs sit between these lines in user.js, so reruns update them and uninstall finds them.
BLOCK_BEGIN = "// zenpilot begin"
BLOCK_END = "// zenpilot end"
# Every pref zenpilot has written, to recognise the unmarked "// zenpilot" blocks older versions appended.
OWN_PREFS = {SAFE_PREF[0], WELCOME_PREF[0], UPLOAD_PREF[0], DIALOG_PREF[0], *(k for k, _ in BACKGROUND_PREFS)}


class ZenError(Exception):
    """A setup or launch failure with a message for the user (or the model)."""


class ZenRunning(ZenError):
    """Zen is open, so it can't be changed now."""


def command() -> list[str] | None:
    """The command that runs Zen, or None if it isn't installed.

    On Linux, $ZENPILOT_ZEN overrides the search (it may hold a command with arguments).
    """
    if MAC:
        return [str(ZEN_BIN)] if ZEN_BIN.exists() else None
    if override := os.environ.get("ZENPILOT_ZEN"):
        return shlex.split(override)
    for name in ("zen", "zen-browser", "zen-bin"):
        if found := shutil.which(name):
            return [found]
    for path in LINUX_BINS:
        if path.exists():
            return [str(path)]
    if shutil.which("flatpak") and (Path.home() / ".var/app" / FLATPAK_ID).exists():
        return ["flatpak", "run", FLATPAK_ID]
    return None


def not_installed() -> str:
    if MAC:
        return f"Zen isn't installed at {ZEN_APP}. Get it from https://zen-browser.app"
    return "Can't find Zen. Install it from https://zen-browser.app, or set ZENPILOT_ZEN to the command that starts it."


def installed_at() -> str:
    cmd = command()
    return str(ZEN_APP if MAC else shlex.join(cmd)) if cmd else ""


def quit_keys() -> str:
    return "Cmd+Q" if MAC else "Ctrl+Q"


def _profiles() -> dict[str, Path]:
    ini = configparser.ConfigParser(interpolation=None)
    ini.read(ZEN_DIR / "profiles.ini")
    found = {}
    for section in ini.sections():
        s = ini[section]
        if section.startswith("Profile") and "Name" in s and "Path" in s:
            found[s["Name"]] = ZEN_DIR / s["Path"] if s.get("IsRelative", "1") == "1" else Path(s["Path"])
    return found


def profile_names() -> list[str]:
    return list(_profiles())


def profile_path(name: str) -> Path | None:
    return _profiles().get(name)


def default_profile() -> str | None:
    """The profile Zen opens without -P: the install's default, else the one marked Default=1."""
    ini = configparser.ConfigParser(interpolation=None)
    try:
        ini.read([ZEN_DIR / "profiles.ini", ZEN_DIR / "installs.ini"])
    except configparser.Error:
        return None
    names = {path.resolve(): name for name, path in _profiles().items()}
    for section in ini.sections():
        if section.startswith("Install") and (rel := ini[section].get("Default")):
            if name := names.get((ZEN_DIR / rel).resolve()):
                return name
    marked = (ini[s].get("Name") for s in ini.sections() if s.startswith("Profile") and ini[s].get("Default") == "1")
    return next(marked, None)


def describe(name: str) -> str:
    """A hint for telling profiles apart, since most are named like 'Default (release)'."""
    path = profile_path(name)
    if not path or not (path / "prefs.js").exists():
        return "never used"
    used = (path / "prefs.js").stat().st_mtime
    notes = ["open now" if holder(path) else time.strftime("last used %b %-d, %Y", time.localtime(used))]
    if account := prefs(path, "prefs.js").get("services.sync.username"):
        notes.append("signed in as " + account.strip('"'))
    return ", ".join(notes)


def resolve(name: str) -> Path:
    """The profile's folder. Only the dedicated profile is created when missing, so a typo can't make one."""
    if path := profile_path(name):
        return path
    if name != DEFAULT_PROFILE:
        names = ", ".join(f"'{n}'" for n in profile_names()) or "none"
        raise ZenError(f"There is no Zen profile named '{name}' (profiles: {names}). Run `zenpilot setup` to pick one.")
    path = create_profile(name)
    ensure_prefs(path, [SAFE_PREF, WELCOME_PREF])
    return path


def create_profile(name: str) -> Path:
    global ZEN_DIR
    cmd = command()
    if not cmd:
        raise ZenError(not_installed())
    subprocess.run([*cmd, "-CreateProfile", name], check=True, capture_output=True, timeout=60)
    path = profile_path(name)
    if not path and not MAC:  # Zen's first run may have picked another data folder than the one guessed
        ZEN_DIR = _data_dir()
        path = profile_path(name)
    if not path:
        raise ZenError(f"`zen -CreateProfile {name}` didn't register a profile in {ZEN_DIR / 'profiles.ini'}.")
    path.mkdir(parents=True, exist_ok=True)
    return path


def delete_profile(name: str, dry_run: bool = False) -> Path:
    """Delete the dedicated profile: its entry in profiles.ini, then its folder. Returns the folder.

    Refuses anything but the dedicated profile, a folder outside Zen's, Zen's default profile and
    a running Zen, whose own copy of profiles.ini would bring the entry back. dry_run only checks.
    """
    manual = "Remove it in Zen instead: open about:profiles and click Remove next to it."
    if name != DEFAULT_PROFILE:
        raise ZenError(f"zenpilot only deletes its own '{DEFAULT_PROFILE}' profile, not '{name}'.")
    profiles = _profiles()
    path = profiles.get(name)
    if not path:
        raise ZenError(f"There is no Zen profile named '{name}'.")
    if any(holder(p) for p in profiles.values()):
        raise ZenRunning(f"Zen is open. Quit it ({quit_keys()}) and retry.")
    if not path.resolve().is_relative_to(ZEN_DIR.resolve()) or path.resolve() == ZEN_DIR.resolve():
        raise ZenError(f"The '{name}' profile is at {path}, outside Zen's folder, so zenpilot leaves it. {manual}")
    ini = ZEN_DIR / "profiles.ini"
    lines = ini.read_text().splitlines(keepends=True)
    heads = [(i, m[1]) for i, line in enumerate(lines) if (m := re.match(r"\s*\[([^\]]+)\]\s*$", line))]
    parsed, installs = configparser.ConfigParser(interpolation=None), configparser.ConfigParser(interpolation=None)
    try:
        parsed.read_string("".join(lines))
        installs.read(ZEN_DIR / "installs.ini")
    except configparser.Error as e:
        raise ZenError(f"Can't read Zen's profile list: {e}. {manual}") from None
    section = next(s for _, s in heads if s.startswith("Profile") and parsed[s].get("Name") == name)
    rel = parsed[section].get("Path", "")
    defaults = [c.get("Default") for c in [*parsed.values(), *installs.values()] if not c.name.startswith("Profile")]
    if parsed[section].get("Default") == "1" or rel in defaults:
        raise ZenError(f"The '{name}' profile is Zen's default. {manual}")
    if dry_run:
        return path
    # Zen reads Profile0, Profile1, ... and stops at the first gap, so the ones after it move up.
    number = int(section.removeprefix("Profile"))
    out, skip = [], False
    for i, line in enumerate(lines):
        head = next((s for n, s in heads if n == i), None)
        if head is not None:
            skip = head == section
            if not skip and re.fullmatch(r"Profile\d+", head) and int(head[7:]) > number:
                line = line.replace(f"[{head}]", f"[Profile{int(head[7:]) - 1}]")
        if not skip:
            out.append(line)
    tmp = ini.with_name("profiles.ini.zenpilot-tmp")
    tmp.write_text("".join(out))
    tmp.replace(ini)
    if path.exists():
        shutil.rmtree(path)
    return path


def prefs(profile: Path, file: str = "user.js") -> dict[str, str]:
    try:
        return dict(_PREF_RE.findall((profile / file).read_text()))
    except FileNotFoundError:
        return {}


def _blocks(lines: list[str]) -> list[tuple[int, int]]:
    """Line spans [start, end) of zenpilot's blocks: marked ones, and older versions' unmarked ones."""
    spans = []
    i = 0
    while i < len(lines):
        line, j = lines[i].strip(), i + 1
        if line == BLOCK_BEGIN:
            # Only comments and prefs inside, so a stray begin line can't swallow the user's own lines.
            while j < len(lines) and lines[j].strip() not in (BLOCK_BEGIN, BLOCK_END):
                if not (_PREF_LINE.match(lines[j]) or lines[j].startswith("//")):
                    break
                j += 1
            if j < len(lines) and lines[j].strip() == BLOCK_END:
                spans.append((i, j + 1))
                i = j + 1
                continue
        elif line == "// zenpilot":
            while j < len(lines) and (m := _PREF_LINE.match(lines[j])) and m[1] in OWN_PREFS:
                j += 1
            if j > i + 1:
                spans.append((i, j))
                i = j
                continue
        i += 1
    return spans


def _without(lines: list[str], spans: list[tuple[int, int]], keep_first: bool) -> tuple[list[str], int]:
    """The lines outside the blocks, and where the first block was among them.

    Each block also takes the blank line before it, which zenpilot wrote with it, unless
    keep_first leaves that one for a block written back in the same place.
    """
    drop = set()
    for n, (start, end) in enumerate(spans):
        drop.update(range(start, end))
        if start and not lines[start - 1].strip() and not (keep_first and n == 0):
            drop.add(start - 1)
    rest = [line for i, line in enumerate(lines) if i not in drop]
    first = spans[0][0] if spans else len(lines)
    return rest, sum(1 for i in range(first) if i not in drop)


def _user_js(profile: Path) -> tuple[list[str], list[tuple[int, int]], dict[str, str]]:
    """user.js as lines, the spans of zenpilot's blocks, and the prefs they set."""
    try:  # newline="" keeps a CRLF user.js as it is
        with open(profile / "user.js", newline="") as f:
            lines = f.read().splitlines(keepends=True)
    except FileNotFoundError:
        lines = []
    spans = _blocks(lines)
    own = dict(m.groups() for s, e in spans for line in lines[s:e] if (m := _PREF_LINE.match(line)))
    return lines, spans, own


def own_prefs(profile: Path) -> dict[str, str]:
    """The prefs zenpilot's blocks in the profile's user.js set."""
    return _user_js(profile)[2]


def ensure_prefs(profile: Path, wanted: list[tuple[str, str]]) -> list[str]:
    """Set prefs in zenpilot's block of user.js. Returns the names whose value changed.

    The block is updated in place; older versions' unmarked blocks are merged into it.
    Everything else in user.js stays as it is.
    """
    lines, spans, own = _user_js(profile)
    have = dict(_PREF_RE.findall("".join(lines)))  # what Zen applies: the last line for a pref wins
    changed = [k for k, v in wanted if have.get(k) != v]
    marked = len(spans) == 1 and lines[spans[0][0]].strip() == BLOCK_BEGIN
    if not changed and (marked or not spans):
        return []
    own |= dict(wanted)
    rest, at = _without(lines, spans, keep_first=True)
    later = dict(_PREF_RE.findall("".join(rest[at:])))
    nl = "\r\n" if lines and lines[0].endswith("\r\n") else "\n"
    block = [f"{BLOCK_BEGIN}{nl}", f"// Kept up to date by zenpilot. `zenpilot uninstall` removes it.{nl}"]
    block += [*(f'user_pref("{k}", {v});{nl}' for k, v in own.items()), f"{BLOCK_END}{nl}"]
    if not spans or any(later.get(k, v) != v for k, v in wanted):
        # New, or a line further down would override what's wanted: it goes last, where it wins.
        if rest and not rest[-1].endswith("\n"):
            rest[-1] += nl
        block = [nl, *block] if rest else block
        at = len(rest)
    # Written in place rather than replaced, so a user.js that's a symlink stays one.
    (profile / "user.js").write_text("".join(rest[:at] + block + rest[at:]), newline="")
    return changed


def remove_prefs(profile: Path) -> dict[str, str]:
    """Take zenpilot's blocks out of user.js, keeping the rest. Returns the prefs they set."""
    lines, spans, own = _user_js(profile)
    if not spans:
        return {}
    rest = "".join(_without(lines, spans, keep_first=False)[0])
    if rest.strip():
        (profile / "user.js").write_text(rest, newline="")
    else:  # only zenpilot ever wrote to it
        (profile / "user.js").unlink()
    return own


def is_safe(profile: Path) -> bool:
    return prefs(profile).get(SAFE_PREF[0]) == SAFE_PREF[1]


def frontmost(pid: int | None) -> bool:
    """Whether Zen process pid is the app in front. True off macOS, or without a pid: there's no cheap check."""
    if not MAC or pid is None:
        return True
    front = subprocess.run(["lsappinfo", "front"], capture_output=True, text=True).stdout.strip()
    info = subprocess.run(["lsappinfo", "info", "-only", "pid", front], capture_output=True, text=True).stdout
    found = re.search(r'"?pid"?\s*=\s*(\d+)', info)
    return bool(found) and int(found[1]) == pid


def port_open(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0


# Zen's remote agent asks nothing of whoever connects, so zenpilot checks who listens before it sends
# anything: a process that took the port first (any local user can bind one above 1024) would get every
# URL, page, screenshot and typed password. The port must be held by a Zen or Firefox of this user.
TRUST_PORT = "ZENPILOT_TRUST_PORT"  # "1" skips the check, for setups it can't see into
_BROWSER_NAME = re.compile(r"(zen|firefox)(?![a-z])")
# Nix runs a wrapped program as ".<name>-wrapped", and Linux cuts /proc/<pid>/comm to 15 characters.
_NIX_WRAPPED = {
    form
    for name in ("zen", "zen-bin", "firefox", "firefox-bin")
    for form in (f".{name}-wrapped", f".{name}-wrapped"[:15])
}


def _is_browser(command: str) -> bool:
    name = os.path.basename(command.strip()).lower()
    return bool(_BROWSER_NAME.match(name)) or name in _NIX_WRAPPED


def _linux_listeners(port: int, proc: Path) -> dict[int, int]:
    """Socket inode -> owner uid of every TCP socket listening on port, from /proc/net/tcp and tcp6."""
    found = {}
    for table in ("tcp", "tcp6"):
        try:
            rows = (proc / "net" / table).read_text().splitlines()[1:]
        except OSError:
            continue
        for row in rows:
            f = row.split()  # sl local_address rem_address st tx:rx tr:when retrnsmt uid timeout inode
            if len(f) >= 10 and f[3] == "0A" and int(f[1].rsplit(":", 1)[1], 16) == port:  # 0A: LISTEN
                found[int(f[9])] = int(f[7])
    return found


def _linux_browser_holding(inodes: set[int], proc: Path) -> int | None:
    """Pid of a Zen or Firefox of this user with one of the sockets open."""
    sockets = {f"socket:[{i}]" for i in inodes}
    for p in proc.iterdir():
        if not p.name.isdigit():
            continue
        try:
            if p.stat().st_uid != os.getuid() or not _is_browser((p / "comm").read_text()):
                continue
            if any(os.readlink(fd) in sockets for fd in (p / "fd").iterdir()):
                return int(p.name)
        except OSError:  # gone, or not ours to look into
            continue
    return None


def _mac_browser_holding(port: int) -> int | None:
    """Pid of a Zen or Firefox of this user listening on port. lsof only shows this user's processes."""
    cmd = ["lsof", "-nP", "-a", "-u", str(os.getuid()), f"-iTCP:{port}", "-sTCP:LISTEN", "-Fpc"]
    out = subprocess.run(cmd, capture_output=True, text=True, timeout=10).stdout
    pid = None
    for line in out.splitlines():  # "p<pid>" then "c<command>" for each process
        if line.startswith("p"):
            pid = int(line[1:])
        elif line.startswith("c") and pid and _is_browser(line[1:]):
            return pid
    return None


def in_use(port: int, proc: Path = Path("/proc")) -> bool:
    """Whether some client is connected to the Zen on port. True if that can't be told."""
    try:
        if MAC:
            cmd = ["lsof", "-nP", "-a", "-u", str(os.getuid()), f"-iTCP:{port}", "-sTCP:ESTABLISHED", "-Fn"]
            out = subprocess.run(cmd, capture_output=True, text=True, timeout=10).stdout
            return f":{port}->" in out  # Zen's end of a connection
        rows = [r.split() for r in (proc / "net" / "tcp").read_text().splitlines()[1:]]
        return any(r[3] == "01" and int(r[1].rsplit(":", 1)[1], 16) == port for r in rows)  # 01: ESTABLISHED
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):
        return True


def check_listener(port: int, proc: Path = Path("/proc")) -> int | None:
    """Raise ZenError unless what listens on 127.0.0.1:port is a Zen (or Firefox) run by this user.

    Returns its pid on macOS.
    """
    if os.environ.get(TRUST_PORT, "").strip() == "1" or not port_open(port):
        return None  # nothing listening: connecting fails with its own message
    hint = (
        f"zenpilot won't connect: it would send pages and typed text to it. Find it with `lsof -i :{port}`, "
        "quit it or pick another port (`zenpilot config set port <n>`), then restart Zen with `zenpilot launch`."
    )
    try:
        if MAC:
            if (pid := _mac_browser_holding(port)) is None:
                raise ZenError(f"Port {port} is held by a process that isn't Zen, or isn't yours. {hint}")
            return pid
        elif sys.platform.startswith("linux"):
            listeners = _linux_listeners(port, proc)
            if any(uid != os.getuid() for uid in listeners.values()):
                raise ZenError(f"Port {port} is held by another user's process. {hint}")
            if not listeners or _linux_browser_holding(set(listeners), proc) is None:
                raise ZenError(f"Port {port} is held by a process that isn't Zen. {hint}")
        # Other systems: zenpilot doesn't run Zen there, so there's nothing to check against.
        return None
    except (OSError, ValueError, subprocess.SubprocessError) as e:
        raise ZenError(
            f"zenpilot couldn't check which process holds port {port} ({e}). If it's your Zen, "
            f"set {TRUST_PORT}=1 to skip this check."
        ) from None


def holder(profile: Path) -> int | None:
    """Pid of the Zen that has the profile open, if any."""
    if not MAC:
        # Firefox leaves a symlink "lock" -> "127.0.0.1:+<pid>" in the profile while it runs.
        try:
            target = os.readlink(profile / "lock")
        except OSError:
            return None
        found = re.search(r":\+(\d+)$", target)
        return int(found[1]) if found and Path(f"/proc/{found[1]}").exists() else None
    lock = profile / ".parentlock"
    if not lock.exists():
        return None
    out = subprocess.run(["lsof", "-t", str(lock)], capture_output=True, text=True).stdout.split()
    return int(out[0]) if out else None


def quit_zen(pid: int, profile: Path, timeout: float = 30) -> None:
    """Quit one Zen instance the way Cmd+Q does, so it saves its session."""
    if MAC:
        js = f"ObjC.import('AppKit'); $.NSRunningApplication.runningApplicationWithProcessIdentifier({pid}).terminate"
        subprocess.run(["osascript", "-l", "JavaScript", "-e", js], capture_output=True, check=True)
    else:
        try:  # Firefox shuts down cleanly on SIGTERM. Check it's Zen first: a pid in a Flatpak sandbox isn't ours.
            argv0 = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")[0].decode(errors="replace")
            if not re.search(r"(zen|firefox)(?![a-z])", os.path.basename(argv0).lower()):
                raise ZenError(f"Zen is open on this profile, but zenpilot can't stop it. Quit it ({quit_keys()}).")
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass  # already gone
    deadline = time.monotonic() + timeout
    while holder(profile):
        if time.monotonic() > deadline:
            raise ZenError("Zen didn't quit. It may be asking you to confirm closing its windows.")
        time.sleep(0.25)


def _start(cmd: list[str], name: str, port: int, front: bool = False) -> None:
    args = ["-P", name, "--remote-debugging-port", str(port)]
    if MAC:
        # -g: behind the app the user is in, as Claude may start Zen mid-task. A restart the user asked for
        # from the sidebar comes back in front, where they were.
        subprocess.run(["open", "-na" if front else "-gna", str(ZEN_APP), "--args", *args], check=True)
    else:  # detached, so Zen outlives the MCP server
        subprocess.Popen(
            [*cmd, *args],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )


def launch(
    name: str,
    port: int,
    confirm_relaunch: Callable[[str], bool] | None = None,
    timeout: float = 20,
    prefs: list[tuple[str, str]] | None = None,
    front: bool = False,
    restart: bool = False,
) -> bool:
    """Start Zen on profile `name` with remote debugging.

    If the profile is already open without it, Zen is quit and reopened when
    confirm_relaunch(question) agrees. Returns False if something already listens on the port.
    front: on macOS, bring Zen to the front instead of starting it behind the app in use.
    restart: quit and reopen it even if it listens on the port (its session is orphaned).
    """
    if port_open(port) and not restart:
        return False
    path = resolve(name)
    # Before Zen reads user.js, or remote debugging weakens it.
    ensure_prefs(path, [SAFE_PREF, DIALOG_PREF, *BACKGROUND_PREFS, *(prefs or [])])
    if pid := holder(path):
        question = (
            f"Restart Zen so Claude can use it?\n\nZen is open on profile \u201c{name}\u201d without remote control. "
            "It will quit and reopen. "
            + ("Your tabs will be restored." if MAC else "Tabs you opened in the last few seconds may not come back.")
        )
        if not (confirm_relaunch and confirm_relaunch(question)):
            raise ZenError(
                f"Zen profile '{name}' is open without remote control, probably because Zen was restarted "
                "outside zenpilot (after an update, or from the Dock), and the user didn't agree to reopen it. "
                f"Ask them to quit Zen ({quit_keys()}) and retry, or to run `zenpilot launch`."
            )
        quit_zen(pid, path)
    if restart and port_open(port):
        raise ZenError(f"Port {port} belongs to a Zen on another profile. Quit that one ({quit_keys()}) and retry.")
    cmd = command()
    if not cmd:
        raise ZenError(not_installed())
    _start(cmd, name, port, front)
    deadline = time.monotonic() + timeout
    while not port_open(port):
        if time.monotonic() > deadline:
            raise ZenError(
                f"Started Zen on profile '{name}', but nothing is listening on port {port} after {timeout:g}s. "
                "Check that Zen started, or run `zenpilot doctor`."
            )
        time.sleep(0.25)
    return True


def version() -> str | None:
    if not MAC:
        cmd = command()
        try:
            out = subprocess.run([*cmd, "--version"], capture_output=True, text=True, timeout=10).stdout if cmd else ""
        except (OSError, subprocess.SubprocessError):
            return None
        return out.split()[-1] if out.split() else None  # "Mozilla Zen 1.23.4b"
    try:
        with (ZEN_APP / "Contents/Info.plist").open("rb") as f:
            return plistlib.load(f).get("CFBundleShortVersionString")
    except (OSError, plistlib.InvalidFileException):
        return None
