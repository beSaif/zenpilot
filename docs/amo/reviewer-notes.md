# Notes to AMO reviewers

Paste the section below into "Notes to Reviewer" when submitting. Placeholders are in
`<ANGLE BRACKETS>`; fill them at submission time and never commit the real key.

---

zenpilot is a chat UI in the sidebar. It does no browsing itself: it talks over native messaging
to the zenpilot helper, an open source app the user installs separately
(https://github.com/beSaif/zenpilot), which drives Zen through Firefox's built-in WebDriver BiDi
remote agent and calls the AI provider the user picked.

**Permissions:** `nativeMessaging` (to reach the helper) and `storage` (sidebar settings). No
content scripts, no host permissions, no `tabs`.

**No remote code.** All HTML, CSS and JS is in the package. No `eval`, no `new Function`, no
remote scripts, default CSP. Model output is shown as text (rendered with `textContent` or a
bundled, unmodified Markdown sanitizer), never as HTML from the network.

**Source code.** The extension is plain, unminified JavaScript with no build step, so the
package is the source. (If a bundler is added later, we will upload the source with build
instructions as policy §3.1 requires.) Helper source: same repository, `src/zenpilot/`.

**Data.** Declared in `data_collection_permissions` (see the manifest). Everything goes from the
user's computer to the provider they picked, over HTTPS; there is no zenpilot server, account or
telemetry. The helper is the extension's own companion and forwards only to that provider.
Privacy policy: https://zenpilot.codesaif.dev/privacy

**Platforms.** macOS and Linux. The helper doesn't run on Windows; please see the screencast
below if you review on Windows.

### Install the helper (macOS)

1. Download `<zenpilot-helper-VERSION.pkg URL from the GitHub release>`.
2. Open it and click through. It installs for the current user only, no admin password.
   It is signed and notarized with Apple Developer ID `<TEAM ID>`.
3. Quit and reopen Zen with the "Zen with zenpilot" launcher it adds (or click Restart when the
   sidebar offers it). Remote control needs that launch flag.

### Install the helper (Linux)

```sh
<curl -fsSL https://zenpilot.codesaif.dev/install.sh | sh>   # placeholder until the script exists
```

Or, with uv: `uv tool install zenpilot && zenpilot setup`. Needs Zen on `PATH` and `zenity` or
`kdialog`.

### Test it

1. Open the sidebar (toolbar button). It finds the helper.
2. Click **Continue** on the first-run screen. zenpilot works in the window the sidebar is in,
   so a fresh Zen profile keeps the test away from your own accounts.
3. In Settings, set **Ask me before** to **Sending anything** (the default runs without asking).
   Provider: **Anthropic**. Paste this test key: `<CAPPED TEST KEY>`.
   It has a hard spend limit of `<$5>` on the provider side, and the sidebar's own per-task cap
   is $1. It will be revoked after review.
4. Type: *order a large pizza with bacon on httpbin.org/forms/post for Sam, then submit it*.
5. Expect: a prompt to allow httpbin.org (choose Allow), steps streaming in the sidebar, an
   orange glow on the page, then an approval card showing the form data before Submit. Approve
   and the page shows the posted JSON.
6. Press **Stop** during a second task to see it halt.

### Screencast (for reviewers on Windows)

`<unlisted video URL>`, about 2 minutes, one take, no cuts, on macOS:

1. 0:00 Install from the AMO listing; Firefox's prompt with the data collection list.
2. 0:15 The sidebar's first-run screen; download and run the .pkg (no admin prompt).
3. 0:40 Restart through the launcher; sidebar reconnects; profile choice.
4. 0:55 Paste a key (blurred); the httpbin task above, including the site prompt and the approval
   card with the payload.
5. 1:35 Stop mid-task; settings (spend cap, "don't save chats", delete chats).
6. 1:50 `about:addons` → zenpilot → Permissions and data.

---

## Before submitting (not for reviewers)

- Create the capped key in a separate workspace with a spend limit, label it "AMO review", and
  revoke it once the review closes.
- Record the screencast from the release build, not a dev install.
- Confirm the manifest's `data_collection_permissions` match [data-collection.md](data-collection.md).
- Upload with `web-ext lint` clean.
