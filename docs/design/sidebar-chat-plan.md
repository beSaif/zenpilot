# Sidebar chat: build plan

Builds the design in [sidebar-chat.md](sidebar-chat.md) (draft 4). The order puts every unproven
assumption first, and each phase ships something usable on its own.

## Phase 0: spikes (answer the open questions before building)

Status 2026-12-06 (details in [phase0-results.md](phase0-results.md)): 0a pass; 0b pass with a design change
(fail-then-replay); 0c no restart-free path yet, fallback stands; 0d pass unsigned (signing waits
for the Developer ID); 0e done: Sonnet 5.5 matched Opus 5.5 at about half the time and cost, so default to Sonnet; 0f researched, live test pending.

Each spike is a throwaway prototype with a yes/no outcome. If a spike fails, the design section it
names changes before Phase 1 starts.

| # | Question | Pass looks like | If it fails |
|---|----------|-----------------|-------------|
| 0a | Do Zen's `sidebar_action` and native messaging work end to end (macOS + Linux)? | Sidebar sends `hello`; host relays; reply shows | Use a pinned extension page instead of the sidebar (§5) |
| 0b | Firefox BiDi intercepts: can we hold a request for minutes, read bodies, and fail it if the session ends? | Held POST, then approved/failed on cue | Cards show typed fields only; shorter holds (§6) |
| 0c | Can a pref turn on remote control without the launch flag? | Port listening after a Dock launch | Launcher + pre-task restart, as decided (§7) |
| 0d | Per-user .pkg with bundled Python and a signed host, notarized | Installs without admin; Gatekeeper is happy | PyInstaller or a different bundler (§9) |
| 0e | Agent loop on 10 real tasks (the 3 demos + 7 everyday ones): Opus 5.5 at low effort vs Sonnet 5.5 | Success rate, cost and time per task in a table | Picks the default model (§8) |
| 0f | OpenRouter OAuth (PKCE) from an extension page | Key returned without copy-paste | Paste-a-key only (§8) |

## Build status (2026-12-06, evening)

Phases 1-5 are built in this worktree (uncommitted; developer notes in `docs/dev/sidebar.md`).
- Phase 1: exit check passed (two-process live test; full MCP live suite 70/70).
- Phase 2: exit check passed. Bench on Sonnet 5.5, gate on: 8/10 raw, the two misses a checker bug
  (wiki, right answer) and the apply task that needs a person; avg 28 s and $0.05 a task; only real
  sends drew approval cards. Providers: Anthropic, OpenAI-compatible, and the user's Claude plan
  (`claude-code`, owner's request).
- Phase 3: whole chain passes `scripts/sidebar-e2e.py` on both Sonnet 5.5 and the Claude plan. Exit
  check (a week of daily use) is the owner's.
- Phase 4: .pkg built and signed (Developer ID, team THGBZFL626), not notarized; AMO zip lints clean;
  listing, privacy page, reviewer notes drafted. Waiting on: go-ahead to notarize, an AMO account.
- Phase 5: beta plan and launch posts drafted (`docs/amo/beta.md`).
- Owner decisions: Sonnet 5.5 default; tagline "Your AI copilot for Zen"; the chat always works in the
  sidebar's own window (no separate zenpilot window); `identity` permission kept; Dock choice on.

## Phase 1: handover and engine groundwork (shipped as a normal zenpilot release)

Users of Claude Desktop and Claude Code benefit immediately: no more 2-minute waits, and Stop
reaches every zenpilot process.

- Shared `control.json` (Stop/Pause global), per-port holder record and queue, release only
  between tasks, 1 s polling, a short no-reconnect window, an old-peer message.
- `server.py` refactors: timeouts become functions, an `Asker` interface in front of `dialogs`,
  `_finish` callable per task, tool-schema export from `all_tools()` + `_hidden()`.
- Tests: two zenpilot processes on a test Zen (live-test script), covering handover, Stop across
  processes and the queue order.

## Phase 2: chat engine and agent loop (testable in a terminal before any extension)

- `zenpilot chat-engine` (detached, flock, `[chat]` config, idle exit) and a dev-only
  `zenpilot chat "task"` for testing in a terminal.
- Manual agent loop: Anthropic SDK provider plus an OpenAI-compatible provider, prompt caching,
  clearing old tool results, step and spend caps, live cost events.
- Effect gate in `_answer` / `_guard_stops`: intercept held for the whole task, form submits,
  same-site posts after agent actions, typed-text matches, cross-site navigations that carry a
  query, approval per endpoint, held requests failed rather than continued.
- Encrypted chat storage, 7-day retention.
- Exit check: the Phase 0e tasks run from the terminal with the gate on and acceptable approval noise.

## Phase 3: native host and extension (developer install)

- `zenpilot-host`: relay, token, socket-directory checks, keychain owner, profile detection by
  walking ancestor processes, starting the engine detached.
- Extension: background script owns the port; the sidebar has chat, steps, Stop/Pause/Take over,
  approval cards, cost, settings, the first-run profile choice and the install guide.
- Protocol with version ranges; 1 MB chunking.
- `zenpilot setup` registers the host and loads the extension as a temporary add-on;
  `zenpilot doctor` gains its new checks.
- Exit check: you use it daily for a week on your own profile.

## Phase 4: packaging and store

- Per-user signed, notarized .pkg; "Zen with zenpilot" launcher; signed self-updater; Linux
  install script.
- AMO: listing (chat first; macOS/Linux only; needs the helper; providers charge for use), data
  declaration, privacy policy on the site, reviewer notes with a capped key and a screencast.
- Site and README: a sidebar section and a new demo GIF recorded from the sidebar.

## Phase 5: beta, then launch

- Private beta: 10–20 people on a signed, unlisted .xpi plus the .pkg. Ask them where they got
  stuck in the 9 first-run steps. The extension has no telemetry, because collecting it would
  need a declaration and consent.
- Fix the biggest drop-off, then list publicly on AMO and run the launch posts (tracker in
  `~/.claude/launch/zenpilot.json`).

## Decisions only you can make

1. **Default model.** Spike 0e recommends Claude Sonnet 5.5 (same success, about half the time
   and cost), with Opus 5.5 one click away. Confirm.
2. **Apple Developer ID** ($99/year). Needed for the signed .pkg and host, so it gates Phase 4.
3. **Default to the user's own profile.** This acts in their logged-in browser with remote control
   on. Decided 2026-12-06: the chat always works in the window the sidebar is in. A separate
   "clean window" sent the work to another window, which made no sense to the owner; it is gone.
4. **Positioning.** The sidebar runs on any provider, so it is no longer "Claude for Zen". The
   name stays zenpilot; the tagline changes.
