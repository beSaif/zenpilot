"""The .pkg helper updating itself (design §9): download, check the signature's team ID, install over itself.

Off until zenpilot has an Apple Developer ID: with TEAM_ID unset, update() refuses. An unsigned
package is never installed, whatever the feed says.
"""

import json
import re
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

from . import zen

TEAM_ID: str | None = None  # the Developer ID team, e.g. "AB12CD34EF"; set once the user has one
FEED = "https://zenpilot.codesaif.dev/helper/latest.json"  # {"version": "0.12.0", "url": "https://.../x.pkg"}
BUNDLE = Path.home() / "Library/Application Support/zenpilot"


class UpdateError(Exception):
    pass


def _installed_from_pkg() -> bool:
    return Path(sys.prefix).resolve().is_relative_to(BUNDLE.resolve())


def _newer(a: str, b: str) -> bool:
    def parts(v: str) -> list[int]:
        return [int(n) for n in re.findall(r"\d+", v)[:3]]

    return parts(a) > parts(b)


def check_signature(pkg: Path, team: str) -> None:
    """Raise UpdateError unless pkg is signed by a Developer ID Installer of team and notarized."""
    r = subprocess.run(["/usr/sbin/pkgutil", "--check-signature", str(pkg)], capture_output=True, text=True)
    if r.returncode or "signed by a developer certificate issued by Apple" not in r.stdout:
        raise UpdateError("the download isn't signed with a Developer ID")
    first = next((line for line in r.stdout.splitlines() if re.match(r"\s*1\.", line)), "")
    if not re.search(rf"Developer ID Installer: .*\({re.escape(team)}\)\s*$", first):
        raise UpdateError("the download is signed by someone else")
    r = subprocess.run(
        ["/usr/sbin/spctl", "--assess", "-vv", "--type", "install", str(pkg)], capture_output=True, text=True
    )
    if r.returncode or "Notarized Developer ID" not in r.stderr + r.stdout:
        raise UpdateError("the download isn't notarized by Apple")


def update(team: str | None = None, feed: str = FEED) -> str | None:
    """Install a newer helper if there is one. Returns the version installed, or None if up to date."""
    from importlib.metadata import version

    team = team or TEAM_ID
    if not zen.MAC:
        raise UpdateError("Update the helper by running packaging/linux/install.sh again.")
    if not team:
        raise UpdateError("Self-update isn't available yet: this helper isn't signed. Download the new .pkg instead.")
    if not _installed_from_pkg():
        raise UpdateError("This zenpilot wasn't installed from the .pkg; update it the way you installed it.")
    try:
        with urllib.request.urlopen(feed, timeout=20) as r:
            latest = json.load(r)
        new, url = str(latest["version"]), str(latest["url"])
    except (OSError, ValueError, KeyError) as e:
        raise UpdateError(f"Couldn't check for updates: {e}") from None
    if not url.startswith("https://"):
        raise UpdateError("The update feed gave a link that isn't https")
    if not _newer(new, version("zenpilot")):
        return None
    with tempfile.TemporaryDirectory() as tmp:
        pkg = Path(tmp) / "zenpilot-helper.pkg"
        try:
            with urllib.request.urlopen(url, timeout=120) as r, pkg.open("wb") as f:
                while block := r.read(1 << 20):
                    f.write(block)
        except OSError as e:
            raise UpdateError(f"Couldn't download the update: {e}") from None
        check_signature(pkg, team)
        r = subprocess.run(
            ["/usr/sbin/installer", "-pkg", str(pkg), "-target", "CurrentUserHomeDirectory"],
            capture_output=True,
            text=True,
        )
        if r.returncode:
            raise UpdateError(f"The installer failed: {(r.stderr or r.stdout).strip()}")
    return new
