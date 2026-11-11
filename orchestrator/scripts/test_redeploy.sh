#!/usr/bin/env bash
# Prove redeploy-orchestrator.sh on a throwaway copy: nothing here touches a running service.
#
# A stand-in systemctl runs the copy on a spare port. BASE_TREE is the older running tree to copy, so
# this is a pre-redeploy check: after a redeploy, that tree already has the new code.
#
#   BASE_TREE=~/alis-orchestrator VENV=~/alis-orchestrator/.venv KB_COLLECTION=alis_kb_test scripts/test_redeploy.sh
#
# REDEPLOY_TEST_LIST names a real exclusion list to carry through as well. Its contents are never printed.
#
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VENV="${VENV:-$HERE/.venv}"
T="$(mktemp -d "${TMPDIR:-/tmp}/alis-redeploy.XXXXXX")"
PORT="${REDEPLOY_TEST_PORT:-8296}"
fail=0
ok()  { echo "  [PASS] $1"; }
bad() { echo "  [FAIL] $1"; fail=1; }
is()  { if [ "$2" = "$3" ]; then ok "$1"; else bad "$1 (got '$2', wanted '$3')"; fi; }

QDRANT="http://127.0.0.1:6333"
SEEDED=""
cleanup() {
  [ -f "$T/pid" ] && kill "$(cat "$T/pid")" 2>/dev/null
  # Only ever a collection this run created.
  [ -n "$SEEDED" ] && curl -s -m 10 -o /dev/null -X DELETE "$QDRANT/collections/$SEEDED"
  rm -rf -- "$T"
}
trap cleanup EXIT

sha() { if command -v sha256sum >/dev/null; then sha256sum "$1" | cut -d' ' -f1; else shasum -a 256 "$1" | cut -d' ' -f1; fi; }
fingerprint() { (cd "$T/target" && find . -path ./.venv -prune -o -type f -not -name '*.pyc' -print0 | sort -z | xargs -0 cat | { command -v sha256sum >/dev/null && sha256sum || shasum -a 256; }); }

echo "=== test_redeploy ==="
# The redeploy refuses to run without its index, so the test brings its own if there isn't one.
if [ -n "${KB_COLLECTION:-}" ] && [ "$(curl -s -m 10 -o /dev/null -w '%{http_code}' "$QDRANT/collections/$KB_COLLECTION")" = 404 ]; then
  SEEDED="$KB_COLLECTION"
  curl -s -m 10 -o /dev/null -X PUT "$QDRANT/collections/$SEEDED" -H 'Content-Type: application/json' \
    -d '{"vectors":{"size":768,"distance":"Cosine"}}'
  "$VENV/bin/python" -c 'import json;print(json.dumps({"points":[{"id":i,"vector":[0.1*i]*768,"payload":{"source":"fixture"}} for i in range(1,4)]}))' \
    | curl -s -m 10 -o /dev/null -X PUT "$QDRANT/collections/$SEEDED/points?wait=true" -H 'Content-Type: application/json' -d @-
fi
mkdir -p "$T/target" "$T/bin" "$T/secrets" "$T/units"
[ -n "${BASE_TREE:-}" ] || { echo "set BASE_TREE to the older running tree"; exit 2; }
tar -C "$BASE_TREE" --exclude=./.venv --exclude=./data --exclude=./logs --exclude='__pycache__' -cf - . | tar -x -C "$T/target"
ln -s "$VENV" "$T/target/.venv"
mkdir -p "$T/target/data/qdrant" "$T/target/logs"
echo "index bytes" > "$T/target/data/qdrant/sentinel"
# Deployment-local control-plane files must survive an orchestrator code sync.
printf 'deployment-local\n' > "$T/target/config/config.local.yaml"
printf 'deployment-model-manifest\n' > "$T/target/compute/models.yaml"
printf 'deployment-compose\n' > "$T/target/compute/containers/docker-compose.yml"
printf 'deployment-unit\n' > "$T/target/compute/systemd/alis-orchestrator.service"
TOKEN="$("$VENV/bin/python" -c 'import secrets;print(secrets.token_urlsafe(32))')"
printf 'ALIS_ORCH_TOKEN=%s\n' "$TOKEN" > "$T/secrets/secrets.env"; chmod 600 "$T/secrets/secrets.env"
echo "[Service]" > "$T/units/unit.service"

# The deployment's own config: must survive, whatever the repo ships.
if [ -n "${KB_COLLECTION:-}" ]; then BACKEND=qdrant; else BACKEND=stub; fi
cat > "$T/target/config/config.spark.yaml" <<YAML
environment: spark
# deployment-specific value that must be preserved
source_root: "$T/source"
model_endpoint: "http://127.0.0.1:9/v1"
model_name: "none"
embedding_backend: "hash"
embedding_endpoint: "http://127.0.0.1:9/v1"
embedding_model: "none"
embedding_dim: 768
vector_store_backend: "$BACKEND"
vector_store_url: "http://127.0.0.1:6333"
vector_store_collection: "${KB_COLLECTION:-unused}"
vision_backend: "stub"
queue_backend: "memory"
secrets_path: "$T/secrets/secrets.env"
paths:
  logs: "logs"
YAML

# The stand-in for systemctl: runs the copy on the spare port.
cat > "$T/bin/fake-systemctl" <<EOS
#!/usr/bin/env bash
case "\$1" in
  restart)
    if [ -f "$T/fail-next-restart" ]; then rm -f "$T/fail-next-restart"; exit 1; fi
    [ -f "$T/pid" ] && kill "\$(cat "$T/pid")" 2>/dev/null; sleep 1
    cd "$T/target"
    env ALIS_CONFIG=spark PYTHONPATH="$T/target" PYTHONDONTWRITEBYTECODE=1 nohup "$T/target/.venv/bin/python" -m uvicorn app.server.main:app --host 127.0.0.1 --port $PORT --log-level warning >> "$T/server.log" 2>&1 &
    echo \$! > "$T/pid"
    ;;
  is-active) kill -0 "\$(cat "$T/pid")" 2>/dev/null ;;
esac
EOS
chmod +x "$T/bin/fake-systemctl"

export SYSTEMCTL="$T/bin/fake-systemctl" UNIT_NAME=fake UNIT_FILE="$T/units/unit.service" ORCH_URL="http://127.0.0.1:$PORT"
export SECRETS_FILE="$T/secrets/secrets.env" BACKUP_DIR="$T/backups" VERIFY_SECONDS=45 KB_COLLECTION="${KB_COLLECTION:-}"
export SOURCE_COMMIT=test-commit CONFIG_ENV=spark
SCRIPT="$HERE/deploy/redeploy-orchestrator.sh"

# The deployment's exclusion list, outside the repository, with a synthetic document to prove it's honored.
mkdir -p "$T/source/Org"
"$VENV/bin/python" - "$T/source/Org" <<'PY'
import fitz, sys
for name in ("removed", "keep"):
    d = fitz.open(); d.new_page().insert_text((72, 72), f"The {name} document, with enough words to read. " * 8, fontsize=9); d.save(f"{sys.argv[1]}/{name}.pdf"); d.close()
PY
{ printf 'file %s\n' "$(sha "$T/source/Org/removed.pdf")"; [ -z "${REDEPLOY_TEST_LIST:-}" ] || cat "$REDEPLOY_TEST_LIST"; } > "$T/list.txt"
list_entries="$(grep -cE '^(file|path) ' "$T/list.txt")"
printf 'INGEST_EXCLUSIONS_FILE=%s\n' "$T/list.txt" > "$T/deploy.config"
target_list="$T/target/config/ingest_exclusions.txt"
code() { curl -s -m 5 -o /dev/null -w '%{http_code}' -H "Authorization: Bearer ${2:-none}" "$ORCH_URL$1"; }

"$T/bin/fake-systemctl" restart; for _ in $(seq 1 30); do [ "$(code /health "$TOKEN")" = 200 ] && break; sleep 1; done
is "the old code is running" "$(code /health "$TOKEN")" 200

echo "-- dry run --"
before="$(fingerprint)"
out="$("$SCRIPT" --source "$HERE" --target "$T/target" --deploy-config "$T/deploy.config" 2>&1)"; rc=$?
is "dry run exits 0" "$rc" 0
case "$out" in *"exclusion list: $list_entries entries from $T/list.txt"*) ok "the dry run reads the list from the deploy config" ;; *) bad "dry run didn't report the list" ;; esac
is "dry run changes nothing" "$(fingerprint)" "$before"
case "$out" in *"Dry run: nothing changed"*) ok "dry run says so" ;; *) bad "dry run message: $out" ;; esac
case "$out" in *"$TOKEN"*) bad "the token appeared in output" ;; *) ok "the token stays out of the output" ;; esac
cp -p "$SECRETS_FILE" "$T/secrets.keep"; echo "OLD""_ORCH_TOKEN=$TOKEN" >> "$SECRETS_FILE"
out="$("$SCRIPT" --source "$HERE" --target "$T/target" --deploy-config "$T/deploy.config" 2>&1)"; rc=$?
[ "$rc" != 0 ] && ok "the token under a second name stops it" || bad "a second token name did not stop it"
case "$out" in *"Keep only ALIS_ORCH_TOKEN"*) ok "and says which to keep" ;; *) bad "second name message: $out" ;; esac
cp -p "$T/secrets.keep" "$SECRETS_FILE"
if [ -n "${KB_COLLECTION:-}" ]; then
  before="$(fingerprint)"
  out="$(KB_COLLECTION=alis_no_such_collection_test "$SCRIPT" --source "$HERE" --target "$T/target" 2>&1)"; rc=$?
  [ "$rc" != 0 ] && ok "a missing index stops it" || bad "a missing index did not stop it"
  case "$out" in *"can't read the curated index"*"Nothing was changed"*) ok "plainly" ;; *) bad "missing index message: $out" ;; esac
  case "$out" in *Traceback*) bad "a missing index printed a traceback" ;; *) ok "with no traceback" ;; esac
  is "and changes nothing" "$(fingerprint)" "$before"
fi

echo "-- a bad exclusion list changes nothing --"
before="$(fingerprint)"
printf 'INGEST_EXCLUSIONS_FILE=%s\n' "$T/no-such-list.txt" > "$T/missing.config"
out="$("$SCRIPT" --source "$HERE" --target "$T/target" --deploy-config "$T/missing.config" --apply 2>&1)"; rc=$?
[ "$rc" != 0 ] && ok "a missing list stops it" || bad "a missing list did not stop it"
case "$out" in *"can't read the exclusion list"*"Nothing was changed"*) ok "plainly" ;; *) bad "missing list message" ;; esac
echo "not a hash line" > "$T/bad-list.txt"
printf 'INGEST_EXCLUSIONS_FILE=%s\n' "$T/bad-list.txt" > "$T/bad.config"
out="$("$SCRIPT" --source "$HERE" --target "$T/target" --deploy-config "$T/bad.config" --apply 2>&1)"; rc=$?
[ "$rc" != 0 ] && ok "a malformed list stops it" || bad "a malformed list did not stop it"
case "$out" in *"exclusion list isn't valid"*"Nothing was changed"*) ok "plainly" ;; *) bad "malformed list message" ;; esac
is "and neither changes anything" "$(fingerprint)" "$before"

echo "-- apply --"
config_before="$(sha "$T/target/config/config.spark.yaml")"
pipeline_before="$([ -f "$T/target/app/uploads/pipeline.py" ] && echo present || echo gone)"
out="$("$SCRIPT" --source "$HERE" --target "$T/target" --deploy-config "$T/deploy.config" --apply 2>&1)"; rc=$?
is "apply exits 0" "$rc" 0
[ "$rc" = 0 ] || echo "$out" | tail -25
case "$out" in *"$TOKEN"*) bad "the token appeared in output" ;; *) ok "the token stays out of the output" ;; esac
is "upload route now answers" "$(code /uploads/limits "$TOKEN")" 200
is "/docs is now off" "$(code /docs)" 404
case "$out" in *"ok    queue runner enabled is false"*) ok "the verification read the runner flag off /health" ;; *) bad "the verification did not check the runner flag: $out" ;; esac
is "the new code is on disk" "$(cmp -s "$HERE/app/uploads/pipeline.py" "$T/target/app/uploads/pipeline.py" && echo same)" same
is "the list from the deploy config is installed" "$(cmp -s "$T/list.txt" "$target_list" && echo same)" same
case "$out" in *"the deployed tree reads $list_entries exclusion entries"*) ok "the deployed code reads it, checked during the deploy" ;; *) bad "the deploy didn't check the list" ;; esac
is "the repository's example isn't what's in force" "$(cmp -s "$HERE/config/ingest_exclusions.example.txt" "$target_list" && echo same || echo different)" different
ingest_out="$(cd / && ALIS_CONFIG=spark PYTHONPATH="$T/target" PYTHONDONTWRITEBYTECODE=1 "$T/target/.venv/bin/python" "$T/target/scripts/ingest_corpus.py" --full --dry-run --json 2>/dev/null)"
excluded="$(printf '%s' "$ingest_out" | "$VENV/bin/python" -c 'import json,sys; s=json.load(sys.stdin); print(sorted(e["relpath"] for e in s["files_excluded"]), sorted(s["files_ingested"]))' 2>/dev/null)"
is "the real ingest honors it from another directory" "$excluded" "['Org/removed.pdf'] ['Org/keep.pdf']"
is "the deployment's config is preserved" "$(sha "$T/target/config/config.spark.yaml")" "$config_before"
is "deployment-local config is preserved" "$(cat "$T/target/config/config.local.yaml")" "deployment-local"
is "deployment model manifest is preserved" "$(cat "$T/target/compute/models.yaml")" "deployment-model-manifest"
is "deployment compose file is preserved" "$(cat "$T/target/compute/containers/docker-compose.yml")" "deployment-compose"
is "deployment source-tree unit is preserved" "$(cat "$T/target/compute/systemd/alis-orchestrator.service")" "deployment-unit"
is "the service loads the deployment's config, with the unit untouched" "$(cat "$T/target/config/active_env")" spark
is "the token value is unchanged, under the neutral key" "$(sed -n 's/^ALIS_ORCH_TOKEN=//p' "$T/secrets/secrets.env")" "$TOKEN"
is "data/ is preserved" "$(cat "$T/target/data/qdrant/sentinel")" "index bytes"
is "the .venv link is preserved" "$(readlink "$T/target/.venv")" "$VENV"
[ -s "$T/target/DEPLOYED_FROM" ] && ok "DEPLOYED_FROM records the commit" || bad "DEPLOYED_FROM missing"
backup="$(ls "$T"/backups/*.tgz | tail -1)"
listing="$(tar -tzf "$backup")"
case "$listing" in *config/config.spark.yaml*) ok "the backup holds the config" ;; *) bad "backup lacks config" ;; esac
case "$listing" in *./data/*|*./.venv/*) bad "the backup picked up data or .venv" ;; *) ok "the backup leaves out data and .venv" ;; esac
is "the backup is private" "$(stat -c %a "$backup" 2>/dev/null || stat -f %Lp "$backup")" 600

echo "-- a bad deploy rolls itself back --"
broken="$T/broken"; mkdir -p "$broken"; tar -C "$HERE" --exclude=.venv --exclude=logs --exclude=data --exclude='__pycache__' -cf - . | tar -x -C "$broken"
cat >> "$broken/app/server/main.py" <<'PY'

raise RuntimeError("deliberately broken deploy")
PY
good_main="$(sha "$T/target/app/server/main.py")"
out="$(VERIFY_SECONDS=9 "$SCRIPT" --source "$broken" --target "$T/target" --apply 2>&1)"; rc=$?
is "a failed deploy exits non-zero" "$([ "$rc" != 0 ] && echo nonzero)" nonzero
case "$out" in *"rolling back"*) ok "it rolled back" ;; *) bad "no rollback message: $out" ;; esac
is "the previous code is back on disk" "$(sha "$T/target/app/server/main.py")" "$good_main"
for _ in $(seq 1 30); do [ "$(code /health "$TOKEN")" = 200 ] && break; sleep 1; done
is "the service answers again" "$(code /health "$TOKEN")" 200

echo "-- a failed restart command rolls back too --"
touch "$T/fail-next-restart"
out="$("$SCRIPT" --source "$broken" --target "$T/target" --apply 2>&1)"; rc=$?
is "a failed restart exits non-zero" "$([ "$rc" != 0 ] && echo nonzero)" nonzero
case "$out" in *"the restart command failed"*"rolling back"*) ok "it reported the failure and rolled back" ;; *) bad "restart failure not handled: $out" ;; esac
is "the previous code is back after that too" "$(sha "$T/target/app/server/main.py")" "$good_main"
for _ in $(seq 1 30); do [ "$(code /health "$TOKEN")" = 200 ] && break; sleep 1; done
is "and the service answers" "$(code /health "$TOKEN")" 200
is "the installed list survives both failed deploys, with no list named" "$(cmp -s "$T/list.txt" "$target_list" && echo same)" same

echo "-- a redeploy with no list named keeps the tree's --"
out="$("$SCRIPT" --source "$HERE" --target "$T/target" 2>&1)"; rc=$?
case "$out" in *"keeping the tree's exclusion list: $list_entries entries"*) ok "it says so" ;; *) bad "it didn't report the tree's list" ;; esac

echo "-- manual rollback --"
out="$("$SCRIPT" --rollback "$backup" --target "$T/target" 2>&1)"; rc=$?
is "rollback exits 0" "$rc" 0
is "the original code is back" "$([ -f "$T/target/app/uploads/pipeline.py" ] && echo present || echo gone)" "$pipeline_before"
for _ in $(seq 1 30); do [ "$(code /health "$TOKEN")" = 200 ] && break; sleep 1; done
is "the original service answers" "$(code /health "$TOKEN")" 200
is "the list goes back to how the backup held it" "$([ -f "$target_list" ] && echo present || echo absent)" "$(tar -tzf "$backup" | grep -q 'config/ingest_exclusions.txt$' && echo present || echo absent)"

echo "-- a deploy that expects the runner on is refused by its own verification --"
good_main="$(sha "$T/target/app/server/main.py")"
out="$(EXPECT_QUEUE_RUNNER=true VERIFY_SECONDS=9 "$SCRIPT" --source "$HERE" --target "$T/target" --deploy-config "$T/deploy.config" --apply 2>&1)"; rc=$?
is "it exits non-zero" "$([ "$rc" != 0 ] && echo nonzero)" nonzero
case "$out" in *"FAIL  queue runner enabled is true (got false, wanted true)"*"rolling back"*) ok "it names the flag and rolls back" ;; *) bad "runner expectation not enforced: $out" ;; esac
is "the previous code is back" "$(sha "$T/target/app/server/main.py")" "$good_main"
for _ in $(seq 1 30); do [ "$(code /health "$TOKEN")" = 200 ] && break; sleep 1; done
is "and the service answers" "$(code /health "$TOKEN")" 200

echo
if [ "$fail" = 0 ]; then echo "=== test_redeploy: PASS ==="; else echo "=== test_redeploy: FAIL ==="; tail -5 "$T/server.log"; fi
exit $fail
