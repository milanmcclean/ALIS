#!/usr/bin/env bash
# Launch the ALIS UI API (BFF) on :8250.
# Reuses the frontend tree's venv + gateway/schemas. Orchestrator URL is
# config-driven via ALIS_ORCH_URL (default localhost:8200).
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"   # ~/alis-frontend
export PYTHONPATH="$ROOT"
export ALIS_CONFIG="${ALIS_CONFIG:-${MCCLEAN_CONFIG:-local}}"
export ALIS_ORCH_URL="${ALIS_ORCH_URL:-${MCCLEAN_ORCH_URL:-http://localhost:8200}}"
cd "$ROOT"
exec .venv/bin/uvicorn main:app \
  --app-dir app-ui/server \
  --host 127.0.0.1 --port "${ALIS_UI_API_PORT:-8250}"
