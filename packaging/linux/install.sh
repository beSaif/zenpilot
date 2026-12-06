#!/bin/sh
# The zenpilot sidebar helper on Linux, for this user only: the same pieces as the macOS .pkg (design §9).
#
#   packaging/linux/install.sh [--clean-profile] [--source <path or version spec>]
#
# Installs zenpilot with `uv tool install` (a stable path in uv's bin folder), registers the native host
# in ~/.mozilla/native-messaging-hosts for Zen, and adds a "Zen with zenpilot" launcher that starts Zen
# with remote control on the sidebar's port. --clean-profile also prepares a separate 'zenpilot' profile.
# Run it again to update.
set -eu
SOURCE="zenpilot[chat,claude-code]"  # the sidebar engine needs the chat extras; a --source should name them too
CLEAN=0
while [ $# -gt 0 ]; do
  case $1 in
    --clean-profile) CLEAN=1 ;;
    --source) SOURCE=$2; shift ;;
    *) echo "usage: $0 [--clean-profile] [--source <path or version spec>]" >&2; exit 2 ;;
  esac
  shift
done
UV=$(command -v uv || true)
if [ -z "$UV" ]; then
  echo "zenpilot needs uv. Install it (https://docs.astral.sh/uv/getting-started/installation/), then run this again." >&2
  exit 1
fi

"$UV" tool install --force --quiet "$SOURCE"
BIN="$("$UV" tool dir --bin)/zenpilot"
"$BIN" --version
"$BIN" sidebar register

APPS=${XDG_DATA_HOME:-$HOME/.local/share}/applications
ICON=$(ls "$("$UV" tool dir)"/zenpilot/lib/python*/site-packages/zenpilot/logo.svg 2>/dev/null | head -n 1 || true)
mkdir -p "$APPS"
cat > "$APPS/zen-with-zenpilot.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=Zen with zenpilot
Comment=Start Zen with remote control on, for the zenpilot sidebar
Exec="$BIN" launch --chat
Icon=${ICON:-web-browser}
Terminal=false
Categories=Network;WebBrowser;
EOF
echo "✓ Added “Zen with zenpilot” to your applications ($APPS/zen-with-zenpilot.desktop)"

if [ "$CLEAN" = 1 ]; then
  "$BIN" sidebar clean-profile
fi
echo "Next: add the zenpilot extension in Zen: https://addons.mozilla.org/firefox/addon/zenpilot/"
