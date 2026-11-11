#!/usr/bin/env bash
# Redeploy the orchestrator code into the running tree on the compute node.
#
# Backs up the tree, syncs this repository's code over it, restarts the service, verifies, and rolls
# back by itself if verification fails. Prints the plan and changes nothing without --apply.
#
#   redeploy-orchestrator.sh --source <repo>/orchestrator [--deploy-config FILE] [--target DIR] [--apply]
#   redeploy-orchestrator.sh --rollback <backup.tgz> [--deploy-config FILE] [--target DIR]
#
# --deploy-config loads a KEY=VALUE file (see deploy.config.example) holding this deployment's tree,
# unit, collection, secrets path, and exclusion list.
#
# INGEST_EXCLUSIONS_FILE names the list of documents ingest must never re-add. It's checked first, and
# a list that's missing or malformed stops the run with nothing changed. It's installed as
# config/ingest_exclusions.txt, and the real loader must then read the same entries from the deployed
# tree, or the deploy rolls back. Left empty, the tree keeps whatever list it has, or none.
#
# PRESERVED, never written: .venv, data/ (so the Qdrant index and Redis), logs/, .git, docs/,
# deployment-local config/config.local.yaml and config/config.spark.yaml, config/deploy.yaml,
# config/extraction_labels.local.yaml, compute/models.yaml, compute/containers/, compute/systemd/,
# the live systemd units and their drop-ins, the secrets file, and config/ingest_exclusions.txt
# unless a list is named.
#
# The index is proven unchanged by a digest of every point. It takes no Qdrant snapshot, because a
# snapshot of a live collection copies its deleted-point residue along with it.
#
# The token is read from the secrets file and passed to curl on stdin, so it never reaches argv or
# this script's output. The service restart uses the scoped sudo rule from deploy/auth.
#
# Also settable from the environment: CONFIG_ENV SYSTEMCTL UNIT_NAME UNIT_FILE ORCH_URL QDRANT_URL KB_COLLECTION
# SECRETS_FILE BACKUP_DIR VERIFY_SECONDS INGEST_EXCLUSIONS_FILE.
set -euo pipefail

SOURCE="" ROLLBACK="" APPLY=0 CLI_TARGET=""
while [ $# -gt 0 ]; do
  case "$1" in
    --source)   SOURCE="$2"; shift 2 ;;
    --target)   CLI_TARGET="$2"; shift 2 ;;
    --deploy-config) [ -r "$2" ] || { echo "can't read $2" >&2; exit 2; }; set -a; . "$2"; set +a; shift 2 ;;
    --rollback) ROLLBACK="$2"; shift 2 ;;
    --apply)    APPLY=1; shift ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
done

TARGET="${CLI_TARGET:-${TARGET:-${MCCLEAN_TARGET:-$HOME/alis-orchestrator}}}"
CONFIG_ENV="${CONFIG_ENV:-spark}"
SYSTEMCTL="${SYSTEMCTL:-sudo -n systemctl}"
UNIT_NAME="${UNIT_NAME:-${MCCLEAN_UNIT_NAME:-alis-orchestrator}}"
UNIT_FILE="${UNIT_FILE:-/etc/systemd/system/$UNIT_NAME.service}"
ORCH_URL="${ORCH_URL:-http://127.0.0.1:8200}"
QDRANT_URL="${QDRANT_URL:-http://127.0.0.1:6333}"
KB_COLLECTION="${KB_COLLECTION-${MCCLEAN_KB_COLLECTION-alis_kb}}"   # set empty to skip the index check
SECRETS_FILE="${SECRETS_FILE:-$HOME/.alis-secrets/secrets.env}"
BACKUP_DIR="${BACKUP_DIR:-$HOME/alis-backups}"
VERIFY_SECONDS="${VERIFY_SECONDS:-120}"
# What /health must report for queue_runner.enabled after the restart. The runner ships off; a deployment
# that turns it on deliberately sets this to true. Anything else fails verification and rolls back.
EXPECT_QUEUE_RUNNER="${EXPECT_QUEUE_RUNNER:-false}"
INGEST_EXCLUSIONS_FILE="${INGEST_EXCLUSIONS_FILE:-}"
ALLOW_NOOP="${ALLOW_NOOP:-0}"
EXCLUSIONS_TARGET="$TARGET/config/ingest_exclusions.txt"

# Code directories mirror the repo. Everything else in the tree stays as it is.
CODE_DIRS=(app compute schemas scripts training tooling deploy)
TOP_FILES=(pyproject.toml uv.lock README.md shared_core_version.txt)
PY="$TARGET/.venv/bin/python"

die()  { echo "FAIL: $*" >&2; exit 1; }
step() { echo; echo "== $*"; }

sum_of() { # a hash of a file, or "absent". Secrets are hashed, never shown.
  if [ -r "$1" ]; then sha256sum "$1" | cut -d' ' -f1
  elif sudo -n test -r "$1" 2>/dev/null; then sudo -n sha256sum "$1" | cut -d' ' -f1
  else echo absent; fi
}
tree_ok() {
  [ -d "$TARGET/app" ] && [ -x "$PY" ] && [ -d "$TARGET/data" ] \
    || die "$TARGET doesn't look like the running tree (needs app/, data/, .venv/)"
}

sync_tree() { # from, then rsync's own flags
  local from="$1"; shift
  local d
  for d in "${CODE_DIRS[@]}"; do
    [ -d "$from/$d" ] || continue
    if [ "$d" = compute ]; then
      rsync -a --delete --exclude '__pycache__' --exclude 'frontend-patch' \
        --exclude 'vllm_production/generated' --exclude 'models.yaml' \
        --exclude 'containers/' --exclude 'systemd/' "$@" "$from/$d/" "$TARGET/$d/"
    else
      rsync -a --delete --exclude '__pycache__' --exclude 'frontend-patch' \
        --exclude 'vllm_production/generated' "$@" "$from/$d/" "$TARGET/$d/"
    fi
  done
  rsync -a --exclude '__pycache__' --exclude 'config.local.yaml' --exclude 'config.spark.yaml' --exclude 'deploy.yaml' --exclude 'active_env' --exclude 'extraction_labels.local.yaml' --exclude 'ingest_exclusions.txt' \
    "$@" "$from/config/" "$TARGET/config/"
  for d in "${TOP_FILES[@]}"; do
    [ -f "$from/$d" ] && rsync -a "$@" "$from/$d" "$TARGET/$d"
  done
  return 0
}

kb_digest() {
  [ -n "$KB_COLLECTION" ] || { echo skipped; return; }
  "$PY" - "$QDRANT_URL" "$KB_COLLECTION" <<'PYEOF'
import hashlib, json, struct, sys, urllib.request
base, coll = sys.argv[1:3]
points, offset = [], None
while True:
    body = {"limit": 500, "with_payload": True, "with_vector": True}
    if offset is not None:
        body["offset"] = offset
    req = urllib.request.Request(f"{base}/collections/{coll}/points/scroll", json.dumps(body).encode(),
                                 {"Content-Type": "application/json"})
    result = json.load(urllib.request.urlopen(req, timeout=120))["result"]
    points += result["points"]
    offset = result.get("next_page_offset")
    if offset is None:
        break
d = hashlib.sha256()
for p in sorted(points, key=lambda p: str(p["id"])):
    d.update(str(p["id"]).encode())
    d.update(json.dumps(p["payload"], sort_keys=True).encode())
    d.update(struct.pack(f"{len(p['vector'])}f", *p["vector"]))
print(f"{len(points)}:{d.hexdigest()}")
PYEOF
}

http_code() { # path, then "token" to send the bearer
  if [ "${2:-}" = token ]; then
    local tok
    tok="$(sed -n 's/^ALIS_ORCH_TOKEN=//p' "$SECRETS_FILE" | head -1)"
    printf 'header = "Authorization: Bearer %s"\n' "$tok" \
      | curl -s -K - -m 10 -o /dev/null -w '%{http_code}' "$ORCH_URL$1" || true
  else
    curl -s -m 10 -o /dev/null -w '%{http_code}' "$ORCH_URL$1" || true
  fi
}

verify() { # runs after a restart. Returns non-zero on the first failed check.
  local i code
  echo "   waiting for the service (up to ${VERIFY_SECONDS}s)"
  for ((i = 0; i < VERIFY_SECONDS; i += 3)); do
    code="$(http_code /health token)"
    [ "$code" = 200 ] && break
    sleep 3
  done
  check() { # label, actual, expected
    if [ "$2" = "$3" ]; then echo "   ok    $1"; else echo "   FAIL  $1 (got $2, wanted $3)"; return 1; fi
  }
  $SYSTEMCTL is-active "$UNIT_NAME" >/dev/null || { echo "   FAIL  service is not active"; return 1; }
  echo "   ok    service is active"
  check "/health with the token"          "$(http_code /health token)"        200 || return 1
  check "/health without a token"         "$(http_code /health)"              401 || return 1
  check "/docs is off"                    "$(http_code /docs)"                404 || return 1
  check "/openapi.json is off"            "$(http_code /openapi.json)"        404 || return 1
  check "upload route is present"         "$(http_code /uploads/limits token)" 200 || return 1
  check "queue runner enabled is $EXPECT_QUEUE_RUNNER" "$(health_field queue_runner.enabled)" "$EXPECT_QUEUE_RUNNER" || return 1
}

health_field() { # one dotted field of /health, read with the token, printed as JSON (true/false/null/"text")
  local tok
  tok="$(sed -n 's/^ALIS_ORCH_TOKEN=//p' "$SECRETS_FILE" | head -1)"
  printf 'header = "Authorization: Bearer %s"\n' "$tok" \
    | curl -s -K - -m 10 "$ORCH_URL/health" 2>/dev/null \
    | PYTHONDONTWRITEBYTECODE=1 "$PY" -c '
import json, sys
try:
    node = json.load(sys.stdin)
except ValueError:
    print("unreadable"); raise SystemExit
for key in sys.argv[1].split("."):
    node = node.get(key) if isinstance(node, dict) else None
print(json.dumps(node))' "$1" 2>/dev/null || echo unreadable
}

check_preserved() {
  local failed=0
  compare() {
    if [ "$2" = "$3" ]; then echo "   ok    $1 unchanged"; else echo "   FAIL  $1 changed"; failed=1; fi
  }
  compare "token value"      "$SUM_TOKEN"   "$(token_sum)"
  compare "systemd unit"     "$SUM_UNIT"    "$(sum_of "$UNIT_FILE")"
  compare "config.spark.yaml" "$SUM_CONFIG" "$(sum_of "$TARGET/config/config.spark.yaml")"
  compare "curated index ($KB_COLLECTION)" "$KB_BEFORE" "$(kb_digest)"
  return $failed
}

exclusions_count() { # code tree to parse with, then the list. Prints its entries, or fails.
  PYTHONPATH="$1" PYTHONDONTWRITEBYTECODE=1 "$PY" -c '
import sys
from pathlib import Path
from training.rag.exclusions import parse_manifest
print(len(parse_manifest(Path(sys.argv[1]).read_text())))' "$2" 2>/dev/null
}

check_exclusions() { # the real loader, run from elsewhere, must read this tree's list
  local got
  got="$(cd / && PYTHONPATH="$TARGET" PYTHONDONTWRITEBYTECODE=1 "$PY" -c '
from training.rag.exclusions import load_exclusions
print(len(load_exclusions({})))' 2>/dev/null)" || got=unreadable
  if [ "$got" = "$EXCLUSIONS_COUNT" ]; then echo "   ok    the deployed tree reads $got exclusion entries"
  else echo "   FAIL  the deployed tree reads $got exclusion entries, wanted $EXCLUSIONS_COUNT"; return 1; fi
}

token_sum() { sed -n 's/^ALIS_ORCH_TOKEN=//p' "$SECRETS_FILE" | head -1 | sha256sum | cut -d' ' -f1; }

restore_from() { # a backup archive: code back in place, then restart
  local archive="$1" tmp marker before after current backup_line
  tmp="$(mktemp -d)"
  tar -xzf "$archive" -C "$tmp"
  marker="$TARGET/DEPLOYED_FROM"
  backup_line="$(sed -n 's/^backup //p' "$marker" 2>/dev/null || true)"
  before="$(sed -n 's/^exclusions_before //p' "$marker" 2>/dev/null || true)"
  after="$(sed -n 's/^exclusions_after //p' "$marker" 2>/dev/null || true)"
  sync_tree "$tmp"
  local f   # these aren't part of the sync, so put back exactly what the backup held
  for f in config/active_env DEPLOYED_FROM; do
    if [ -f "$tmp/$f" ]; then cp -p "$tmp/$f" "$TARGET/$f"; else rm -f "$TARGET/$f"; fi
  done
  # The exclusions list is operator-owned corpus policy. Restore it only when this
  # deployment recorded that it installed the list and the operator has not changed it
  # since; otherwise preserve the live list (including when the deploy never touched it).
  if [ "$backup_line" = "$archive" ] && [ -n "$after" ] && [ -n "$before" ]; then
    current="$(sum_of "$TARGET/config/ingest_exclusions.txt")"
    if [ "$current" = "$after" ]; then
      if [ "$before" = absent ]; then rm -f "$TARGET/config/ingest_exclusions.txt"; else cp -p "$tmp/config/ingest_exclusions.txt" "$TARGET/config/ingest_exclusions.txt"; fi
    else
      echo "   preserving operator-modified config/ingest_exclusions.txt"
    fi
  else
    echo "   preserving config/ingest_exclusions.txt (no safe deployment marker)"
  fi
  rm -rf -- "$tmp"
  $SYSTEMCTL restart "$UNIT_NAME"
}

# ---- manual rollback ------------------------------------------------------------------------------
if [ -n "$ROLLBACK" ]; then
  [ -f "$ROLLBACK" ] || die "no such backup: $ROLLBACK"
  tree_ok
  step "Rolling back from $ROLLBACK"
  restore_from "$ROLLBACK"
  echo "Rolled back and restarted. Check: $SYSTEMCTL is-active $UNIT_NAME"
  exit 0
fi

# ---- plan -----------------------------------------------------------------------------------------
[ -n "$SOURCE" ] || die "--source <repo>/orchestrator is required"
SOURCE="$(cd "$SOURCE" && pwd)"
[ -f "$SOURCE/app/server/main.py" ] && [ -f "$SOURCE/config/ingest_exclusions.example.txt" ] || die "$SOURCE isn't the repository's orchestrator directory"
case "$SOURCE/" in "$(cd "$TARGET" && pwd)/"*) die "the source is inside the target" ;; esac
tree_ok
command -v rsync >/dev/null || die "rsync is required"

step "Preflight"
[ -r "$SECRETS_FILE" ] || die "can't read the secrets file: $SECRETS_FILE"
grep -q '^ALIS_ORCH_TOKEN=' "$SECRETS_FILE" || die "no ALIS_ORCH_TOKEN in $SECRETS_FILE"
# A second name would hold a value nothing reads, and a rotation would leave the two different.
if grep -E '^[A-Za-z0-9_]*_ORCH_TOKEN=' "$SECRETS_FILE" | grep -qv '^ALIS_ORCH_TOKEN='; then
  die "$SECRETS_FILE holds the service token under another name too. Keep only ALIS_ORCH_TOKEN"
fi
PYTHONPATH="$SOURCE" PYTHONDONTWRITEBYTECODE=1 "$PY" -c "
import fastapi, uvicorn, qdrant_client, redis, fitz, pdfplumber, ezdxf, yaml, openai
import app.uploads.policy, app.uploads.pipeline, app.orchestrator.queue, training.rag.exclusions
" || die "the running tree's .venv can't import the new code. This script doesn't install packages."
echo "   ok    the existing .venv imports the new code"
if [ -n "$INGEST_EXCLUSIONS_FILE" ]; then
  [ -r "$INGEST_EXCLUSIONS_FILE" ] || die "can't read the exclusion list: $INGEST_EXCLUSIONS_FILE. Nothing was changed."
  EXCLUSIONS_COUNT="$(exclusions_count "$SOURCE" "$INGEST_EXCLUSIONS_FILE")" \
    || die "the exclusion list isn't valid: $INGEST_EXCLUSIONS_FILE. Nothing was changed."
  echo "   ok    exclusion list: $EXCLUSIONS_COUNT entries from $INGEST_EXCLUSIONS_FILE"
elif [ -f "$EXCLUSIONS_TARGET" ]; then
  EXCLUSIONS_COUNT="$(exclusions_count "$SOURCE" "$EXCLUSIONS_TARGET")" \
    || die "the tree's exclusion list isn't valid: $EXCLUSIONS_TARGET. Nothing was changed."
  echo "   ok    keeping the tree's exclusion list: $EXCLUSIONS_COUNT entries"
else
  EXCLUSIONS_COUNT=0
  echo "   note  no exclusion list is configured, so ingest will exclude nothing. See INGEST_EXCLUSIONS_FILE."
fi
SUM_UNIT="$(sum_of "$UNIT_FILE")"; SUM_CONFIG="$(sum_of "$TARGET/config/config.spark.yaml")"
KB_BEFORE="$(kb_digest 2>/dev/null)" || die "can't read the curated index '$KB_COLLECTION' at $QDRANT_URL. Nothing was changed."
echo "   ok    curated index: ${KB_BEFORE%%:*} points"
if ! cmp -s "$SOURCE/uv.lock" "$TARGET/uv.lock"; then
  echo "   note  uv.lock differs from the tree's. The .venv is kept as it is; the import check above is what counts."
fi

COMMIT="${SOURCE_COMMIT:-$(git -C "$SOURCE" rev-parse --short HEAD 2>/dev/null || echo unknown)}"

step "What would change in $TARGET"
PLAN_FILE="$(mktemp)"
trap 'rm -f "$PLAN_FILE"' EXIT
sync_tree "$SOURCE" --dry-run --itemize-changes >"$PLAN_FILE"
awk '!/^\.[dfL]\.\.t/ && !/\/$/ { print "   " $0; count++ } END { if (count == 0) print "   (no file changes)" }' "$PLAN_FILE"
if ! grep -vE '^\.[dfL]\.\.t|/$' "$PLAN_FILE" | grep -q .; then
  if [ "$ALLOW_NOOP" != 1 ]; then
    die "zero-change deployment plan; independently demonstrate file equivalence and set ALLOW_NOOP=1 to acknowledge a no-op"
  fi
  echo "   acknowledged no-op with ALLOW_NOOP=1"
fi

if [ "$APPLY" != 1 ]; then
  echo; echo "Dry run: nothing changed. Run again with --apply to deploy commit $COMMIT."
  exit 0
fi

# ---- apply ----------------------------------------------------------------------------------------
step "Backing up the tree (code, config, and git history; not .venv, data, or logs)"
TS="$(date +%Y%m%d-%H%M%S)"
mkdir -p "$BACKUP_DIR"; chmod 700 "$BACKUP_DIR"
BACKUP="$BACKUP_DIR/orchestrator-$TS.tgz"
tar -czf "$BACKUP" -C "$TARGET" --exclude=./.venv --exclude=./data --exclude=./logs --exclude='__pycache__' .
chmod 600 "$BACKUP"
echo "   $BACKUP ($(du -h "$BACKUP" | cut -f1))"

step "Deploying commit $COMMIT"
SUM_TOKEN="$(token_sum)"
EXCLUSIONS_BEFORE="$(sum_of "$EXCLUSIONS_TARGET")"
deployed=0
if sync_tree "$SOURCE" && { [ -z "$INGEST_EXCLUSIONS_FILE" ] || install -m 640 "$INGEST_EXCLUSIONS_FILE" "$EXCLUSIONS_TARGET"; }; then
  EXCLUSIONS_AFTER="$(sum_of "$EXCLUSIONS_TARGET")"
  printf 'commit %s\ndeployed %s\nbackup %s\nexclusions_before %s\nexclusions_after %s\n' \
    "$COMMIT" "$TS" "$BACKUP" "$EXCLUSIONS_BEFORE" "$EXCLUSIONS_AFTER" > "$TARGET/DEPLOYED_FROM"
  printf '%s\n' "$CONFIG_ENV" > "$TARGET/config/active_env"   # for a unit that doesn't set ALIS_CONFIG
  step "Restarting $UNIT_NAME"
  if $SYSTEMCTL restart "$UNIT_NAME"; then
    step "Verifying"
    if verify && check_preserved && check_exclusions; then deployed=1; fi
  else
    echo "   FAIL  the restart command failed"
  fi
else
  echo "   FAIL  the sync failed partway"
fi
if [ "$deployed" = 1 ]; then
  echo; echo "DEPLOYED $COMMIT. Backup: $BACKUP"
  echo "Roll back with: $0 --rollback $BACKUP --target $TARGET"
  exit 0
fi

step "Deploy failed: rolling back to $BACKUP"
restore_from "$BACKUP" || echo "   FAIL  the rollback itself hit an error: restore by hand from $BACKUP"
sleep 3
$SYSTEMCTL is-active "$UNIT_NAME" >/dev/null && echo "   the previous code is back and the service is active" \
  || echo "   the service is NOT active after rollback: read journalctl -u $UNIT_NAME"
echo "FAILED: nothing new is deployed. Fix the cause and run this again."
exit 1
