Before running anything against a live Zen, read docs/dev/live-testing.md.
Before bumping a version or pushing a tag, read docs/dev/releasing.md.
Before opening a pull request, use the pr skill (.claude/skills/pr) for the body.

Verify in tiers, cheapest first:
- While iterating: unit tests for what changed, `ruff`, `node --check` on edited extension files.
- Anything visible: one preview (`extension/dev/shoot.py`, fake engine, about a minute), then stop for the owner's review before more checks.
- Once before a commit or push, in the background: `uv run pytest` and, if the engine, gate, host or extension wiring changed, one `scripts/sidebar-e2e.py` run (Sonnet) covering everything since the last run.
