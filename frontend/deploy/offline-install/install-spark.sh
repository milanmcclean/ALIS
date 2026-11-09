#!/usr/bin/env bash
# OUT OF DATE (2026-11-05): this kit predates the running compute node and its model plan. Refresh it before any use.
# #############################################################################
# ##  RUN ON THE DGX SPARK (ARM64) ONLY  —  OFFLINE install of the compute    ##
# ##  stack from staged assets-spark/. Pulls NOTHING from the network.        ##
# #############################################################################
# Prereq: assets-spark/ was populated by stage-spark-assets.sh ON A SPARK (ARM64).
# Stands the Spark up per INSTALLATION.md.
# =============================================================================
set -euo pipefail
USB_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DEST="${DEST:-$HOME/alis-orchestrator}"
A="$USB_ROOT/assets-spark"

ARCH="$(uname -m)"
if [ "$ARCH" != "aarch64" ] && [ "$ARCH" != "arm64" ]; then
  echo "REFUSING: this is '$ARCH', not ARM64. install-spark.sh runs ON THE SPARK."
  exit 2
fi
if [ ! -d "$A/models" ] || [ -z "$(ls -A "$A/models" 2>/dev/null)" ]; then
  echo "REFUSING: assets-spark/models is empty — run stage-spark-assets.sh on a Spark first."
  exit 3
fi

echo "[1/6] copy compute tree → $DEST"
mkdir -p "$DEST"; rsync -a --delete --exclude '.git' "$USB_ROOT/alis-orchestrator/" "$DEST/"

echo "[2/6] install Ollama from the staged ARM64 binary (no download)"
tar -C /usr/local -xzf "$A/ollama/ollama-linux-arm64.tgz"
sudo systemctl enable --now ollama 2>/dev/null || (nohup ollama serve >/tmp/ollama.log 2>&1 &)

echo "[3/6] place models into the Ollama store (ZERO pulls)"
mkdir -p "${OLLAMA_MODELS:-$HOME/.ollama/models}"
rsync -a "$A/models/" "${OLLAMA_MODELS:-$HOME/.ollama/models}/"
ollama list || true

echo "[4/6] docker load infra + NeMo OCR NIM (offline)"
for tar in "$A"/images/*.tar; do [ -f "$tar" ] && docker load -i "$tar"; done
# ⚠️ Before relying on NeMo OCR: verify the NIM runs air-gapped (see models.yaml
#    NIM_OFFLINE_CAVEAT). If not, set the parser to Qwen-VL-only and skip the NIM.

echo "[5/6] offline Python deps from staged ARM64 wheels"
if [ ! -d "$DEST/.venv" ]; then uv venv "$DEST/.venv"; fi
uv pip install --python "$DEST/.venv/bin/python" --no-index --find-links "$A/wheels" \
  -r <(cd "$DEST" && uv pip compile pyproject.toml 2>/dev/null || cat "$DEST/pyproject.toml")

echo "[6/6] stand up per INSTALLATION.md"
echo "   - vLLM serve commands: compute/serving/vllm_production/generate_serve_commands.py"
echo "   - Qdrant+Redis: compute/containers/docker-compose.yml (docker compose up -d)"
echo "   - orchestrator unit: sed ALIS_CONFIG=local -> spark, enable"
echo "   - fill config/config.spark.yaml endpoints + gateway (FILL_AT_DEPLOY)"
echo "OFFLINE base install complete. Finish per INSTALLATION.md."
