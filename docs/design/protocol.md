# Sidebar protocol v1 (extension ⇄ host ⇄ engine)

Concrete form of sidebar-chat.md §11. Every part (extension, fake engine, host, engine) builds
against this file. Change it only together with all sides.

## Framing

- Extension ⇄ host: Firefox native messaging (4-byte native-endian length + UTF-8 JSON), ≤ 1 MB
  per message. Larger payloads (screenshots, long chat lists) use chunks:
  `{"type":"chunk","of":"<msg id>","seq":0,"last":false,"data":"<base64 slice of the JSON>"}`;
  the receiver joins the slices in seq order and parses when `last` is true.
- Host ⇄ engine: unix socket, newline-delimited JSON (one object per line, no size limit).
  First line from the host: `{"type":"auth","token":"<contents of the 0600 token file>"}`.
  The engine closes the connection on a bad token. After auth the host relays verbatim.
- Every message is an object with `type`. Requests from the extension carry `id` (string);
  replies to a request carry the same `id` as `re`.

## Handshake

- ext → `{"type":"hello","id":"1","versions":[1,1],"ext":"<extension version>"}`
- host answers directly if the engine can't be started:
  `{"type":"error","re":"1","code":"no_engine","message":"..."}`
- engine → `{"type":"hello","re":"1","version":1,"engine":"<zenpilot version>","host":"<host version>",
  "profile":"<detected profile name>","port":9223,"remote":true|false,"provider":"anthropic"|"openai"|"claude-code"|null,
  "model":"claude-sonnet-5-5","has_key":true|false}`
  `version` is the highest common version; none → `error` code `version`.

## Extension → engine

| type | fields | meaning |
|---|---|---|
| `chat.send` | `id`, `chat` (id or null for new), `text`, `mode?` (`do`, the default, or `guide`: Show me), `selection?` (as `selection.get` gave it), `page?` (its `page`, when the user turned "This page" on) | start or continue a task; the selection, and the page as read_page reads it, go to the model fenced as page content |
| `selection.get` | `id` | reply `selection`: the text the user selected in a tab they can see, and the tab they're on, to offer with their message |
| `chat.stop` | `id` | Stop (global, shared control state) |
| `chat.pause` / `chat.resume` | `id` | Pause / Resume (global) |
| `takeover` | `id` | take Zen from the current holder until this chat task ends |
| `answer` | `id`, `question` (question id), `value` (string or bool) | reply to a `question` |
| `approve` | `id`, `approval` (approval id), `allow` (bool) | reply to an `approval` card |
| `settings.get` | `id` | reply `settings` |
| `settings.set` | `id`, `values` (partial settings object) | reply `settings` |
| `key.set` | `id`, `provider`, `key` (string, or null to delete) | host stores in keychain; reply `ok` |
| `chats.list` | `id` | reply `chats` |
| `chats.get` | `id`, `chat` | reply `chat` |
| `chats.delete` | `id`, `chat` (id or `"*"`) | reply `ok` |
| `helper.update` | `id` | reply `ok` or `error` |
| `zen.restart` | `id` | restart Zen with remote control, or to free it when it's `stuck` (offered before a task) |
| `feedback` | `id`, `chat`, `note` | "Didn't work": save a report on the chat; reply `ok` with `path` |
| `guide.replay` | `id`, `chat`, `practice?` (bool) | show the chat's latest lesson again without a model (`practice`: the user does it from memory, hints on request); replies like `chat.send` |
| `guide.export` | `id`, `chat` | save the latest lesson as a Markdown how-to with a screenshot per step; reply `ok` with `path` |

## Engine → extension

| type | fields |
|---|---|
| `ok` | `re` |
| `error` | `re?`, `code`, `message`, `holder?` (`{kind, pid}`, with `held`) (codes: `no_engine`, `version`, `no_key`, `busy`, `held`, `stuck` (Zen holds an orphaned session: offer `zen.restart`), `provider`, `cap`, `internal`) |
| `chat.started` | `re`, `chat`, `title` |
| `text.delta` | `chat`, `text` (append to the assistant's current message) |
| `step` | `chat`, `step` (id), `tool`, `label` (one line, e.g. `Click "Apply"`), `status` (`running`/`done`/`failed`), `detail?`, `guide?` (for a Show me step, `{n, total, action, text, why, say}`; `running` means it waits for the user) |
| `question` | `chat`, `question` (id), `text`, `kind` (`yesno`/`text`/`choice`), `choices?` |
| `approval` | `chat`, `approval` (id), `kind` (`send`/`navigate`/`site`), `origin`, `path`, `method?`, `payload?` (string, truncated 2000 chars), `reason` |
| `cost` | `chat`, `usd` (task so far), `tokens_in`, `tokens_out`, `cap_usd`, `subscription?` (true for `claude-code`: a Claude plan pays, `usd` is 0) |
| `turn.end` | `chat`, `reason` (`done`/`stopped`/`cap`/`error`), `summary?` |
| `state` | `paused`, `stopped`, `holder` (`{kind, pid}` or null), `running` (chat id or null) |
| `selection` | `re`, `selection` (`{text, title, url}`, or null: nothing selected, a task is running, or Zen is busy or has no remote control), `page` (`{id, title, url}` of the tab the user is on, or null for the same reasons; a tab the allowlist blocks has url `[not allowlisted: site]`) |
| `settings` | `re`, `values` |
| `chats` | `re`, `items`: `[{chat, title, updated, cost}]` |
| `chat` | `re`, `chat`, `messages`: `[{role, text, selection?, page?, steps?, mode?, lesson?}]` (`selection`: the text sent with a user message; `page`: the title of the page sent with it) (`lesson`: a Show me task's steps, `[{key, say, why?, action, text?, tip?, url?}]`) |

## Settings object

```json
{"provider":"anthropic","model":"claude-sonnet-5-5","base_url":null,
 "spend_cap_usd":1.0,"step_cap":60,"save_chats":true,"restart_without_asking":false,
 "ask_before":"nothing","profile":"<name>"}
```
`provider` is `anthropic`, `openai` (any OpenAI-compatible base_url, OpenRouter included; its key is stored as `openai`) or `claude-code` (the user's Claude plan through their logged-in `claude` CLI; no key). The engine always works in the Zen profile the sidebar is in (detected by the host); `profile` only records it. A `[chat]` table in the config can point it elsewhere (tests use this). `ask_before` is how much a task asks: `nothing` (the default: any site, no approval cards), `sending` (approval cards, no site questions) or `sites` (sites outside the ones the message names are asked about too). Keys never appear in settings; `has_key` in `hello` says whether one is stored.

## Engine socket, token and keys

- Socket: `STATE_DIR/engine/engine.sock`; dir 0700. If the path exceeds 100 bytes, fall back to
  `$TMPDIR/zenpilot-$UID/engine.sock` (mkdir 0700). Before binding/connecting, check the dir is
  owned by the user and not a symlink; refuse otherwise.
- Token: `STATE_DIR/engine/token`, 0600, 32 random bytes hex, written by the engine at start.
- Lock: `STATE_DIR/engine/engine.lock` (flock) - one engine per user.
- Start: the host runs `<same interpreter/launcher> chat-engine` with `start_new_session=True`,
  stdio to /dev/null, then waits up to 10 s for the socket.
- After auth the host sends `{"type":"keys","anthropic":"<key or null>","openai":"<key or null>",
  "storage":"<chat-storage key, hex>"}` read from the keychain (service `zenpilot`, accounts
  `anthropic`, `openai`, `storage`; the host creates `storage` on first use). The engine keeps keys in
  memory only. `key.set` from the extension is handled by the host (keychain write) and then a fresh
  `keys` message is sent to the engine; the host answers `ok` itself.
- Engine version check: host sends `{"type":"auth","token":...,"host":"<version>"}`; if the engine
  is older than the host and idle, it exits so the host restarts it; mid-task it replies
  `error` code `busy`.
