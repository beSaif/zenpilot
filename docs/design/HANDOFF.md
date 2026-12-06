# Handoff: build the zenpilot sidebar, end to end

**Goal:** ship the finished product described in [sidebar-chat.md](sidebar-chat.md) (draft 5),
following [sidebar-chat-plan.md](sidebar-chat-plan.md). Someone installs the extension from
addons.mozilla.org, installs the helper with the signed .pkg, opens the sidebar in Zen, types a
task, and watches zenpilot do it. Claude Desktop and Claude Code keep working unchanged.

Phase 0 (spikes) is done; results are in [../../spikes/RESULTS.md](../../spikes/RESULTS.md).
Phases 1–5 are built (2026-12-06); status and what's left is under "Build status" in the plan.

## Where things are

- Worktree `/Users/saif/Work/zenpilot-phase0`, branch `beSaif/sidebar-phase0` (from `main`).
  Nothing is committed yet.
- `docs/design/sidebar-chat.md`: architecture, reviewed in 3 critic rounds, then updated by the spikes.
- `docs/design/sidebar-chat-plan.md`: phases, exit checks, owner decisions.
- `spikes/`:
  - `0a-native` (extension + native host round trip);
  - `0b-intercept` (BiDi request holds);
  - `0d-pkg` (per-user .pkg build);
  - `0e-bench` (Opus vs Sonnet harness via `claude -p`);
  - `mockup/` (clickable sidebar UI, the visual target for Phase 3);
  - `RESULTS.md`.
- The main checkout (`/Users/saif/Work/zenpilot`, branch `beSaif/site-github-stats`) has an
  unrelated uncommitted `site/index.html` change and stale copies of the design docs. Don't touch it.

## Facts the spikes established (don't re-derive)

- Zen reads native messaging manifests from `~/Library/Application Support/Mozilla/NativeMessagingHosts/`.
- The host runs in Zen's process group. Start the engine detached (`start_new_session`).
- `sidebar_action` renders as a native panel, about 280 px. It opens only on a user gesture (or
  `open_at_install`). The side follows `sidebar.position_start`. The user wants it on the **right**.
- BiDi request holds work for minutes and bodies are readable (`network.addDataCollector`
  `dataTypes:["request"]`), but **a request still held when the session ends is sent**. So the
  effect gate is fail-then-replay.
- No restart-free remote control yet. Firefox's `RemoteControlServers.start()` exists but nothing
  calls it. Use the launcher plus a restart offered before the task.
- The per-user .pkg with python-build-standalone works: 47 MB, no admin. Launcher calls
  `zenpilot.cli:main` directly.
- Default model: **Claude Sonnet 5.5** (same success as Opus 5.5 at about half the time and cost).
  Opus is an option in settings.
- Possible bug: `select` on React-select comboboxes (Greenhouse) may leave the value blank.

## Rules

- Before touching a live Zen, read `docs/dev/live-testing.md`. Use only `zp-test-*` profiles on
  test ports. **Never port 9222 or the `Default (release)` profile.** Those are the user's own browser.
- uv's Python install dirs are symlinks. Never copy or delete through them (`cp -RL`, check paths).
- Before releasing, read `docs/dev/releasing.md`. For PRs, use the `pr` skill. Commit as beSaif.
- Commit and push only when asked. Don't publish to AMO or notarize without the user.

## Blocked on the user (ask early, build around them)

1. Apple Developer ID ($99/yr): signing and notarizing the .pkg and host (Phase 4).
2. addons.mozilla.org account: listing and signing the extension (Phase 4; unlisted signing for
   the beta sooner).
3. OpenRouter account, for the live PKCE test (spike 0f, about 10 minutes).
4. Confirmations:
   - Sonnet 5.5 as the default model;
   - defaulting to the user's own profile (with consent);
   - new tagline/positioning, since the sidebar works with any provider.

## Suggested parallel work

These phases split cleanly across worktrees and agents:

- **Phase 1** (handover + shared Stop, in `browser.py` / `server.py`). This is the base for the engine.
- **Extension UI**: turn `spikes/mockup` into the real sidebar against the protocol in design §11.
  It can start right away with a fake engine.
- **Native host + installer**: from `spikes/0a-native` and `spikes/0d-pkg`.
- **Phase 2 engine**: the agent loop on the Anthropic SDK (Sonnet 5.5 default) plus an
  OpenAI-compatible provider, and the effect gate. Depends on Phase 1's `server.py` refactors.
- **AMO / site prep**: listing copy, privacy policy, reviewer notes.

Each part has an exit check in the plan. Integrate in order: Phase 1, then engine, then
host, then extension.
