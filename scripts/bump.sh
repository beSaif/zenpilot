#!/bin/sh
# Set a new version everywhere a release needs it, then check they agree. Merging the result releases it.
# Usage: scripts/bump.sh X.Y.Z
set -eu

new=${1:-}
if ! echo "$new" | grep -Eq '^[0-9]+\.[0-9]+\.[0-9]+$'; then
    echo "usage: scripts/bump.sh X.Y.Z" >&2
    exit 1
fi
cd "$(dirname "$0")/.."

old=$(uv version --short)
was=$(echo "$old" | sed 's/\./\\./g')
uv version --no-sync "$new" > /dev/null  # pyproject.toml and uv.lock
# mcpb/pyproject.toml's own version only: its zenpilot>=0.4.1 floor stays (see docs/dev/releasing.md).
# The plugin moves after the release, with scripts/pin-plugin.sh: it pins a version PyPI must already have.
sed -i.bak "s/^version = \"$was\"/version = \"$new\"/" mcpb/pyproject.toml
sed -i.bak "s/\"version\": \"$was\"/\"version\": \"$new\"/" mcpb/manifest.json server.json extension/manifest.json
rm mcpb/pyproject.toml.bak mcpb/manifest.json.bak server.json.bak extension/manifest.json.bak

uv run pytest -q tests/test_mcpb.py
echo "$old -> $new. Run scripts/live-test.sh, then open a PR: merging it releases $new."
