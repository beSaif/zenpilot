# Releasing

A push to `main` releases when its version has no tag yet. So to release, bump the version in a PR and merge it; a merge that doesn't change the version releases nothing.

1. Set the new version in `pyproject.toml`, `mcpb/pyproject.toml`, `mcpb/manifest.json` and both fields in `server.json`, then run `uv lock`.
2. `mcpb/pyproject.toml` pins `zenpilot==X.Y.Z`, so the bundle runs the version it was released with. A user's uv may cache PyPI's index for up to 10 minutes, so a bundle opened right after a release can fail to install until then; `release.yml` already waits for PyPI to list the version before it publishes the bundle.
3. Run `uv run pytest -m "not integration"`. `tests/test_mcpb.py` fails if the versions disagree.
4. Merge it to `main`. Don't push a tag yourself: `release.yml` creates `vX.Y.Z` with the GitHub release.

`release.yml` runs the unit tests, then publishes to PyPI, the GitHub release (with the `.mcpb`) and the MCP Registry over OIDC. CI can't run the live Zen tests, so run `scripts/live-test.sh` before merging a version bump. If the registry step fails, run `mcp-publisher login github` and then `mcp-publisher publish` straight away: that login expires within minutes. If a step fails, rerun the workflow: the upload skips files PyPI already has.

Installs stay on their version unless the user opts in to updates (`ZENPILOT_AUTO_UPDATE=1`, or *Update automatically* in Claude Desktop); then uv's cache can hold back a new version for a few minutes after a release.
