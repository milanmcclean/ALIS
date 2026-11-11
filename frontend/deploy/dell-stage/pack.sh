#!/usr/bin/env bash
# Build a hashed Dell front-end/BFF staging package. Does not install or start production.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
FRONTEND="${ALIS_PACK_FRONTEND:-$(cd "$HERE/../.." && pwd)}"
REPO="${ALIS_PACK_REPO:-$(cd "$FRONTEND/.." && pwd)}"
OUT="${OUT:-$HERE/out}"
if [ -n "${ALIS_PACK_SHA:-}" ]; then SHA="$ALIS_PACK_SHA"; else SHA="$(git -C "$REPO" rev-parse HEAD)"; fi
if [ -n "${ALIS_PACK_SHORT:-}" ]; then SHORT="$ALIS_PACK_SHORT"; else SHORT="$(git -C "$REPO" rev-parse --short HEAD)"; fi
if [ -n "${ALIS_PACK_FRONTEND_SHA:-}" ]; then FRONTEND_SHA="$ALIS_PACK_FRONTEND_SHA"; elif git -C "$REPO" rev-parse --is-inside-work-tree >/dev/null 2>&1; then FRONTEND_SHA="$(git -C "$REPO" rev-parse HEAD 2>/dev/null || true)"; else FRONTEND_SHA=""; fi
NAME="alis-dell-frontend-${SHORT}"
STAGE="$OUT/$NAME"
SUMMER="$(command -v sha256sum || true)"
hash() { if [ -n "$SUMMER" ]; then sha256sum "$@"; else shasum -a 256 "$@"; fi; }

echo "== packing Dell frontend/BFF $SHORT"
rm -rf "$STAGE"
mkdir -p "$STAGE/frontend"

if [ "${SKIP_BUILD:-0}" != 1 ]; then
  ( cd "$FRONTEND/app-ui" && npm run build )
fi
[ -f "$FRONTEND/app-ui/dist/index.html" ] || { echo "FAIL: dist/index.html missing"; exit 1; }
[ -f "$FRONTEND/app-ui/dist-admin/console.js" ] || { echo "FAIL: dist-admin/console.js missing"; exit 1; }

rsync -a --delete \
  --exclude node_modules --exclude server/data --exclude .venv --exclude dist/.DS_Store \
  --exclude __pycache__ --exclude '*.pyc' --exclude tsconfig.tsbuildinfo \
  "$FRONTEND/app-ui/" "$STAGE/frontend/app-ui/"
# rsync of app-ui already copied dist. Keep gateway/schemas/deploy for PYTHONPATH + overlay.
for extra in gateway schemas pyproject.toml uv.lock deploy; do
  if [ -e "$FRONTEND/$extra" ]; then
    rsync -a --exclude 'dell-stage/out' --exclude 'offline-install/assets-frontend/wheels' \
      --exclude 'offline-install/assets-frontend/tools' \
      --exclude 'offline-install/' \
      --exclude 'dell-stage/pack.sh' \
      --exclude 'dell-stage/office_http.py' \
      --exclude 'dell-stage/test_dell_stage.py' \
      --exclude __pycache__ --exclude '*.pyc' --exclude tsconfig.tsbuildinfo \
      "$FRONTEND/$extra" "$STAGE/frontend/"
  fi
done
# Preserve run.sh path: DEST is the frontend tree.
install -m 0755 "$FRONTEND/app-ui/server/run.sh" "$STAGE/frontend/app-ui/server/run.sh"

for extra in post_install_acceptance.py post-install-acceptance.sh expected-identity.json \
             apply-to-existing.sh rollback.sh correct-sqlite-mode.sh preserve.excludes test_post_install_acceptance.py; do
  if [ -f "$HERE/$extra" ]; then
    install -m 0644 "$HERE/$extra" "$STAGE/frontend/deploy/dell-stage/$extra"
    [ "${extra%.sh}" != "$extra" ] && chmod 0755 "$STAGE/frontend/deploy/dell-stage/$extra"
    [ "${extra%.py}" != "$extra" ] && chmod 0755 "$STAGE/frontend/deploy/dell-stage/$extra"
  fi
done
rm -f "$STAGE/frontend/deploy/dell-stage/pack.sh" \
      "$STAGE/frontend/deploy/dell-stage/office_http.py" \
      "$STAGE/frontend/deploy/dell-stage/test_dell_stage.py"

spa_hash() { hash "$1" | awk '{print $1}'; }
DIST="$STAGE/frontend/app-ui/dist"
# Vite names the bundles by content hash, so take them from the index this pack serves.
SPA_JS_ASSET="$(grep -oE 'assets/index-[A-Za-z0-9_-]+\.js' "$DIST/index.html" | head -1 || true)"
SPA_CSS_ASSET="$(grep -oE 'assets/index-[A-Za-z0-9_-]+\.css' "$DIST/index.html" | head -1 || true)"
[ -n "$SPA_JS_ASSET" ] && [ -n "$SPA_CSS_ASSET" ] || { echo "FAIL: dist/index.html names no hashed bundle"; exit 1; }
SPA_HTML="$(spa_hash "$DIST/index.html")"
SPA_JS="$(spa_hash "$DIST/$SPA_JS_ASSET")"
SPA_CSS="$(spa_hash "$DIST/$SPA_CSS_ASSET")"
SPA_BRAND="$(spa_hash "$DIST/brand-mark.png")"
install -m 0755 "$FRONTEND/app-ui/serve.sh" "$STAGE/frontend/app-ui/serve.sh"

{
  echo "source_sha $SHA"
  echo "source_short $SHORT"
  echo "integration_candidate $SHA"
  echo "frontend_lane $FRONTEND_SHA"
  echo "qualified_release $SHA"
  echo "packed_at $(date -u +%Y-%m-%dT%H:%M:%SZ)"
  echo "python >=3.12"
  echo "service_overlay mcclean-frontend.service mcclean-uiapi.service"
  echo "sqlite_modes unchanged_by_apply; owner_script=correct-sqlite-mode.sh dir=700 db=600"
  echo "spa_index_html $SPA_HTML"
  echo "spa_js_asset /$SPA_JS_ASSET"
  echo "spa_js $SPA_JS"
  echo "spa_css_asset /$SPA_CSS_ASSET"
  echo "spa_css $SPA_CSS"
  echo "spa_brand $SPA_BRAND"
  echo "acceptance_runner post_install_acceptance.py"
} > "$STAGE/SOURCE.txt"

cat > "$STAGE/STARTUP.txt" <<'EOF'
Exact isolated startup (does not touch production):

  export ALIS_ORCH_TOKEN=test-only-token
  export ALIS_ORCH_URL=http://127.0.0.1:9
  export ALIS_UI_DB=/tmp/alis-dell-stage/uiapi.db
  export ALIS_VAULT_KEY_FILE=/tmp/alis-dell-stage/vault.key
  python3.12 -m venv /tmp/alis-dell-stage/venv
  /tmp/alis-dell-stage/venv/bin/pip install -e frontend/
  PYTHONPATH=frontend /tmp/alis-dell-stage/venv/bin/uvicorn main:app \
    --app-dir frontend/app-ui/server --host 127.0.0.1 --port 8250

One-apply installation (after backup hashes and authorization).
Do not apply twice. Do not set APPLY_START=1 to start a tree that is already applied.

  export PACK=/path/to/alis-dell-frontend-SHORT
  export DEST=/home/mccleansvc/mcclean-frontend
  export RUN_USER=mccleansvc

  # Gate 2: read-only plan (allowed while units are active). Use a fresh shell,
  # or unset DRY_RUN before Gate 3.
  export DRY_RUN=1 APPLY_STOP=0 APPLY_START=0
  sudo -E bash "$PACK/frontend/deploy/dell-stage/apply-to-existing.sh"

  # Gate 3: one apply, not started. If units are active, APPLY_STOP=1 is required.
  unset DRY_RUN
  export APPLY_START=0 APPLY_STOP=1
  sudo -E bash "$PACK/frontend/deploy/dell-stage/apply-to-existing.sh"
  # Record $DEST.prev-TIMESTAMP and $DEST.alis-applied.
  # Live SQLite modes are not changed.

  # Gate 4: separate start. Do not re-run apply-to-existing.sh.
  sudo systemctl start mcclean-uiapi.service mcclean-frontend.service

A second apply is refused while $DEST.alis-applied exists. Rollback first.
SQLite 700/600 is correct-sqlite-mode.sh with CONFIRM=I_HAVE_A_VERIFIED_BACKUP, not apply.

Post-install acceptance (default is read-only). Units report active before they
listen, so it first waits up to ALIS_ACCEPTANCE_READY_TIMEOUT seconds (default 60)
for the origin and BFF to answer, and stops with their last status if they don't:
  bash "$PACK/frontend/deploy/dell-stage/post-install-acceptance.sh"
EOF

cat > "$STAGE/ROLLBACK.txt" <<'EOF'
Manual recovery uses the same qualified rollback.sh as automated recovery.
Do not rsync a .prev-* tree onto $DEST by hand. That bypasses preserve.excludes
and can copy uiapi.db.bak into the live tree.

  export PACK=/path/to/alis-dell-frontend-SHORT
  export DEST=/home/mccleansvc/mcclean-frontend
  export BACKUP=$DEST.prev-TIMESTAMP
  export APPLY_START=0
  sudo -E bash "$PACK/frontend/deploy/dell-stage/rollback.sh"

Default RESTORE_DB=0 keeps live SQLite. Do not restore uiapi.db.bak unless
the owner sets RESTORE_DB=1 after a verified decision to abandon post-apply writes.

rollback.sh stops units that are running now — including units started after
apply-not-started — before restoring code. It restores the recorded pre-apply
unit state and does not report success if restore would run against a live tree.
EOF

( cd "$STAGE" && {
  find frontend -type f ! -name '.DS_Store' | sort | while read -r f; do hash "$f"; done
  hash SOURCE.txt STARTUP.txt ROLLBACK.txt
} > SHA256SUMS )
echo "PACKED $STAGE"
echo "FILES $(wc -l < "$STAGE/SHA256SUMS" | tr -d ' ')"
