#!/usr/bin/env bash
# Owner-gated live-service suites. These are NOT the default release path.
#
# AUD-019 / AUD-022: this script never infers safety from a Redis database number,
# never writes config into the source tree, and never defaults to the live ALIS
# Redis URL or the curated mcclean_kb collection.
#
# Required environment (all of them):
#   ALIS_ALLOW_LIVE_STORAGE=owner-confirmed
#   ALIS_REDIS_TEST_URL=redis://127.0.0.1:<disposable-port>/0
#   ALIS_QDRANT_TEST_URL=http://127.0.0.1:<disposable-port>
#   ALIS_KB_COLLECTION=alis_qe_<unique>     # never mcclean_kb / alis_kb
#
# Model-backed suites additionally need a reachable model endpoint in the
# generated isolated config. Prefer the disposable Redis/Qdrant tests instead:
#   uv run python scripts/test_queue_redis_ephemeral.py
#   uv run python scripts/test_qdrant_ephemeral.py
set -uo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
PY="${VENV:-.venv}/bin/python"
export PYTHONPATH=. PYTHONDONTWRITEBYTECODE=1

if [ "${ALIS_ALLOW_LIVE_STORAGE:-}" != "owner-confirmed" ]; then
  echo "[FAIL] live storage suites are owner-gated."
  echo "Set ALIS_ALLOW_LIVE_STORAGE=owner-confirmed and pass disposable Redis/Qdrant URLs."
  echo "Database 15 on the production Redis server is not isolation."
  echo "Default release qualification uses scripts/test_queue_redis_ephemeral.py instead."
  exit 2
fi
if [ -z "${ALIS_REDIS_TEST_URL:-}" ] || [ -z "${ALIS_QDRANT_TEST_URL:-}" ] || [ -z "${ALIS_KB_COLLECTION:-}" ]; then
  echo "[FAIL] ALIS_REDIS_TEST_URL, ALIS_QDRANT_TEST_URL, and ALIS_KB_COLLECTION are required."
  echo "Do not point these at production Spark Redis/Qdrant."
  exit 2
fi
case "$ALIS_KB_COLLECTION" in
  mcclean_kb|alis_kb)
    echo "[FAIL] refusing production collection name: $ALIS_KB_COLLECTION"
    exit 2
    ;;
esac
case "$ALIS_REDIS_TEST_URL" in
  redis://127.0.0.1:*|redis://localhost:*|redis://[::1]:*)
    ;;
  *)
    echo "[FAIL] ALIS_REDIS_TEST_URL must be a loopback redis:// URL, got $ALIS_REDIS_TEST_URL"
    exit 2
    ;;
esac

TMP="$(mktemp -d /tmp/alis-live-XXXXXX)"
trap 'rm -rf "$TMP"' EXIT
export ALIS_CONFIG_PATH="$TMP/config.livetest.yaml"
export ALIS_IGNORE_DEPLOY_OVERLAY=1

EVERYDAY_MODEL="${EVERYDAY_MODEL:-qwen3:30b-a3b-instruct-2507-q8_0}"
VISION_MODEL="${VISION_MODEL:-qwen3-vl:32b-instruct-q8_0}"
EMBED_MODEL="${EMBED_MODEL:-nomic-embed-text:latest}"

sed -E "s#http://localhost:1234/v1#http://localhost:11434/v1#; s#^model_name:.*#model_name: \"$EVERYDAY_MODEL\"#; \
s#^embedding_model:.*#embedding_model: \"$EMBED_MODEL\"#; s#^vision_model_name:.*#vision_model_name: \"$VISION_MODEL\"#; \
s#^queue_url:.*#queue_url: \"$ALIS_REDIS_TEST_URL\"#; \
s#^queue_backend:.*#queue_backend: \"redis\"#; \
s#^vector_store_url:.*#vector_store_url: \"$ALIS_QDRANT_TEST_URL\"#; \
s#^vector_store_backend:.*#vector_store_backend: \"qdrant\"#" \
  config/config.local.yaml > "$ALIS_CONFIG_PATH"
printf '\nvector_store_collection: "%s"\n' "$ALIS_KB_COLLECTION" >> "$ALIS_CONFIG_PATH"

fail=0
run() {
  local log; log="$(mktemp "$TMP/log.XXXX")"
  if ALIS_CONFIG_PATH="$ALIS_CONFIG_PATH" timeout 900 "$PY" "scripts/$1.py" >"$log" 2>&1; then
    echo "  ok    $1"
  else
    echo "  FAIL  $1"; tail -15 "$log"; fail=1
  fi
}

echo "live suites using isolated config $ALIS_CONFIG_PATH"
echo "Redis=$ALIS_REDIS_TEST_URL Qdrant=$ALIS_QDRANT_TEST_URL collection=$ALIS_KB_COLLECTION"
echo "test_queue_real.py is retired (AUD-019); not invoked."
for t in test_agent_core test_orchestrator test_task_agents test_rag_real; do
  run "$t"
done
exit $fail
