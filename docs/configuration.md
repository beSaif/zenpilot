# Settings

They live in `~/.config/zenpilot/config.toml`, and changes apply right away. The easy way to
change one is `zenpilot config set`, for example `zenpilot config set read_only true`.
`zenpilot config edit` opens the file and checks it when you're done, and `zenpilot config path`
says where it is.

```toml
allowlist = ["localhost", "127.0.0.1"]   # "example.com" covers its subdomains too
read_only = false                        # true: Claude can look but not click, type or resize
profile = "zenpilot"                     # which Zen profile Claude uses
auto_launch = true                       # open Zen when Claude needs it
prompts = true                           # show the popups described in the README
port = 9222
audit_log = "~/.local/state/zenpilot/audit.jsonl"
report_dir = "~/.local/state/zenpilot/reports"
audit_redact_urls = false                # true: leave ?query and #fragment out of the log
upload_dirs = []                         # folders Claude may upload files from, e.g. ["~/Documents/CV"]
allow_request_mocking = false            # true: Claude may make a page's requests fail or return stub data
dangerously_allow_all_sites = false      # skips the allowlist. Please don't.
```

The sidebar chat works in the Zen window it's open in: the same profile, on the port above when
that's the profile Claude Code and Claude Desktop use, else on 9223. A `[chat]` table at the end of
the file points it at another profile and port instead; zenpilot's own tests use this:

```toml
[chat]
profile = "zp-test-work"
port = 9224
```

On/off settings take `true` or `false`, without quotes. `"true"` or `1` won't work.
`zenpilot doctor` points out settings it doesn't know, which are often typos.

In Claude Desktop, the extension's settings (Allowed sites, Read-only mode, Upload folders)
add to these values: sites and folders you list there join the ones here, and Read-only mode
can turn read-only on but not off.

Uploads need one Firefox setting (`dom.file.createInChild`) in the profile. zenpilot adds it
once `upload_dirs` isn't empty, and it takes effect the next time Zen starts.

zenpilot also sets `dom.successive_dialog_time_limit` to 0, so a dialog that quickly follows another
doesn't get Firefox's "Don't allow this site to prompt you again" checkbox. Claude can't answer that
kind, so the page would wait for you instead.
