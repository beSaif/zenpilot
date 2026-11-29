# Settings

They live in `~/.config/zenpilot/config.toml`, and changes apply right away. Change one with
`zenpilot config set read_only true`, or open the file with `zenpilot config edit`, which
checks it when you're done. On and off are `true` and `false`, without quotes.

```toml
allowlist = ["localhost", "127.0.0.1"]   # "example.com" covers its subdomains too
read_only = false                        # true: Claude can look but not click or type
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

Uploads need one Firefox setting (`dom.file.createInChild`) in the profile. zenpilot adds it
once `upload_dirs` isn't empty, and it takes effect the next time Zen starts.

zenpilot also sets `dom.successive_dialog_time_limit` to 0, so a dialog that quickly follows another
doesn't get Firefox's "Don't allow this site to prompt you again" checkbox. Claude can't answer that
kind, so the page would wait for you instead.
