# Sidebar helper: native host and installers

The sidebar extension talks to zenpilot through Firefox native messaging. Zen starts
`zenpilot-host` (from the manifest `zenpilot.json` in Mozilla's NativeMessagingHosts folder), and the
host relays between the extension and the chat engine's unix socket. Wire format: the sidebar
protocol in the design docs. The pieces:

- `src/zenpilot/host.py`: framing, 1 MB chunks, the relay, starting the engine detached
  (`python -m zenpilot chat-engine`, its own session, stdio to /dev/null), profile detection
  (ancestor processes up to Zen, then its `.parentlock` or `lock`), manifest writing.
- `src/zenpilot/enginesock.py`: socket path (with the short fallback under `$TMPDIR`), folder checks,
  token and lock. The engine binds through the same functions.
- `src/zenpilot/keychain.py`: keys, read only by the host. macOS keychain through `/usr/bin/security`;
  Linux `secret-tool`, or a 0600 file. `ZENPILOT_KEYCHAIN` points it at a keychain file for tests.
- `src/zenpilot/fake_engine.py`: `zenpilot chat-engine --fake`, a stand-in engine for testing the
  host and the extension. The host starts it instead of the real one when `ZENPILOT_FAKE_ENGINE=1`.
- `src/zenpilot/updater.py`: the .pkg's self-update. Off until `TEAM_ID` is set to the Developer ID team.

`zenpilot sidebar register` writes the manifest (`zenpilot setup` does it too, except for uvx
installs, which have no stable path). `zenpilot doctor` has a Sidebar section.

## Checking it in a real Zen

```sh
uv run python scripts/host-e2e.py
```

It starts the `zp-test-host` profile on port 9414, registers a test-only host name with its own
config, state and keychain file, installs a minimal extension with the sidebar's id, and checks the
hello round trip, the detected profile, that the engine outlives the host, and that a second
connection reuses it. It removes the test manifest, stops the engine and quits that Zen at the end.

## Building the installers

```sh
packaging/macos/build.sh        # per-user .pkg in packaging/macos/out/
packaging/linux/install.sh      # uv tool install + host registration + launcher, for this user
```

The .pkg installs to `~/Library/Application Support/zenpilot` without an admin password, registers the
host, and puts "Zen with zenpilot" (`zenpilot launch --chat`) in `~/Applications`. Its optional choices
add that launcher to the Dock and make a clean `zenpilot` profile with the extension
(`ZENPILOT_XPI` at build time) and the sidebar on the right. Signing and notarization run only when
`DEVELOPER_ID_APP`, `DEVELOPER_ID_INSTALLER` and `NOTARY_PROFILE` are set; build.sh says what it skipped.

uv's Python folders are symlinks. build.sh copies with `cp -RL` and stops if the copy isn't a plain
folder inside the repo, so the strip step can't delete from the real interpreter.
