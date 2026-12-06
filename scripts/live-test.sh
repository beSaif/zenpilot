#!/bin/sh
# Integration tests on a throwaway Zen: the `zenpilot` profile on port 9333, never the browser you use.
# Usage: scripts/live-test.sh [checkout] [pytest args]
# ZENPILOT_TEST_PROFILE and ZENPILOT_TEST_PORT pick another profile and port, so checkouts can run side by side.
set -eu

checkout=$(dirname "$0")/..
if [ $# -gt 0 ] && [ -f "$1/pyproject.toml" ]; then
    checkout=$1
    shift
fi
cd "$checkout"

exec uv run --locked python - "$@" <<'EOF'
import os
import subprocess
import sys

from zenpilot import zen

PORT = int(os.environ.get("ZENPILOT_TEST_PORT", "9333"))
NAME = os.environ.get("ZENPILOT_TEST_PROFILE", zen.DEFAULT_PROFILE)
# The tests change prefs and browse in the profile, so never in one you use: only zenpilot's own,
# and test profiles named zp-test..., which this makes the first time.
profile = zen.profile_path(NAME)
if profile and NAME != zen.DEFAULT_PROFILE and not NAME.startswith("zp-test"):
    sys.exit(f"'{NAME}' is an existing Zen profile. Name a new one, like zp-test-1, and it's created for you.")
profile = profile or zen.create_profile(NAME)
if zen.port_open(PORT) and not zen.holder(profile):
    sys.exit(
        f"Something other than the {NAME} profile is listening on port {PORT}. "
        "Stop it and retry, or pick another ZENPILOT_TEST_PORT."
    )
# Prepared the way `zenpilot setup` does it.
zen.ensure_prefs(profile, [zen.SAFE_PREF, zen.WELCOME_PREF, zen.DIALOG_PREF, *zen.BACKGROUND_PREFS, zen.UPLOAD_PREF])

# A Zen that was already up stays up; only the one started here is closed.
started = zen.launch(NAME, PORT, prefs=[zen.UPLOAD_PREF])
try:
    env = {**os.environ, "ZENPILOT_TEST_PORT": str(PORT), "ZENPILOT_TEST_PROFILE": NAME}
    code = subprocess.call([sys.executable, "-m", "pytest", "-m", "integration", *sys.argv[1:]], env=env)
finally:
    if started and (pid := zen.holder(profile)):
        zen.quit_zen(pid, profile)
sys.exit(code)
EOF
