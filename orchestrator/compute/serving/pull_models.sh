#!/usr/bin/env bash
# Ollama bring-up: pull every model declared in compute/models.yaml. Run ON THE SPARK after
# installing Ollama. Reads the manifest with the tree's Python (PY env var, default .venv).
# `ollama pull` is idempotent — safe to re-run. Does NOT run on the PC bench.
set -euo pipefail
COMPUTE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"   # compute/
MANIFEST="$COMPUTE_DIR/models.yaml"
PY="${PY:-python3}"

[ -f "$MANIFEST" ] || { echo "FATAL: $MANIFEST missing"; exit 1; }
command -v ollama >/dev/null 2>&1 || { echo "FATAL: ollama not installed (see ollama_bringup.md)"; exit 1; }

mapfile -t TAGS < <("$PY" - "$MANIFEST" <<'PYEOF'
import sys, yaml
m = yaml.safe_load(open(sys.argv[1]))
for key, spec in m["models"].items():
    print(spec["ollama_tag"])
PYEOF
)

echo "pulling ${#TAGS[@]} models from $MANIFEST ..."
for t in "${TAGS[@]}"; do
  echo "==> ollama pull $t"
  ollama pull "$t"
done
echo "done. confirm: curl http://localhost:11434/v1/models"
