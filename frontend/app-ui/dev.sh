#!/usr/bin/env bash
# Launch the bespoke ALIS front-end for local dev:
#   • BFF (UI API) on :8250  — auth + history + job proxy to the orchestrator
#   • Vite dev server on :5174 (host 0.0.0.0 → viewable on the LAN)
# The orchestrator (:8200) and a local model server (:1234) are assumed already running.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# Start the BFF unless it's already up.
if ! curl -s -o /dev/null http://localhost:8250/api/health; then
  echo "starting UI API (BFF) on :8250 …"
  ( ALIS_CONFIG=local ALIS_SEED_DEV_ADMIN=1 bash "$HERE/server/run.sh" >/tmp/alis-uiapi.log 2>&1 & )
  sleep 2
fi

echo "starting Vite dev server on :5174 …"
cd "$HERE"
exec npm run dev
