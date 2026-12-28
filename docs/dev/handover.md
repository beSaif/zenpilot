# Handover between zenpilot processes

Each MCP client (Claude Desktop, each Claude Code session) starts its own zenpilot, and the
sidebar's chat engine is one more. Firefox allows one BiDi session per Zen, so they take turns.
They coordinate through files in `STATE_DIR` (`~/.local/state/zenpilot`, or `ZENPILOT_STATE`).
The code is in `src/zenpilot/handover.py`; `Browser.connect`, `Browser._watch` and
`Browser._let_go` use it.

## Files

Every file carries `"v": 1`. A file with another format is ignored.

| File | Contents | Written by |
|---|---|---|
| `control.json` | `stopped`, `paused`, `at` (when either changed), `taken_over_by {pid, kind, port, until_task_end}` | the badge handler of the holder, the sidebar (`press_button`), `take_over` |
| `holder-{port}.json` | `pid`, `kind`, `profile`, `port`, `since` | the process holding Zen on that port; removed when it lets go |
| `queue-{port}/{pid}` | `kind`, `since` | each process waiting for Zen on that port |

A record whose pid is dead is stale and ignored. Queue entries of dead processes are deleted.
`kind` is `Claude Desktop`, `Claude Code` (from `CLAUDECODE=1`), `chat`, or `MCP` for any
other client.

## Stop and Pause

Stop and Pause are global: the user means "zenpilot, stop". A press writes `control.json` under
a lock. Every process reads it:

- at the start of each call (`Browser.session`);
- every second while it holds Zen (`Browser._watch`), so a Stop reaches a call that is already
  running;
- while it waits for Resume (`hold_while_paused`).

Each process keeps its own "told" flag (`server._stop_told`), so every client hears STOPPED
once. A process that isn't holding Zen is told before it waits for Zen. A Continue in any process
clears the Stop for all of them.

A Stop or Pause from before a process started is ignored by it. So restarting Claude still
clears a Stop, as it did when Stop lived in memory.

## Handing Zen over

1. A process that can't get a session joins `queue-{port}/` and waits up to 10 s. It tries
   again whenever it is first in the queue and no holder record is left.
2. The holder checks the queue every second. It lets go only when it has no task:
   - an MCP process, once it has gone 30 s without a call;
   - the chat engine, when its `busy_hook()` returns False.

   It never lets go while `held_hook()` says an approval holds a request.
3. After letting go, the old holder doesn't reconnect for 3 s, so the process waiting gets in
   first.
4. If 10 s pass first, the waiting process's call fails with a message naming the holder, for
   example "Claude Code is using Zen."

Without anyone waiting, a holder still lets go after 2 minutes idle, as before.

Tab ids survive a handover: `close()` saves the tabs to `tabs-{port}.json` and the next
session reads them. Console and network logs, routes and downloads don't survive. That is
accepted, because Zen is handed over only between tasks.

## Orphaned sessions

Zen keeps a session whose socket closes before Zen answered `session.new` or `session.end`. Nobody can
rejoin it, and Zen refuses every other session until it restarts. So `bidi.py` never closes a socket in
between: a connect cancelled by a timeout, or a slow `session.end`, is finished in a background task, and
`settle()` waits for those before the process exits.

If it happens anyway (a process killed with SIGKILL), `orphaned(port)` tells: Zen isn't ready for a
session, there is no holder record, and nothing is connected to its port. A call then fails at once,
asking for a restart, and the sidebar offers one before the task starts (`error` code `stuck`).

## Take over

`Browser.take_over(port)` writes `taken_over_by` and waits at the head of the queue. The holder
finishes its current call, lets go (unless an approval holds a request), and its next calls fail
with "The user is using zenpilot in the sidebar". This lasts until `end_take_over()`, or until
the taking process dies.

## Older zenpilots

Versions before this don't write records or read the queue. They let go after 2 minutes idle.
A new process that finds Zen busy with no holder record waits its 10 s, then says so:
"…update zenpilot for Claude Code (or Claude Desktop) to hand over faster."

## For the chat engine

The engine runs the tools in-process (`zenpilot.server`):

| Name | Use |
|---|---|
| `server.set_asker(asker: Asker \| None) -> None` | route popups to the sidebar; `None` restores OS popups. `ask`/`choose` run in a worker thread. |
| `server.set_call_seconds(seconds: float \| None) -> None` | how long a call may wait for Resume or a captcha and run `steps`; `None` keeps MCP's 40 s |
| `server.set_agent(name="Claude", app="the Claude app") -> None` | wording of popups, notifications and the badge |
| `server.finish_task() -> None` | end of a chat task: report notification, then a fresh report |
| `await server.tool_schemas() -> list[dict]` | `{"name", "description", "input_schema"}` for the tools the config allows |
| `await server.call_tool(name: str, **kwargs)` | run a tool; returns `str` or `[Image, str]`, raises `ToolError` |
| `server.browser.kind = "chat"` | how the holder record and other processes' messages name it |
| `server.browser.busy_hook`, `server.browser.held_hook` | `Callable[[], bool] \| None`: has a task; an approval holds a request |
| `server.browser.press_button(button: str) -> bool` | the sidebar's Stop, Pause, Resume |
| `await server.browser.take_over(port, wait=60)`, `server.browser.end_take_over()` | Take over |

## Testing

- Unit tests: `tests/test_handover.py`.
- Live test with several processes on a test Zen:

  ```sh
  ZENPILOT_TEST_PROFILE=zp-test-1 ZENPILOT_TEST_PORT=9401 scripts/live-test.sh . -k handover
  ```

  It covers a refused request naming the holder, handover with tab ids kept, Stop across
  processes, and the queue's order. Each process is `tests/peer.py`. They share a temp state
  dir, and their idle time before letting go is 2 s.
