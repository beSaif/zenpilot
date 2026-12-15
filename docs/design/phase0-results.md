# Phase 0 spike results (2026-12-06)

Spikes for [the sidebar chat design](sidebar-chat.md). The throwaway spike code was deleted once
the real sidebar, helper and installer replaced it; this page keeps the results.
They ran on Zen 1.25.1b on macOS, in throwaway profiles (`zp-test-sidebar` on port 9401,
`zp-test-intercept` on 9402). The browser the user browses with was never touched.

| # | Question | Result |
|---|----------|--------|
| 0a | Sidebar + native messaging in Zen | **Yes** |
| 0b | Hold requests over BiDi | **Yes, except that a request still held when the session ends is sent** |
| 0c | Remote control without the launch flag | **Not yet. Firefox code for it exists but nothing calls it** |
| 0d | Per-user .pkg with bundled Python | **Yes, unsigned. Signing needs an Apple Developer ID** |
| 0e | Default model (Opus 5.5 vs Sonnet 5.5) | **Equal success; Sonnet ~2x faster and ~2.3x cheaper** |
| 0f | OpenRouter OAuth (PKCE) from an extension | Documented; extension redirect untested |

## 0a: sidebar and native messaging

`run.py` registers a native host, starts a test Zen, installs the extension temporarily with
BiDi `webExtension.install`, then uninstalls it.

- Zen reads Mozilla's manifest directory (`~/Library/Application Support/Mozilla/NativeMessagingHosts/`).
- The host is spawned directly by Zen's main process. argv is `[path, manifest path, extension id]`.
- The sidebar (`open_at_install`) opened and loaded. Its message reached the host through the
  background script's port.
- Profile detection works. `lsof` on the parent Zen pid finds `<profile>/.parentlock`, which is
  the right profile.
- The host runs in **Zen's process group** (pgid = Zen's pid). When the extension went away, Zen
  closed stdin and the host ended. A child started with `start_new_session=True` survived. So
  the engine must be started detached, as the design says.
- PATH was inherited from the shell that launched Zen. That is a full PATH here; a Dock launch
  will give less. Use absolute paths everywhere.
- **Seen in Zen (user screenshot):** `sidebar_action` renders as a native panel, about 280 px
  wide, between Zen's tab list and the page, with Zen's own header ("zenpilot spike ⌄") and
  close button. The same page also works as a normal tab (818 px).
- `sidebarAction.open()` without a user gesture is refused ("may only be called from a user
  input handler"). `open_at_install` did open it once. After that, the user opens it with a
  click: a toolbar button, or a keyboard shortcut via `commands`. The extension can't pop it
  open when a task needs attention, so attention requests go through the badge or a
  notification instead.
- **Which side** follows Firefox's `sidebar.position_start` pref (true = left, the default). An
  extension can't set it. Users switch with the sidebar header's ⌄ menu ("Move Sidebar to
  Right"). Setting the pref to `false` in the test profile put the mockup on the right (the
  user's preference). Product: the first-run screen should tell users they can move it to the
  right, and the installer could offer to set the pref, in the clean zenpilot profile only.
- Extension pages (`moz-extension://`) can't be activated or screenshotted over BiDi without
  `MOZ_REMOTE_ALLOW_SYSTEM_ACCESS=1`. That doesn't matter for the product (the engine never
  drives its own UI), but UI tests need that variable or a human.

## 0b: request intercepts

A local server records which POSTs actually arrive. The intercept is scoped with
`network.addIntercept {contexts: [tab]}`.

| Check | Result |
|---|---|
| Other tab's POST | passed untouched |
| Hold a fetch POST 150 s | held; server saw nothing |
| Request body while held (`network.addDataCollector {dataTypes:["request"]}` + `network.getData`) | readable, full JSON |
| `continueRequest` after the hold | arrived; page got 200 |
| `failRequest` | never arrived; page got `NetworkError` |
| Native form submit | intercepted as a navigation (POST /form) |
| **Held request when the session ends** | **sent anyway** |

**Design change:** the effect gate must not leave a request held while the user decides. A
crash, kill or handover would send it. So the gate uses **fail, then replay**:

1. Fail the request immediately, so nothing is ever left held.
2. Show the card.
3. On approval, redo the agent's action with a one-time pass for that endpoint.

The cost is that a site may briefly show its own "network error" before the replay. Readable
bodies also mean the card can show the real payload, and the typed-text check can match bodies.

## 0c: remote control without a restart

Zen's `omni.ja` contains Firefox's work in progress for this:

- `RemoteAgent.startAtRuntime()` and `Marionette.startAtRuntime()`, gated by
  `remote.experimental.dynamicstart.enabled` (default false).
- `RemoteControlServers.start()` (`moz-src/browser/components/remotecontrol/`), written for
  Mozilla's `firefox-devtools-mcp`.
- An "Allow remote control?" connection prompt, and a banner ("Remote control has been turned on
  for this browser session").

Nothing in Zen 1.25.1b calls `RemoteControlServers.start()`: there is no menu or button, and
extensions can't reach it. So there is no restart-free path today, and the design's fallback stands:

- the "Zen with zenpilot" launcher;
- a restart offered before a task, not during one.

Watch Firefox releases. When a user-facing switch ships, the restart goes away, and the prompt
and banner give users an obvious "remote control is on" signal for free.

## 0d: per-user installer

- **Bundle:** python-build-standalone CPython 3.14 plus zenpilot and its dependencies, with
  unused parts stripped. 125 MB on disk; **47 MB as a .pkg**.
- **Relocatable:** a copy run from another folder with `PATH=/usr/bin:/bin` used its own
  interpreter and packages.
- **Per-user install, no admin:** the `.pkg` has
  `<domains enable_currentUserHome="true" enable_localSystem="false"/>`.
  `installer -target CurrentUserHomeDirectory` installed it to
  `~/Library/Application Support/zenpilot` with no password, and `zenpilot --version` ran. The
  test install and its receipt were removed afterwards.
- **Launcher:** the entry point is `zenpilot.cli:main`. `python -m zenpilot.cli` does nothing,
  and the console script `python/bin/zenpilot` has an absolute shebang, so it isn't
  relocatable. The launcher calls `main()` directly.
- `pkgbuild` printed `write: Permission denied` five times, but the package installed and ran.
  Most likely the sandbox this ran in; recheck on a normal shell.
- **Not done (needs an Apple Developer ID):**
  - signing the helper, the bundled `.so`/dylibs (hardened runtime) and the `.pkg`;
  - notarization.

  Without signing, a downloaded `.pkg` is blocked by Gatekeeper on double-click. The
  command-line install above skips that check.
- **Lesson:** uv's Python install directories are symlinks. The first build copied the link and
  its cleanup deleted folders from the real interpreter (since restored with
  `uv python install --reinstall 3.14.7`). The script now copies with `cp -RL` and refuses to run
  unless the stage is a real directory inside the repo.

## 0e: Opus 5.5 vs Sonnet 5.5

Ran through Claude Code (`claude -p`) on the user's own subscription (`apiKeySource: none`), with only
zenpilot attached, in profile `zp-test-bench`. 10 tasks, 1 run each per model. Costs are Claude
Code's API-equivalent figures, not money spent.

| | Opus 5.5 | Sonnet 5.5 |
|---|---|---|
| Passed (after review) | 10/10* | 10/10* |
| Avg time per task | 51 s | 26 s |
| Avg cost per task (API-equivalent) | $0.25 | $0.11 |
| Avg tool calls | 17.2 | 16.5 |
| Most expensive task | IKEA cart, $0.85 | IKEA cart, $0.26 |

Raw checker score was 6/10 Opus and 7/10 Sonnet. Every gap was a checker bug, confirmed by
reading each run's answer and tool trail:

- wiki: both answered 440,935 (31 Dec 2025); the checker timed out loading the page.
- upload and Opus's httpbin: they succeeded, then closed the tab as zenpilot's instructions say;
  the checker only looked at open tabs.
- \*apply: both filled the Greenhouse form, attached the CV, didn't submit, and flagged fields the
  CV doesn't cover (LinkedIn). The "80% of required fields" rule counted optional demographic
  questions too. Counted as a pass, but this one needs a person to judge. Sonnet also reported
  that "the dropdowns showed no value after I picked them" on Greenhouse's React-select fields.
  That may be a zenpilot bug (`select` on custom comboboxes) and is worth a look in Phase 1.

**Recommendation: Sonnet 5.5 as the sidebar default**, Opus one click away. Same success on these
tasks at half the time and less than half the cost. Caveats:

- one run per task;
- Claude Code's agent loop, not the sidebar's own;
- easy-to-medium tasks.

Rerun on the sidebar's loop in Phase 2, with repeats and fixed checkers. That includes reading
the answer when the tab was closed; a closed tab isn't a failure.

## 0f: OpenRouter OAuth (research only)

Documented at openrouter.ai/docs/use-cases/oauth-pkce:

- Auth URL: `https://openrouter.ai/auth?callback_url=…&code_challenge=…&code_challenge_method=S256`.
- Exchange: `POST https://openrouter.ai/api/v1/auth/keys` with
  `{code, code_verifier, code_challenge_method}` returns `{key}`. Codes expire after 10 minutes.
- Callback rules as documented: https for hosted apps, localhost on any port, no registration step.
- `limit` prefills a dollar cap on the key, but the user can change it.

Untested:

- whether an extension redirect (`identity.getRedirectURL()`) is accepted;
- CORS on the exchange from an extension page.

Needs one live sign-in. The key should go to the host or keychain, not extension storage
(OpenRouter advises against browser storage, and the design already keeps keys out of the extension).

## Left on the machine for later spikes

- ~~`zenpilot_spike.json` native host manifest~~ (removed 2026-12-06).
- Zen profiles `zp-test-sidebar` and `zp-test-intercept`. Remove in Zen's `about:profiles`.
