#!/usr/bin/env bash
# =============================================================================
# stage-frontend-assets.sh  —  RUN ON THE x86_64 BUILD PC (this machine / WSL)
# -----------------------------------------------------------------------------
# Populates assets-frontend/ with everything the bespoke front-end + BFF need to
# install OFFLINE on the target, so install-frontend.sh pulls NOTHING from the net.
#
# The UI runs node + python directly (no container).
# node_modules/ and dist/ ship inside the
# alis-frontend tree copy, so the only assets staged here are Python wheels.
#
# ARCH: x86_64 ONLY. These wheels match the office front-end PC (x86_64). The Spark
# is ARM64 and has its OWN staging script (stage-spark-assets.sh, run on the Spark).
# =============================================================================
set -euo pipefail
USB_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
FRONTEND_TREE="${FRONTEND_TREE:-$HOME/alis-frontend}"
WHEELS="$USB_ROOT/assets-frontend/wheels"
IMAGES="$USB_ROOT/assets-frontend/images"
mkdir -p "$WHEELS" "$IMAGES"

# BFF runtime deps (the subset install-frontend.sh installs — keep the two in sync).
BFF_DEPS=(fastapi uvicorn httpx pydantic pymupdf pdfplumber ezdxf openai pyyaml qdrant-client redis requests python-multipart cryptography "bcrypt==5.0.0")

TOOLS="$USB_ROOT/assets-frontend/tools"; mkdir -p "$TOOLS"
UV_VERSION="${UV_VERSION:-0.13.7}"; NODE_VERSION="${NODE_VERSION:-v26.13.0}"
UV_TGZ="uv-x86_64-unknown-linux-gnu.tar.gz"; NODE_TGZ="node-${NODE_VERSION}-linux-x64.tar.gz"
echo "[0/2] Offline tools (uv ${UV_VERSION}, Node ${NODE_VERSION}) → $TOOLS"
curl -fsSL -o "$TOOLS/$UV_TGZ" "https://github.com/astral-sh/uv/releases/download/${UV_VERSION}/${UV_TGZ}"
UV_SUM="$(curl -fsSL "https://github.com/astral-sh/uv/releases/download/${UV_VERSION}/${UV_TGZ}.sha256" | cut -d' ' -f1)"
curl -fsSL -o "$TOOLS/$NODE_TGZ" "https://nodejs.org/dist/${NODE_VERSION}/${NODE_TGZ}"
NODE_SUM="$(curl -fsSL "https://nodejs.org/dist/${NODE_VERSION}/SHASUMS256.txt" | grep " ${NODE_TGZ}\$" | cut -d' ' -f1)"
printf '%s  %s\n%s  %s\n' "$UV_SUM" "$UV_TGZ" "$NODE_SUM" "$NODE_TGZ" > "$TOOLS/SHA256SUMS"
( cd "$TOOLS" && sha256sum -c SHA256SUMS ) || { echo "FAIL: tool checksum mismatch"; exit 1; }

echo "[1/2] Python wheels (BFF deps, x86_64) → $WHEELS"
# uv has no `pip download`; use a seeded venv's pip (native x86 download — the build PC
# and the office front-end PC are both x86_64, so native wheels are correct).
PIPENV="$(mktemp -d)/pipenv"
uv venv --seed "$PIPENV" >/dev/null
"$PIPENV/bin/python" -m pip download -d "$WHEELS" "${BFF_DEPS[@]}"
echo "  staged $(find "$WHEELS" -name '*.whl' | wc -l) wheel(s)  ($(du -sh "$WHEELS" | cut -f1))"

echo "[2/2] Docker images (front-end)"
# NONE. The bespoke UI = Vite-built static (vite preview) + FastAPI BFF, both run
# directly via the systemd units (no container).
echo "  none: the UI runs on node and python directly"
: > "$IMAGES/NO-FRONTEND-IMAGES.txt"
echo "  (bespoke UI needs no docker images; see README.txt)" > "$IMAGES/NO-FRONTEND-IMAGES.txt"

echo "DONE. assets-frontend staged (x86_64). Ship node_modules/ + dist/ inside the tree copy."
