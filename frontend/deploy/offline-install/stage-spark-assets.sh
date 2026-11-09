#!/usr/bin/env bash
# OUT OF DATE (2026-11-05): this kit predates the running compute node and its model plan. Refresh it before any use.
# #############################################################################
# ##  RUN ON THE DGX SPARK (ARM64 / aarch64) ONLY  —  NOT on the x86_64 PC.  ##
# ##  Arch mismatch (x86 wheels/binaries/images on the ARM Spark) is the     ##
# ##  #1 offline-install failure mode. This script REFUSES to run on x86.    ##
# #############################################################################
# stage-spark-assets.sh — populate assets-spark/ with ARM64 assets so install-spark.sh
# installs the whole Spark stack OFFLINE (zero network pulls on the sealed box).
# =============================================================================
set -euo pipefail
USB_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SPARK_TREE="${SPARK_TREE:-$USB_ROOT/alis-orchestrator}"
A="$USB_ROOT/assets-spark"
MODELS_YAML="$SPARK_TREE/compute/models.yaml"

# --- ARCH GUARD (hard stop on non-ARM) ---------------------------------------
ARCH="$(uname -m)"
if [ "$ARCH" != "aarch64" ] && [ "$ARCH" != "arm64" ]; then
  echo "REFUSING: this is '$ARCH', not ARM64. Run stage-spark-assets.sh ON THE SPARK."
  exit 2
fi
mkdir -p "$A"/{ollama,models,wheels,images}

echo "[1/5] Ollama ARM64 binary → assets-spark/ollama/"
# Stage the ARM64 Ollama install tarball (verify version at deploy).
curl -fsSL https://ollama.com/download/ollama-linux-arm64.tgz -o "$A/ollama/ollama-linux-arm64.tgz"

echo "[2/5] Pull the finalized LLM stack (Ollama-served roles from models.yaml; NO 235B)"
# Derive ollama tags from the manifest so this list can NEVER drift from models.yaml.
# Only roles whose serving.engine is ollama/vllm (NIM models are handled in [4]).
mapfile -t TAGS < <(python3 - "$MODELS_YAML" <<'PY'
import sys, yaml
m = yaml.safe_load(open(sys.argv[1]))
for role, spec in m["models"].items():
    eng = (spec.get("serving") or {}).get("engine", "vllm")
    tag = spec.get("ollama_tag")
    if eng != "nim" and tag:
        print(tag)
PY
)
echo "  tags: ${TAGS[*]}"
for t in "${TAGS[@]}"; do echo "  ollama pull $t"; ollama pull "$t"; done
echo "[3/5] Snapshot the Ollama model store → assets-spark/models/"
rsync -a "${OLLAMA_MODELS:-$HOME/.ollama/models}/" "$A/models/"

echo "[4/5] NeMo Retriever OCR NIM container + Spark service images → assets-spark/images/"
# NeMo OCR is a NIM MICROSERVICE (NGC container), NOT an ollama pull. Pull then save.
# ⚠️ OFFLINE CAVEAT: confirm the NIM runs air-gapped (cached license, telemetry off) — see
#    models.yaml NIM_OFFLINE_CAVEAT. If it can't run sealed, drop it and use Qwen-VL alone.
NIM_IMG="$(python3 -c "import yaml;print(yaml.safe_load(open('$MODELS_YAML'))['models']['vision_ocr']['nim_image'])")"
docker pull "$NIM_IMG" && docker save "$NIM_IMG" -o "$A/images/nemoretriever-ocr-nim.tar"
# Spark infra services (Qdrant + Redis) for RAG.
docker pull qdrant/qdrant:v1.13.6 && docker save qdrant/qdrant:v1.13.6 -o "$A/images/qdrant.tar"
docker pull redis:7-alpine       && docker save redis:7-alpine       -o "$A/images/redis.tar"

echo "[5/5] ARM64 Python wheels → assets-spark/wheels/"
# uv has no `pip download`; use a seeded venv's pip. Running ON THE SPARK (ARM64), a
# NATIVE pip download produces aarch64 wheels — correct for the target by construction.
PIPENV="$(mktemp -d)/pipenv"
uv venv --seed "$PIPENV" >/dev/null
"$PIPENV/bin/python" -m pip download -d "$A/wheels" \
  -r <(cd "$SPARK_TREE" && uv pip compile pyproject.toml 2>/dev/null || \
       python3 -c "import tomllib;print('\n'.join(tomllib.load(open('$SPARK_TREE/pyproject.toml','rb'))['project']['dependencies']))")

echo "DONE (ARM64). assets-spark staged. FLUX image weights are license-gated — stage separately."
