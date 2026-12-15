# Live testing

Run the integration tests with:

```sh
scripts/live-test.sh [checkout] [pytest args]   # e.g. scripts/live-test.sh ../pr20 -k read_console
```

It starts the `zp-test-live` profile on port 9333, runs the tests from `checkout`, and closes that Zen again. Pass a worktree as `checkout` to test a PR's code.

To test several checkouts side by side, give each its own profile and port:

```sh
ZENPILOT_TEST_PROFILE=zp-test-1 ZENPILOT_TEST_PORT=9401 scripts/live-test.sh ../pr20
ZENPILOT_TEST_PROFILE=zp-test-2 ZENPILOT_TEST_PORT=9402 scripts/live-test.sh ../pr21
```

A profile that doesn't exist yet is created and given zenpilot's prefs, as `zenpilot setup` would. Only profiles named `zp-test...` are used, and never port 9222, so the tests never run in a profile you browse with. Runs at the same time need different profiles and ports: Zen opens a profile only once, and only one client can drive a Zen at a time. Remove test profiles you're done with in Zen's `about:profiles`.

A bare `uv run pytest` skips the live tests: they run only when `ZENPILOT_TEST_PORT` names a port other than 9222, which live-test.sh sets.

## Ad-hoc scripts

Point a script at its own config and state, so it can't touch your allowlist, audit log or tab ids:

```sh
export ZENPILOT_CONFIG=$(mktemp -d)/config.toml ZENPILOT_STATE=$(mktemp -d)
printf 'port = 9333\nprofile = "zenpilot"\nprompts = false\n' > "$ZENPILOT_CONFIG"
uv run zenpilot launch
```

Test settings don't reach Claude's own registrations, which belong to the whole computer: `zenpilot doctor` still shows the real Claude Code and Claude Desktop entries, and `zenpilot uninstall` leaves them alone while `ZENPILOT_CONFIG` or `ZENPILOT_STATE` is set.

- Wrap the work in `try`/`finally: await b.close()`. A BiDi session left open, or a process killed with SIGKILL, makes Zen refuse new sessions until it restarts.
- Close one Zen with `zen.quit_zen(pid, profile)`, taking the pid from `zen.holder(profile)`. Other Zen instances keep running.

## Zen behaviour worth knowing

- Every BiDi session gets new context ids and sharedIds, so tabs are matched back by URL and refs by role and name.
- Tabs restore lazily: BiDi only sees a restored tab once it has been opened.
- Zen keeps a window when its last tab closes, so the "getTabBrowser(...) is null" no-window error can't be reproduced over BiDi.
- `Browser.screenshot` hides the in-page badge. Call `browsingContext.captureScreenshot` directly to see it.
- BiDi screenshots don't show Zen's rounded corners.

## Unit tests

Fake `zen.subprocess.run`, `port_open` and `holder`, or `launch()` runs the real Zen.
