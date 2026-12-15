# Sidebar chat: architecture (draft 5)

Status: design, reviewed in three rounds by two critics (technical feasibility; security, AMO
review and first run). Nothing here is built. "Review log" at the end lists what each round changed.

## Goal

Someone browsing in Zen opens a sidebar, types "fill this application from my CV", and watches
zenpilot do it, without opening Claude Desktop, Claude Code or a terminal. Everything zenpilot does
today keeps working, and Claude Desktop / Claude Code keep their current path and config.

Non-goals (v1): hosted backend or accounts, Chrome, Windows, Flatpak Zen, moving page automation
into the extension, using a Claude subscription through Claude Code.

## Shape

```
 Zen, chat profile (by default the profile the user browses in)
 ┌──────────────────────────────────────────────┐
 │ zenpilot extension                           │
 │   background script: owns the native port    │
 │   sidebar: chat, steps, approvals, settings  │
 └───────────────┬──────────────────────────────┘
                 │ native messaging (stdio, ≤1 MB per message)
         ┌───────▼────────┐
         │ zenpilot-host  │ signed binary; relay; only reader of the keychain
         └───────┬────────┘
                 │ unix socket (0700 dir) + token
 ┌───────────────▼─────────────────────────────┐
 │ chat engine (detached, long-lived)          │
 │   agent loop ── HTTPS ──▶ model provider    │──┐
 │   today's tools + Browser, in-process       │  │ WebDriver BiDi: one session
 └─────────────────────────────────────────────┘  ├─ per Zen, handed over between
 Claude Desktop / Claude Code                     │  peers through STATE_DIR
   └── zenpilot (MCP stdio, unchanged) ───────────┘
```

**No shared engine.** The chat engine is one more zenpilot process, a peer of the MCP processes,
as Claude Desktop's and Claude Code's zenpilots are peers today. Per-call state in `server.py`
(default tab, change baselines, env-based config, report, tool-list tracking) stays per process.
Two things become shared through `STATE_DIR`: who holds Zen, and the user's Stop/Pause/Take over.

## 1. Shared control state

Today Stop and Pause live in the holder's memory (`browser.stopped/paused`), so a peer taking over
after a Stop would never see it.

- `STATE_DIR/control.json` (atomic writes, as `save_state` does today): `stopped`, `paused`,
  `taken_over_by {pid, kind, until_task_end}`, plus a format version.
- The badge handler writes it; every process reads it in `Browser.session()` before acting, on a
  1 s timer while it holds Zen, and inside `hold_while_paused`, so a sidebar Stop or Take over
  reaches Claude Code mid-task, not at its next call. Each process keeps its own "told" flag so
  every client hears STOPPED once.
- Stop and Pause are global (the user means "zenpilot, stop"). Holder, queue and take-over are
  **per port** (`holder-{port}.json`, `queue-{port}/`), like the tab state (`tabs-{port}`), so a
  chat in one Zen never blocks Claude Code driving another.
- A take-over by the chat lasts until that chat task ends; other peers' actions fail with
  "The user is using zenpilot in the sidebar" until then.

## 2. Session handover

- `STATE_DIR/holder-{port}.json`: pid, kind (chat / Claude Desktop / Claude Code), profile, port, since.
  Stale records (dead pid) are ignored.
- A process that can't get the session adds itself to `STATE_DIR/queue-{port}/` (pid-named, served in
  order, dead pids skipped) and waits up to 10 s.
- The holder releases **only when it has no task**: the chat engine has no turn running and no
  pending approval, question or pause; an MCP process has been idle ≥ 30 s. After releasing it
  doesn't reconnect for 3 s, so the queue head gets in.
- Otherwise the requester gets an error naming the holder ("Claude Code is using Zen"). In the
  sidebar that's a **Take over** button (shared control state above): the holder finishes its
  current call, releases, and its client is told the user took over.
- Never release while an approval holds a request (section 6).
- Handover costs debugging state: `close()` clears console and network logs, `_new_session` drops
  routes, downloads and baselines. Accepted, because release now happens only between tasks. Tab
  ids survive (saved in `close()`, reloaded in `_new_session`).
- Peers from before this change don't read the queue: they still release after 120 s idle. A new
  peer facing an old holder says "Update zenpilot for Claude Code to hand over faster".

## 3. Chat engine (`zenpilot chat-engine`)

- Started by the host if not running, **detached** (new session, stdio to `/dev/null`): Firefox
  kills the host's process group when the port closes, and a killed engine would leave Zen's BiDi
  session open until Zen restarts. One per user (flock). Exits after 30 min with no sidebar and no
  task, ending its session cleanly.
- **Own config section** `[chat]` with `profile` and `port`, so the sidebar never changes the
  profile or port Claude Code uses. If `[chat] profile` is the same profile MCP drives, the chat
  uses MCP's port (one Zen listens on one port; two ports would make each side restart Zen). A
  different profile gets its own port (default 9223).
- Reuses `server.py` in-process. Tool wrappers take keyword arguments and set their ContextVars
  per call, so they work without an MCP session. Changes needed:
  - Timeouts frozen at import (`STEPS_SECONDS`, `PAUSE_WAIT_SECONDS`, messages built from them)
    become functions of a per-process setting; chat has no 60 s limit.
  - `Asker`: `dialogs.ask` is called in a worker thread; the engine installs an asker that reaches
    the sidebar through `anyio.from_thread`, falling back to the OS popup.
  - `_finish` runs at the end of each chat task, and its texts stop saying "Claude" when another
    provider runs.
  - Tool schemas from `mcp.all_tools()` filtered by `_hidden()` (no `list_changed` in-process).
  - Screenshots (MCP `Image`) are converted per provider.
- Version: host and engine exchange versions; a newer host restarts an idle engine and refuses
  with a message during a task. `STATE_DIR` files carry format versions.

## 4. Native host (`zenpilot-host`)

- Small signed binary, installed by the .pkg (or by `zenpilot setup`, refusing `uvx`-only installs,
  which have no stable path). Manifest in Mozilla's directories, which Zen reads
  (`~/Library/Application Support/Mozilla/NativeMessagingHosts/`, `~/.mozilla/native-messaging-hosts/`),
  absolute `path`, `allowed_extensions` = the extension's fixed ID.
- Relays between stdio and the engine socket with a token from a 0600 file. Socket dir is 0700; if
  a custom `ZENPILOT_STATE` makes the path too long for a unix socket (~104 bytes on macOS), it
  falls back to a short per-user dir, created with `mkdir` at 0700; before binding, the host and
  engine check it is owned by the user and not a symlink, and refuse otherwise. Threat model: same-user processes are trusted, as they
  already are for the profile and config.
- **Keys:** only the signed host reads the keychain (provider key, chat-storage key) and passes
  them to the engine over the socket; the engine keeps them in memory only.
- **Which browser and profile:** walk ancestors from the host (past shims) to a browser process
  (`_is_browser`), then find its profile by reversing `holder()` over `profile_names()` (lock file
  `.parentlock` on macOS, `lock` symlink on Linux). Cross-check with the pid holding the port.

## 5. Extension

- Firefox MV3, permissions `nativeMessaging` and `storage`. Host access is optional (2026-12-11, reversing
  the earlier "no content scripts or host permissions"): a floating glass panel drawn into pages needs
  `scripting` and `<all_urls>`, asked for at runtime from the sidebar, never at install. The docked
  sidebar stays the surface everywhere the panel can't go (about: pages, AMO, the PDF viewer).
  Prototype: `extension/float.js`.
- Background script owns the native port. Sidebar: streamed chat, live steps, Stop / Pause / Resume
  / Take over, approval cards, live cost, settings (provider, model, "don't save chats").
- Useful without the helper: what it does, a screencast, install guide.
- Zen's handling of `sidebar_action` (its own sidebar, compact mode): prototype first.

## 6. Safety

Unchanged: allowlist, read-only, upload dirs, mocking gate, audit log, untrusted-content marking.

**Effect gate** (on for chat; available to MCP sessions through a config option):
- Built into the existing intercept handling (`_answer`, `_guard_stops`), not a second intercept,
  because `_answer` continues unknown requests immediately. Today's intercept lives only inside
  `_settle` (the action plus ~0.4 s), too short for a single-page app's POST 0.3–1 s after a click;
  so in chat the intercept stays on the chat's tabs for the whole task and `_answer` decides per
  request. Never the user's other tabs.
- Holds: form-submit navigations; same-site non-GET requests within ~2 s of an agent click, Enter
  or submit; any request whose URL or body (where readable) contains text the agent typed in this
  chat, which also catches GET leaks. Known analytics endpoints and `sendBeacon` without typed text
  pass.
- **Read-data leaks:** an injected page can ask the agent to open
  `other-site/search?q=<something it read>`. Agent `navigate` / `new_tab` to a different site than
  the current tab, with a query or fragment, needs approval unless the user's own message named
  that URL.
- **Fail, then replay** (spike 0b): Zen sends any request still held when the BiDi session ends,
  so a crash, kill or handover during an approval would send it. The gate therefore fails a
  matching request immediately, shows the card, and on approval redoes the agent's action with a
  one-time pass for that endpoint. Nothing is ever left held. A site may briefly show its own
  network error before the replay.
- The card shows destination origin + path and the payload (request bodies are readable through
  `network.addDataCollector` + `network.getData`, spike 0b), falling back to the agent's record of
  what it typed. Approval covers that same endpoint for this chat, not the whole site.
- Task scope: each chat starts scoped to the sites named or open; acting elsewhere asks (existing
  allowlist prompt, shown in the sidebar).
- Sidebar closed mid-task: the task continues, questions go to the OS popup, unanswered ones pause
  the task. Several windows: questions go to the most recently focused sidebar.
- Chats stored encrypted, kept 7 days, "don't save" toggle.

## 7. Profiles and remote control

- People install from AMO into the profile they browse in, so by default `[chat] profile` is that
  profile, detected by the host. First run explains: zenpilot will act in this logged-in profile;
  Zen must run with remote control (some sites treat that as automation); Zen restarts once.
  The chat always works in the window the sidebar is in. A "clean zenpilot window" (a separate
  profile) was built and removed on 2026-12-06: it sent the work to another window.
- Remote control needs Zen started with `--remote-debugging-port` (spike 0c: Firefox's runtime
  start, `RemoteControlServers.start()`, exists in Zen 1.25 but nothing calls it yet; watch for it), so a normal Dock launch, a link opened from another app or a
  Spotlight launch comes up without it. Decided fallback, if no pref exists: The installer adds a **"Zen with zenpilot"** launcher
  and offers it as the Dock icon; when the sidebar connects and the port is closed, it offers the
  restart before the task, not in the middle, and remembers "restart without asking" if the
  user ticks it. If prototype users still hit repeated restarts, that is the signal to revisit.

## 8. Providers, model and cost

- Claude via the Anthropic API (Anthropic Python SDK); OpenAI-compatible endpoints (OpenAI,
  OpenRouter, LM Studio, Ollama marked "advanced: small local models often fail long tasks").
- Key entry in the sidebar; OpenRouter OAuth (PKCE) as the no-copy-paste option (to verify).
- Per-task spend cap and step cap, live cost, prompt caching on tools + system prompt, old tool
  results cleared.
- Default model: decided from measured cost and success per task in the prototype (candidates:
  `claude-opus-5-5` at low effort, `claude-sonnet-5-5`). Owner's call.

## 9. Install and first run (macOS, about 9 steps)

1. AMO: Add (permission prompt). 2. Sidebar opens → download the **per-user, signed, notarized .pkg**
(Python bundled, all `.so`/dylibs signed with hardened runtime; no admin password). 3. Run it.
4. Sidebar detects the helper. 5. Profile choice. 6. Restart through "Zen with zenpilot"; sidebar
reopens. 7. Provider: OAuth or paste key. 8. First task; site permission in the sidebar.
9. First approval card.

- The bundle updates itself: the host downloads, checks the signature's team ID, swaps. The
  sidebar's "Update helper" triggers it. `doctor` warns when a .pkg install and a uv install both run.
- Linux: install script with the same pieces. `uv tool install` stays for developers/MCP users;
  `zenpilot setup` offers the AMO link; `doctor` checks host, engine, extension, profile, port.

## 10. AMO submission

- `data_collection_permissions` (`strict_min_version` 140): website content, browsing activity,
  personal and financial info typed into forms, and authentication info (the API key passes to the
  native app; category name to verify).
- Listing leads with the chat; says macOS and Linux only, needs the free helper app, AI providers
  charge for use; privacy policy on zenpilot.codesaif.dev names each provider.
- Reviewer notes: helper install steps, a capped test key, a screencast for reviewers on Windows.
- No remote code; source submitted if bundled.

## 11. Protocol

JSON; `hello` exchanges version ranges, highest common wins.
- extension → engine: `hello`, `chat.send`, `chat.stop`, `chat.pause`, `chat.resume`, `takeover`,
  `answer`, `approve`, `settings.get/set`, `key.set`, `chats.list/delete`, `helper.update`.
- engine → extension: `hello`, `text.delta`, `step`, `question`, `approval`, `cost`, `turn.end`,
  `state {paused, stopped, holder}`, `error`.

## Open questions

Answered by Phase 0 (see [phase0-results.md](phase0-results.md)): native messaging and sidebar work in Zen; request
bodies are readable and holds last minutes (but not past session end, hence fail-then-replay); no
restart-free remote control yet; a per-user .pkg with python-build-standalone works (47 MB).

Still open: 1. how the sidebar looks in Zen (needs eyes); 2. OpenRouter's acceptance of an
extension redirect (needs a live sign-in) and the AMO "authentication info" category; 3. signing
and notarization (needs an Apple Developer ID); 4. default model (spike 0e).

## Review log

- **Round 1:** dropped the shared engine and MCP bridge (per-process state made sharing unsafe);
  host starts the engine detached; background script owns the port; native messaging directory
  resolved; sidebar profile = chat profile with consent; effect gate instead of button names;
  signed .pkg instead of uv; key entry in the sidebar; Claude Code bridge dropped; AMO data
  declaration and disclosures; version ranges; encrypted chats; sidebar-closed and multi-window
  behaviour; 1 MB limit.
- **Round 2:** Stop/Pause/Take over moved to shared control state; handover only between tasks,
  with a holder record and queue, never during an approval; effect gate folded into `_answer`,
  scoped to guarded contexts, narrowed to form submits / same-site posts after agent actions /
  typed-text matches, approvals per endpoint, held requests failed not continued; `[chat]` profile
  and port separate from MCP config; remote control needs the launch flag, so a launcher and a
  pre-task restart; `server.py` reuse gaps listed (frozen timeouts, threaded asker, per-task
  `_finish`, schemas, screenshots); lock file names fixed; host is the only keychain reader;
  per-user .pkg with self-update; AMO platform note, autoDisableScopes, auth-info category.
- **Round 3:** same profile shares MCP's port; holder, queue and take-over keyed by port (Stop stays
  global); holders poll shared control state on a 1 s timer and while paused; effect-gate intercept
  stays on for the whole chat task; cross-site navigations carrying a query need approval (read-data
  leaks); socket fallback dir checked for owner and symlinks; remote-control fallback decided.
  Both critics found no remaining blocking issues beyond these.
- **Phase 0 spikes:** effect gate switched to fail-then-replay after 0b showed held requests are
  sent when the session ends; request bodies confirmed readable; runtime remote-control start
  found in Firefox code but not wired up (0c); packaging confirmed with python-build-standalone
  in a per-user .pkg (0d); host confirmed to run in Zen's process group (0a).
