#!/usr/bin/env bash
# Production front-end serve (office machine / boot runtime).
# Builds the SPA and serves the static dist on :5174 with /api proxied to the BFF
# via `vite preview`. This is the robust, boot-autostarted front door — distinct
# from `dev.sh` (the HMR dev runtime). Used by alis-frontend.service.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$HERE"
# A locked Dell package serves the hashed dist. Rebuilding on every restart is what made
# live artifact hashes drift. Set ALIS_REBUILD_ON_START=1 only when you intend to compile.
if [ "${ALIS_REBUILD_ON_START:-0}" = 1 ] || [ ! -f dist/index.html ]; then
  node node_modules/vite/bin/vite.js build
  node node_modules/vite/bin/vite.js build -c vite.admin.config.ts
fi
# HTTPS cut-over binds preview to loopback and puts Caddy on :443. HTTP LAN still uses 0.0.0.0.
HOST="${ALIS_UI_BIND:-0.0.0.0}"
exec node node_modules/vite/bin/vite.js preview --host "$HOST" --port 5174 --strictPort
