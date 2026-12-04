"""Finding, preparing and launching Zen profiles (macOS, Linux and Windows)."""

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
WINDOWS = sys.platform == "win32"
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
    if WINDOWS:
        return Path(os.environ.get("APPDATA") or home / "AppData/Roaming") / "zen"
    config = Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config")
    flatpak = home / ".var/app" / FLATPAK_ID
    candidates = [home / ".zen", config / "zen", flatpak / ".zen", flatpak / "config/zen"]
    return next((d for d in candidates if (d / "profiles.ini").exists()), candidates[0])


ZEN_DIR = _data_dir()
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)  # no console flashing up on Windows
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

_PREF_RE = re.compile(r'^\s*user_pref\(\s*"([^"]+)"\s*,\s*(.+?)\s*\)\s*;', re.M)
_PREF_LINE = re.compile(r'^\s*user_pref\(\s*"([^"]+)"\s*,\s*(.+?)\s*\)\s*;\s*$')
# zenpilot's prefs sit between these lines in user.js, so reruns update them and uninstall finds them.
BLOCK_BEGIN = "// zenpilot begin"
BLOCK_END = "// zenpilot end"
# Every pref zenpilot has written, to recognise the unmarked "// zenpilot" blocks older versions appended.
OWN_PREFS = {SAFE_PREF[0], WELCOME_PREF[0], UPLOAD_PREF[0], DIALOG_PREF[0]}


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
    if WINDOWS:
        if override := os.environ.get("ZENPILOT_ZEN"):  # zen.exe of a portable install, say
            return [override] if Path(override).is_file() else shlex.split(override, posix=False)
        exe = _windows_zen()
        return [str(exe)] if exe else None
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


def _windows_zen() -> Path | None:
    """zen.exe from the registry, where its installer records it, else the usual install folders."""
    import winreg

    for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(root, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\zen.exe") as key:
                exe = Path(winreg.QueryValue(key, None).strip('"'))
        except OSError:
            continue
        if exe.is_file():
            return exe
    candidates = [
        Path(os.environ.get("ProgramFiles") or r"C:\Program Files", "Zen Browser", "zen.exe"),
        Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData/Local", "Programs", "Zen Browser", "zen.exe"),
        Path.home() / "scoop/apps/zen-browser/current/zen.exe",
    ]
    return next((c for c in candidates if c.is_file()), None)


def not_installed() -> str:
    if MAC:
        return f"Zen isn't installed at {ZEN_APP}. Get it from https://zen-browser.app"
    if WINDOWS:
        return "Can't find Zen. Install it from https://zen-browser.app, or set ZENPILOT_ZEN to the path of zen.exe."
    return "Can't find Zen. Install it from https://zen-browser.app, or set ZENPILOT_ZEN to the command that starts it."


def installed_at() -> str:
    cmd = command()
    if not cmd:
        return ""
    return str(ZEN_APP) if MAC else subprocess.list2cmdline(cmd) if WINDOWS else shlex.join(cmd)


def quit_keys() -> str:
    return "Cmd+Q" if MAC else "Ctrl+Shift+Q" if WINDOWS else "Ctrl+Q"


def _profiles() -> dict[str, Path]:
    ini = configparser.ConfigParser(interpolation=None)
    ini.read(ZEN_DIR / "profiles.ini", encoding="utf-8")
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


def describe(name: str) -> str:
    """A hint for telling profiles apart, since most are named like 'Default (release)'."""
    path = profile_path(name)
    if not path or not (path / "prefs.js").exists():
        return "never used"
    used = time.localtime((path / "prefs.js").stat().st_mtime)
    # Not %-d, which Windows' strftime rejects.
    notes = ["open now" if holder(path) else f"last used {time.strftime('%b', used)} {used.tm_mday}, {used.tm_year}"]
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
    lines = ini.read_text(encoding="utf-8").splitlines(keepends=True)
    heads = [(i, m[1]) for i, line in enumerate(lines) if (m := re.match(r"\s*\[([^\]]+)\]\s*$", line))]
    parsed, installs = configparser.ConfigParser(interpolation=None), configparser.ConfigParser(interpolation=None)
    try:
        parsed.read_string("".join(lines))
        installs.read(ZEN_DIR / "installs.ini", encoding="utf-8")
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
    tmp.write_text("".join(out), encoding="utf-8")
    tmp.replace(ini)
    if path.exists():
        shutil.rmtree(path)
    return path


def prefs(profile: Path, file: str = "user.js") -> dict[str, str]:
    try:
        return dict(_PREF_RE.findall((profile / file).read_text(encoding="utf-8")))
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
    (profile / "user.js").write_text("".join(rest[:at] + block + rest[at:]), encoding="utf-8", newline="")
    return changed


def remove_prefs(profile: Path) -> dict[str, str]:
    """Take zenpilot's blocks out of user.js, keeping the rest. Returns the prefs they set."""
    lines, spans, own = _user_js(profile)
    if not spans:
        return {}
    rest = "".join(_without(lines, spans, keep_first=False)[0])
    if rest.strip():
        (profile / "user.js").write_text(rest, encoding="utf-8", newline="")
    else:  # only zenpilot ever wrote to it
        (profile / "user.js").unlink()
    return own


def is_safe(profile: Path) -> bool:
    return prefs(profile).get(SAFE_PREF[0]) == SAFE_PREF[1]


def port_open(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0


# The executable names a Zen (or a Firefox) has, to check a pid is Zen's before quitting it.
_BROWSER_NAME = re.compile(r"(zen|firefox)(?![a-z])")


def _is_browser(command: str) -> bool:
    name = re.split(r"[\\/]", command.strip())[-1]  # a path's last part, with / or \ as on Windows
    return bool(_BROWSER_NAME.match(name.lower()))


def holder(profile: Path) -> int | None:
    """Pid of the Zen that has the profile open, if any."""
    if WINDOWS:
        # parent.lock stays on disk after Zen quits; only a process holding it open means it's in use.
        lock = profile / "parent.lock"
        if not lock.exists():
            return None
        from .winproc import file_holders

        pids = file_holders(lock)
        return pids[0] if pids else None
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
    elif WINDOWS:
        from .winproc import image

        if not _is_browser(image(pid) or ""):  # a reused pid, or not ours to read
            raise ZenError(f"Zen is open on this profile, but zenpilot can't stop it. Quit it ({quit_keys()}).")
        # Without /F, taskkill asks Zen's windows to close, as clicking their X does, so it saves its session.
        r = subprocess.run(["taskkill", "/PID", str(pid)], capture_output=True, creationflags=_NO_WINDOW)
        if r.returncode and holder(profile):
            raise ZenError(f"Couldn't ask Zen to quit. Quit it ({quit_keys()}) and retry.")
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


def _start(cmd: list[str], name: str, port: int) -> None:
    args = ["-P", name, "--remote-debugging-port", str(port)]
    if MAC:
        subprocess.run(["open", "-na", str(ZEN_APP), "--args", *args], check=True)
    elif WINDOWS:
        # A new process even when Zen already runs on another profile, which would otherwise open a window
        # of its own and drop --remote-debugging-port. Detached from zenpilot's stdio (the MCP pipe), and
        # out of the MCP client's job where it allows that, so Zen keeps running when Claude exits.
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
        for extra in (subprocess.CREATE_BREAKAWAY_FROM_JOB, 0):
            try:
                subprocess.Popen(
                    [*cmd, "--new-instance", *args],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=flags | extra,
                    close_fds=True,
                )
                return
            except PermissionError:  # the job doesn't allow breaking away
                continue
        raise ZenError(f"Couldn't start {cmd[0]}.")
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
) -> bool:
    """Start Zen on profile `name` with remote debugging.

    If the profile is already open without it, Zen is quit and reopened when
    confirm_relaunch(question) agrees. Returns False if something already listens on the port.
    """
    if port_open(port):
        return False
    path = resolve(name)
    # Before Zen reads user.js, or remote debugging weakens it.
    ensure_prefs(path, [SAFE_PREF, DIALOG_PREF, *(prefs or [])])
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
    cmd = command()
    if not cmd:
        raise ZenError(not_installed())
    _start(cmd, name, port)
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
    if WINDOWS:  # zen.exe --version prints nothing to a console; its install folder says
        cmd = command()
        ini = configparser.ConfigParser(interpolation=None)
        try:
            ini.read(Path(cmd[0]).parent / "application.ini", encoding="utf-8") if cmd else None
            return ini.get("App", "Version", fallback=None)
        except (OSError, configparser.Error):
            return None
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
