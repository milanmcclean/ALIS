#!/usr/bin/env bash
# Verify the staged front-end assets WITHOUT installing anything. Safe to run on any machine.
# Checks: tool checksums, required wheels by name, and the front-end tree. Exit 0 = ready.
set -uo pipefail
USB_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TOOLS="$USB_ROOT/assets-frontend/tools"
WHEELS="$USB_ROOT/assets-frontend/wheels"
fail=0
ok()  { echo "  ok    $1"; }
bad() { echo "  FAIL  $1"; fail=1; }

echo "== tools (checksums)"
if [ -f "$TOOLS/SHA256SUMS" ]; then
  if command -v sha256sum >/dev/null; then SUM="sha256sum -c"; else SUM="shasum -a 256 -c"; fi
  ( cd "$TOOLS" && $SUM SHA256SUMS >/dev/null 2>&1 ) && ok "uv and Node match SHA256SUMS" || bad "checksum mismatch in $TOOLS"
else
  bad "no $TOOLS/SHA256SUMS: run stage-frontend-assets.sh"
fi

echo "== wheels (by name)"
for w in fastapi uvicorn httpx pydantic pymupdf pdfplumber ezdxf openai pyyaml qdrant_client redis requests python_multipart cryptography; do
  ls "$WHEELS" | grep -qiE "^$w-" && ok "$w" || bad "$w wheel missing"
done
ls "$WHEELS" | grep -qE '^bcrypt-5\.0\.0-.*x86_64.*\.whl$' && ok "bcrypt 5.0.0 x86_64" || bad "bcrypt 5.0.0 x86_64 wheel missing"

echo "== front-end tree"
A="$USB_ROOT/alis-frontend/app-ui"
[ -f "$A/node_modules/vite/bin/vite.js" ] && ok "vite entry point" || bad "vite missing"
[ -d "$A/node_modules/@esbuild/linux-x64" ] && ok "esbuild linux-x64" || bad "esbuild linux-x64 missing"
[ -d "$A/node_modules/@rollup/rollup-linux-x64-gnu" ] && ok "rollup linux-x64" || bad "rollup linux-x64 missing"
[ -f "$USB_ROOT/alis-frontend/deploy/auth/alis-frontend-restart.sudoers" ] && ok "restart rule" || bad "restart rule missing"

[ $fail = 0 ] && echo "READY" || echo "NOT READY"
exit $fail
