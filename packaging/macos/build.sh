#!/bin/sh
# The per-user macOS .pkg of the zenpilot helper, with Python bundled (design §9). No admin password:
# it installs to ~/Library/Application Support/zenpilot. Output: packaging/macos/out/zenpilot-helper-<version>.pkg
#
#   packaging/macos/build.sh
#
# Optional, read from the environment:
#   DEVELOPER_ID_APP        "Developer ID Application: Name (TEAMID)": signs the bundled binaries and the launcher app
#   DEVELOPER_ID_INSTALLER  "Developer ID Installer: Name (TEAMID)": signs the .pkg
#   NOTARY_PROFILE          a `xcrun notarytool store-credentials` profile: notarizes and staples the signed .pkg
#   ZENPILOT_XPI            the AMO-signed extension, preinstalled by the "clean zenpilot profile" choice
#   PYTHON_VERSION          the python-build-standalone version to bundle (default 3.14)
set -eu
cd "$(dirname "$0")/../.."
HERE=packaging/macos
OUT=$HERE/out
STAGE=$OUT/stage/zenpilot
APP="$STAGE/Zen with zenpilot.app"
ID=dev.codesaif.zenpilot.helper
VERSION=$(sed -n 's/^version = "\(.*\)"$/\1/p' pyproject.toml | head -n 1)
PYVER=${PYTHON_VERSION:-3.14}
rm -rf "$OUT" && mkdir -p "$STAGE"

# A relocatable python-build-standalone CPython, the same builds uv uses. uv's install dir is a symlink:
# copy the real files (-L), and refuse to go on unless the copy is a plain folder inside the stage, so
# nothing below (the strip step especially) can reach the source interpreter.
PY=$(uv python find --managed-python "$PYVER")
cp -RL "$(dirname "$(dirname "$PY")")/" "$STAGE/python"
if [ -L "$STAGE/python" ] || [ ! -d "$STAGE/python/lib" ]; then echo "stage python is not a real copy" >&2; exit 1; fi
case "$(cd "$STAGE/python" && pwd -P)" in "$(pwd -P)/$STAGE/python") ;; *) echo "stage escapes the repo" >&2; exit 1;; esac
if [ -n "$(find "$STAGE/python" -type l | head -n 1)" ]; then echo "stage python still has symlinks" >&2; exit 1; fi
uv pip install --quiet --python "$STAGE/python/bin/python3" --break-system-packages ".[chat,claude-code]"
LIB="$STAGE/python/lib/python$PYVER"
# The Agent SDK ships its own copy of Claude Code; the claude-code provider runs the user's (it has their login).
rm -rf "$LIB/site-packages/claude_agent_sdk/_bundled"
rm -rf "$LIB/test" "$LIB/idlelib" "$LIB/tkinter" "$LIB/turtledemo" "$STAGE/python/lib/tcl"* "$STAGE/python/lib/tk"* \
       "$STAGE/python/lib/itcl"* "$STAGE/python/lib/thread"* "$STAGE/python/include" "$STAGE/python/share"
find "$STAGE/python" -name __pycache__ -type d -prune -exec rm -rf {} +

# Launchers that find the bundle from their own path, with no other commands (a Dock-launched Zen has a
# thin PATH). zenpilot passes its own path on as argv[0], so `zenpilot setup` finds zenpilot-host beside it.
mkdir -p "$STAGE/bin"
cat > "$STAGE/bin/zenpilot" <<'EOF'
#!/bin/sh
case $0 in /*) self=$0 ;; *) self=$PWD/$0 ;; esac
here=${self%/bin/*}
exec "$here/python/bin/python3" -I -c 'import sys; from zenpilot.cli import main; sys.argv[0:2] = sys.argv[1:2]; main()' "$self" "$@"
EOF
cat > "$STAGE/bin/zenpilot-host" <<'EOF'
#!/bin/sh
case $0 in /*) self=$0 ;; *) self=$PWD/$0 ;; esac
exec "${self%/bin/*}/python/bin/python3" -I -c 'from zenpilot.host import main; main()' "$@"
EOF
chmod 755 "$STAGE/bin/zenpilot" "$STAGE/bin/zenpilot-host"

if [ -n "${ZENPILOT_XPI:-}" ]; then
  mkdir -p "$STAGE/extension" && cp "$ZENPILOT_XPI" "$STAGE/extension/zenpilot.xpi"
else
  echo "· ZENPILOT_XPI not set: the clean-profile choice will point to addons.mozilla.org instead"
fi

# "Zen with zenpilot": starts Zen with remote control on the sidebar chat's port. Offered as a Dock icon.
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
cat > "$APP/Contents/MacOS/zen-with-zenpilot" <<'EOF'
#!/bin/sh
log="$HOME/Library/Logs/zenpilot.log"
"$HOME/Library/Application Support/zenpilot/bin/zenpilot" launch --chat >>"$log" 2>&1 || \
  /usr/bin/osascript -e 'display alert "zenpilot couldn’t start Zen" message "Details are in ~/Library/Logs/zenpilot.log."'
EOF
chmod 755 "$APP/Contents/MacOS/zen-with-zenpilot"
cat > "$APP/Contents/Info.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleIdentifier</key><string>dev.codesaif.zenpilot.launcher</string>
  <key>CFBundleName</key><string>Zen with zenpilot</string>
  <key>CFBundleExecutable</key><string>zen-with-zenpilot</string>
  <key>CFBundleIconFile</key><string>AppIcon</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>$VERSION</string>
  <key>LSUIElement</key><true/>
</dict></plist>
EOF
# The icon, from the logo: Quick Look renders the SVG, iconutil packs the sizes. Skipped if either fails.
ICONS=$OUT/AppIcon.iconset
mkdir -p "$ICONS"
if qlmanage -t -s 1024 -o "$OUT" src/zenpilot/logo.svg >/dev/null 2>&1 && [ -f "$OUT/logo.svg.png" ]; then
  for s in 16 32 128 256 512; do
    sips -z $s $s "$OUT/logo.svg.png" --out "$ICONS/icon_${s}x${s}.png" >/dev/null
    sips -z $((s * 2)) $((s * 2)) "$OUT/logo.svg.png" --out "$ICONS/icon_${s}x${s}@2x.png" >/dev/null
  done
  iconutil -c icns "$ICONS" -o "$APP/Contents/Resources/AppIcon.icns" || echo "· no app icon (iconutil failed)"
else
  echo "· no app icon (couldn't render the logo)"
fi

# Signing: every Mach-O file in the bundle, with the hardened runtime, then the app.
if [ -n "${DEVELOPER_ID_APP:-}" ]; then
  export DEVELOPER_ID_APP ENTITLEMENTS="$HERE/entitlements.plist"
  find "$STAGE/python" -type f \( -name '*.so' -o -name '*.dylib' -o -perm -u+x \) -exec sh -c '
    for f; do
      file -b "$f" | grep -q Mach-O || continue
      codesign --force --options runtime --timestamp --entitlements "$ENTITLEMENTS" --sign "$DEVELOPER_ID_APP" "$f"
    done' _ {} +
  codesign --force --options runtime --timestamp --sign "$DEVELOPER_ID_APP" "$APP"
  echo "✓ signed the bundle with $DEVELOPER_ID_APP"
else
  echo "· DEVELOPER_ID_APP not set: binaries unsigned (Gatekeeper blocks a downloaded copy)"
fi

du -sh "$STAGE" | sed 's/^/bundle size: /'

pkgbuild --quiet --root "$OUT/stage" --identifier "$ID" --version "$VERSION" \
  --install-location "Library/Application Support" --scripts "$HERE/scripts" "$OUT/helper.pkg"
pkgbuild --quiet --nopayload --identifier "$ID.dock" --version "$VERSION" --scripts "$HERE/dock" "$OUT/dock.pkg"
pkgbuild --quiet --nopayload --identifier "$ID.profile" --version "$VERSION" --scripts "$HERE/profile" "$OUT/profile.pkg"
sed "s/@ID@/$ID/g; s/@VERSION@/$VERSION/g" "$HERE/distribution.xml" > "$OUT/distribution.xml"
PKG=$OUT/zenpilot-helper-$VERSION.pkg
if [ -n "${DEVELOPER_ID_INSTALLER:-}" ]; then
  productbuild --quiet --distribution "$OUT/distribution.xml" --package-path "$OUT" --sign "$DEVELOPER_ID_INSTALLER" "$PKG"
  echo "✓ signed the .pkg with $DEVELOPER_ID_INSTALLER"
else
  productbuild --quiet --distribution "$OUT/distribution.xml" --package-path "$OUT" "$PKG"
  echo "· DEVELOPER_ID_INSTALLER not set: the .pkg is unsigned"
fi
if [ -n "${NOTARY_PROFILE:-}" ] && [ -n "${DEVELOPER_ID_INSTALLER:-}" ]; then
  xcrun notarytool submit "$PKG" --keychain-profile "$NOTARY_PROFILE" --wait
  xcrun stapler staple "$PKG"
  echo "✓ notarized and stapled"
else
  echo "· NOTARY_PROFILE (and a signed .pkg) not set: not notarized"
fi
ls -lh "$PKG" | awk '{print "pkg: " $NF " (" $5 ")"}'
