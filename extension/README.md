# zenpilot sidebar extension

The Firefox/Zen extension for the sidebar chat (docs/design/sidebar-chat.md §5, protocol in
docs/design/protocol.md). The background script owns the native port to the helper (`zenpilot`)
and relays to every open sidebar; the sidebar is plain HTML, CSS and JS with no build step.

- `background.js`: native port, hello and version range, reconnects, 1 MB chunking (`wire.js`),
  fan-out to sidebars, questions to the most recently focused sidebar, badge and optional
  notification when no sidebar is open.
- `sidebar.*`: onboarding, chat, steps, question and approval cards, history, settings.
- `vendor/markdown-it.umd.min.js`: [markdown-it](https://github.com/markdown-it/markdown-it) 15.0.3,
  unmodified from the npm package's `dist/browser/` (MIT, `vendor/markdown-it.LICENSE`). The sidebar
  builds replies' DOM from its tokens. To update it, replace the file with a newer release's, unchanged.
- `dev/fake-engine.js`: a stand-in engine that speaks the protocol and scripts a task. Dev builds
  only; pick it in Settings > Developer.
- `dev/shoot.py`: loads this folder into a test Zen, runs the fake-engine flow and saves screenshots.

## Develop

Load this folder as a temporary add-on (`about:debugging` > This Firefox > Load Temporary Add-on,
pick `manifest.json`), or run the screenshot check in a test profile:

```sh
uv run python extension/dev/shoot.py /tmp/ext-shots --profile zp-test-ext --port 9413
```

## Build for addons.mozilla.org

```sh
uv run python scripts/build_extension.py --lint
```

This writes `dist/zenpilot-extension-<version>.zip` without `dev/` and runs `web-ext lint` through
npx. Uploading and signing are done by hand.
