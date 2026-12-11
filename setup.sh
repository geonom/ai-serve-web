#!/usr/bin/env bash
# Set up the plugin's own small environment (.venv: FastAPI, httpx). Needs uv or python3 with venv. Re-running is fine.
# The search engine itself (SearXNG) is not installed here -- README: Search engine.
set -euo pipefail
cd "$(dirname "$0")"
if command -v uv >/dev/null; then
    [ -x .venv/bin/python ] || uv venv -q --python 3.12 .venv
    uv pip install -q --python .venv/bin/python -r requirements.txt
else
    [ -x .venv/bin/python ] || python3 -m venv .venv
    .venv/bin/pip install -q -r requirements.txt
fi
echo "ready -- searches Wikipedia; for the whole web point SEARXNG_URL at a SearXNG (README)"
