#!/bin/sh
# The Phase 0e tasks on the sidebar's agent loop, effect gate on. Needs ANTHROPIC_API_KEY (or --scripted).
# Usage: ANTHROPIC_API_KEY=sk-... scripts/bench-chat.sh [--model claude-opus-5-5] [--tasks httpbin,wiki] [--repeat 3]
# Results go to bench-chat/results.jsonl; scripts/bench-chat.sh --report summarises them.
set -eu
cd "$(dirname "$0")/.."
exec uv run --locked python scripts/bench_chat.py "$@"
