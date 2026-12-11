"""Provider keys and the chat-storage key. The native host is the only process that reads them.

macOS: the login keychain through /usr/bin/security (service "zenpilot"). Linux: the Secret Service
through secret-tool when it's installed, else a 0600 file in STATE_DIR, with a warning.
Secrets never go on a command line, where other processes could read them.
"""

import json
import os
import secrets
import shutil
import subprocess
import sys

from . import safety

SERVICE = "zenpilot"
PROVIDERS = ("anthropic", "openai")
STORAGE = "storage"
SECURITY = "/usr/bin/security"
# A keychain file instead of the login keychain (macOS), so test runs never touch the user's keys.
KEYCHAIN: str | None = os.environ.get("ZENPILOT_KEYCHAIN") or None
MAC = sys.platform == "darwin"


class KeychainError(Exception):
    pass


def _secret_tool() -> str | None:
    for path in ("/usr/bin/secret-tool", "/usr/local/bin/secret-tool"):
        if os.access(path, os.X_OK):
            return path
    return shutil.which("secret-tool")


def _file():
    return safety.STATE_DIR / "keys.json"


def _read_file() -> dict:
    try:
        return json.loads(_file().read_text())
    except (OSError, ValueError):
        return {}


def _write_file(data: dict) -> None:
    print(f"zenpilot: no secret-tool, so keys are kept in {_file()} (only you can read it)", file=sys.stderr)
    _file().parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(_file(), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(data, f)
    os.chmod(_file(), 0o600)


def _run(cmd: list[str], stdin: str | None = None) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(cmd, input=stdin, capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError) as e:
        raise KeychainError(f"{cmd[0]} failed: {e}") from None


def _keychain() -> list[str]:
    return [KEYCHAIN] if KEYCHAIN else []


def _kc_arg() -> str:
    return f' "{KEYCHAIN}"' if KEYCHAIN else ""


def get(account: str) -> str | None:
    if MAC:
        r = _run([SECURITY, "find-generic-password", "-s", SERVICE, "-a", account, "-w", *_keychain()])
        return (r.stdout.rstrip("\n") or None) if r.returncode == 0 else None
    if tool := _secret_tool():
        r = _run([tool, "lookup", "service", SERVICE, "account", account])
        return (r.stdout.rstrip("\n") or None) if r.returncode == 0 else None
    return _read_file().get(account)


def put(account: str, value: str | None) -> None:
    """Store value under account, or delete it when value is None."""
    if value is not None and (not value.isprintable() or '"' in value or "\\" in value or not value.strip()):
        raise KeychainError("that key has characters keys don't have")
    if MAC:
        if value is None:
            r = _run([SECURITY, "delete-generic-password", "-s", SERVICE, "-a", account, *_keychain()])
            if r.returncode not in (0, 44):  # 44: no such item
                raise KeychainError(r.stderr.strip() or "couldn't delete the key")
            return
        # `security -i` reads the command from stdin, so the key stays off the command line.
        cmd = f'add-generic-password -U -s {SERVICE} -a {account} -l "zenpilot {account}" -w "{value}"{_kc_arg()}\n'
        r = _run([SECURITY, "-i"], stdin=cmd)
        if r.returncode or "error" in r.stderr.lower():
            raise KeychainError(r.stderr.strip() or "couldn't save the key")
        return
    if tool := _secret_tool():
        if value is None:
            _run([tool, "clear", "service", SERVICE, "account", account])
            return
        r = _run([tool, "store", f"--label=zenpilot {account}", "service", SERVICE, "account", account], stdin=value)
        if r.returncode:
            raise KeychainError(r.stderr.strip() or "secret-tool couldn't save the key")
        return
    data = _read_file()
    if value is None:
        data.pop(account, None)
    else:
        data[account] = value
    _write_file(data)


def storage_key() -> str:
    """The chat-storage key, created on first use."""
    if key := get(STORAGE):
        return key
    key = secrets.token_hex(32)
    put(STORAGE, key)
    return key


def keys_message() -> dict:
    """The `keys` message the host sends the engine after auth."""
    return {"type": "keys", **{p: get(p) for p in PROVIDERS}, "storage": storage_key()}
