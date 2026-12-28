#!/bin/sh
# Move the Claude Code plugin to the zenpilot version this checkout released, once PyPI has it.
# Usage: scripts/pin-plugin.sh (see docs/dev/releasing.md)
set -eu
cd "$(dirname "$0")/.."

new=$(uv version --short)
old=$(sed -n 's/^version = "\(.*\)"$/\1/p' plugin/pyproject.toml)
was=$(echo "$old" | sed 's/\./\\./g')
sed -i.bak -e "s/^version = \"$was\"/version = \"$new\"/" -e "s/\"zenpilot==$was\"/\"zenpilot==$new\"/" plugin/pyproject.toml
sed -i.bak "s/\"version\": \"$was\"/\"version\": \"$new\"/" plugin/.claude-plugin/plugin.json
rm plugin/pyproject.toml.bak plugin/.claude-plugin/plugin.json.bak
uv lock --quiet --directory plugin --refresh-package zenpilot  # fails until PyPI lists $new

uv run pytest -q tests/test_mcpb.py
echo "plugin $old -> $new. Open a PR: merging it updates the plugin."
