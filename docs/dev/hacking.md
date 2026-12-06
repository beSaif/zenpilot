# Hacking on zenpilot

```sh
git clone https://github.com/beSaif/zenpilot.git && cd zenpilot
uv sync && uv run zenpilot setup     # points Claude at your clone
uv run pytest -m "not integration"   # unit tests
uv run pytest                        # all tests, needs Zen running (zenpilot launch)
ZENPILOT_TEST_PORT=9333 uv run pytest   # against a second Zen on a test profile
scripts/live-test.sh                 # integration tests on a throwaway Zen it starts and closes
```

## Pull requests

Write every PR body in the style of the [`pr` skill](../../.claude/skills/pr/SKILL.md):
Summary, Evidence (screenshots for anything visible) and Merge Danger. Claude Code picks the
skill up from this repo; other agents can install it with
`pnpm dlx skills add beSaif/skills --skill pr`.

How zenpilot processes share one Zen (holder record, queue, shared Stop and Pause): [handover.md](handover.md).
The sidebar (chat engine, providers, effect gate, how to test and build it): [sidebar.md](sidebar.md).
