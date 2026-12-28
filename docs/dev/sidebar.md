# The sidebar: run, test, build

How the pieces fit is in `docs/design/sidebar-chat.md`; the wire format in `docs/design/protocol.md`.
The host and installer have their own page: [sidebar-host.md](sidebar-host.md). The extension: `extension/README.md`.

```
extension (AMO) ─native messaging─▶ zenpilot host ─unix socket─▶ zenpilot chat-engine ─BiDi─▶ Zen
```

## Run a task from a terminal

`zenpilot chat` runs the sidebar's agent loop with the effect gate on, against the Zen your config names
(MCP's profile and port), with no extension or host. Developers only.

```sh
ANTHROPIC_API_KEY=... uv run zenpilot chat "Open example.com and tell me its heading"
uv run zenpilot chat --provider claude-code "..."                 # your Claude plan, through `claude`
OPENAI_API_KEY=... uv run zenpilot chat --provider openai --base-url https://openrouter.ai/api/v1 --model ... "..."
```

Approval cards become y/n prompts (`--yes` / `--no` answer them all). Point it at a test Zen with
`ZENPILOT_CONFIG` as in [live-testing.md](live-testing.md).

## Show me mode

The composer's "Show me" switch sends `mode: "guide"`: the model gets read tools plus `guide` (no click or
type) and shows each step on the page with `src/zenpilot/guide.js` (ghost cursor, spotlight, bubble), which
waits for the user to do it and reports back over the `zenpilot-guide` channel. The steps a task taught are
the chat's lesson (`engine/lesson.py`): "Show me again" and "Practice" replay it without a model, finding each
control again by role and name, and hand over to the model if one is gone; "Save how-to" writes Markdown with
a screenshot per step to `~/Downloads/zenpilot how-tos/`. MCP clients get the `guide` tool too.

A control that is out of reach (tiny, invisible, or off the page's left or top, like Gmail's real filter
checkboxes) is shown by what stands in for it: its label, a visible copy, or the small box beside its name.
A click that changes the control counts as doing it. The engine numbers the steps from the lesson so far, so
a retried step keeps its number; what the model writes between steps is dropped. Pause hides the step until
Resume; Stop takes it off the page and interrupts the model at once; New chat stops a running task.

```sh
ANTHROPIC_API_KEY=... uv run zenpilot chat --guide "How do I add a measure?"   # you do the steps in Zen
```

## When a task didn't work

"Didn't work?" under a reply saves `~/.local/state/zenpilot/reports/*_flagged_<chat>.md`: the user's
note, the chat with each step (and a failed step's error), and the chat's rows from the audit log,
which carry `"chat": "<id>"` for calls the sidebar made. `zenpilot log --errors` shows all failures.

## Providers

- `anthropic`: the Anthropic API, `claude-sonnet-5-5` by default, `claude-opus-5-5` in settings.
- `openai`: any OpenAI-compatible `base_url` (OpenAI, OpenRouter, LM Studio, Ollama). OpenRouter's key
  is stored as `openai`.
- `claude-code`: the user's Claude plan through their own logged-in `claude` (Claude Agent SDK). No key,
  no dollar cost; the sidebar shows "On your Claude plan". Claude Code runs the loop; zenpilot's tools are
  in-process MCP tools, so the gate, approvals, caps and Stop still apply. Check Anthropic's terms before
  offering this to other people.

## Tests

| What | Command |
|---|---|
| Unit | `uv run pytest -q -m "not integration"` |
| Live (gate, handover, MCP path) | `ZENPILOT_TEST_PROFILE=zp-test-int ZENPILOT_TEST_PORT=9420 scripts/live-test.sh .` |
| Bench: the Phase 0e tasks on the chat loop | `ANTHROPIC_API_KEY=... scripts/bench-chat.sh` then `scripts/bench-chat.sh --report` |
| Bench without a model | `scripts/bench-chat.sh --scripted` |
| Whole chain: extension → host → engine → model → Zen | `uv run python scripts/sidebar-e2e.py` (Sonnet on your API key; `--provider claude-code` is slower) |
| Host round trip with a stand-in engine | `uv run python scripts/host-e2e.py` |
| Sidebar screens against the fake engine | `uv run python extension/dev/shoot.py OUT_DIR` |
| Show me overlay, no model (cursor, bubble, every action) | `uv run python extension/dev/guide-play.py OUT_DIR` |
| Show me on a real model, a scripted user doing the steps | `uv run python scripts/guide-e2e.py` (`--live`: public sites; `--film DIR`) |

All of them use `zp-test-*` profiles on test ports, their own config, state and keychain file, and a
test-only native host name, so they never touch the browser you use or your real settings.
`sidebar-e2e.py` runs two Zens (sidebar in one, engine working in the other), because the script and
the engine can't share one Zen's BiDi session.

The key can come from the keychain instead of your shell history:
`ANTHROPIC_API_KEY="$(security find-generic-password -s zenpilot -a anthropic -w)" scripts/bench-chat.sh`.

## Build

- Extension: `uv run python scripts/build_extension.py --lint` writes `dist/zenpilot-extension-<version>.zip`
  (no `dev/`). Upload it to AMO by hand: unlisted for the beta, listed for launch.
- macOS helper: `packaging/macos/build.sh` writes `packaging/macos/out/zenpilot-helper-<version>.pkg`
  (arm64, per user, no admin). Unsigned unless these are set:

  ```sh
  DEVELOPER_ID_APP="Developer ID Application: <name> (<team id>)" \
  DEVELOPER_ID_INSTALLER="Developer ID Installer: <name> (<team id>)" \
  NOTARY_PROFILE=zenpilot-notary \
  packaging/macos/build.sh
  ```

  The self-updater stays off until `updater.TEAM_ID` is set to the team ID and a feed is published at
  `https://zenpilot.codesaif.dev/helper/latest.json`.
- Linux: `packaging/linux/install.sh` (uv tool install with the chat extras, host registration,
  "Zen with zenpilot" desktop entry).

Versions: `scripts/bump.sh X.Y.Z` also bumps `extension/manifest.json`.
