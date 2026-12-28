# Releasing

A push to `main` releases when its version has no tag yet. So to release, bump the version in a PR and merge it; a merge that doesn't change the version releases nothing.

1. Run `scripts/bump.sh X.Y.Z`. It sets the version in `pyproject.toml`, `uv.lock`, `mcpb/pyproject.toml`, `mcpb/manifest.json` and both fields in `server.json`, then runs `tests/test_mcpb.py`, which fails if they disagree.
2. It leaves the `zenpilot>=0.4.1` floor in `mcpb/pyproject.toml` alone. An exact pin breaks installs while uv's 10-minute cached index lags a release.
3. Run `uv run pytest -m "not integration"` and `scripts/live-test.sh`.
4. Merge it to `main`. Don't push a tag yourself: `release.yml` creates `vX.Y.Z` with the GitHub release.
5. Approve the release: the `pypi` job waits for a reviewer on the `pypi` environment. Open the Release run in the Actions tab and choose *Review deployments*, then *Approve and deploy*. The GitHub release and the MCP Registry wait on that job, so nothing is published until it's approved.
6. Once PyPI has the release, run `scripts/pin-plugin.sh` on an up-to-date `main` and open a PR with what it changes. The Claude Code plugin runs the exact zenpilot locked in `plugin/uv.lock`, because Claude's plugin directory takes only pinned code, so it can't move in the bump PR before the version exists. Claude Code updates a plugin when its version changes, and the script sets it to the release.

`release.yml` runs the unit tests, then publishes to PyPI, the GitHub release (with the `.mcpb`) and the MCP Registry over OIDC. CI can't run the live Zen tests, so run `scripts/live-test.sh` before merging a version bump. If the registry step fails, run `mcp-publisher login github` and then `mcp-publisher publish` straight away: that login expires within minutes. If a step fails, rerun the workflow: the upload skips files PyPI already has.

Installs other than the plugin update themselves when Claude starts them, and uv's cache can hold back a new version for a few minutes after a release.
