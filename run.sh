#!/usr/bin/env bash
# Starts the search plugin (ai-serve starts it through its manifest). SEARXNG_URL: your SearXNG (default
# http://127.0.0.1:8888, JSON output switched on -- README).
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
[ -x .venv/bin/python ] || { echo "Run ./setup.sh first." >&2; exit 1; }
exec .venv/bin/python -m uvicorn search_plugin.app:app --host 127.0.0.1 --port "${PORT:-8099}"
