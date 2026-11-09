#!/usr/bin/env bash
# =============================================================================
# install-frontend.sh  —  install of the ALIS front-end on the office x86_64 PC (WSL2).
# Offline by default: pulls NOTHING from the network. Run from the USB root.
# Invoked by INSTALL-frontend.bat (Windows double-click) or directly in WSL.
#
# Options, as environment variables:
#   ORCH_URL               the orchestrator, ending in :8200
#   DEST                   install path. A re-install keeps DEST/.venv and the BFF database.
#   RUN_USER               the account that owns the install and runs the services. Needed only
#                          when this script runs as root, for example through `wsl -u root`.
#   USE_INSTALLED_TOOLS=1  use the uv and Node already on this machine, not the kit's copies.
#   ONLINE=1               fetch wheels and npm packages from the internet, at the versions the
#                          tree locks, for a machine that has internet and no full kit.
#   START=0                install without starting. Without a service token this is automatic,
#                          because the BFF refuses to start without one.
# =============================================================================
set -euo pipefail
USB_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
RUN_USER="${RUN_USER:-$(id -un)}"
RUN_HOME="$(getent passwd "$RUN_USER" | cut -d: -f6)"
DEST="${DEST:-$RUN_HOME/alis-frontend}"
WHEELS="$USB_ROOT/assets-frontend/wheels"
TOOLS="$USB_ROOT/assets-frontend/tools"
NODE_DIR=/usr/local/lib/alis-node
ENV_FILE=/etc/alis/uiapi.env
SUDO=sudo; [ "$(id -u)" = 0 ] && SUDO=
export PATH="/usr/local/bin:$RUN_HOME/.local/bin:$PATH"
# as_user: run as the install's owner, so a run as root leaves nothing owned by root in the tree.
as_user() { if [ "$(id -un)" = "$RUN_USER" ]; then "$@"; else runuser -u "$RUN_USER" -- env HOME="$RUN_HOME" PATH="$PATH" "$@"; fi; }
ORCH_URL="${ORCH_URL:-http://FILL_AT_DEPLOY:8200}"   # the orchestrator on the Spark's office LAN address
case "$ORCH_URL" in
  *:11434*) echo "FAIL: ORCH_URL points at Ollama (:11434). The BFF must use the orchestrator on :8200."; exit 1 ;;
  *:8200|*:8200/) ;;
  *) echo "FAIL: ORCH_URL must end in :8200 (got: $ORCH_URL)."; exit 1 ;;
esac

echo "== ALIS front-end install =="
echo "   source : $USB_ROOT/alis-frontend"
echo "   dest   : $DEST"
echo "   orch   : $ORCH_URL  (Spark orchestrator; FILL_AT_DEPLOY until set)"

# 0) preflight + offline tools (uv, Node). Nothing is downloaded.
echo "[0/4] preflight + offline tools"
[ "$(uname -m)" = "x86_64" ] || { echo "FAIL: this kit is x86-64 only (got $(uname -m))."; exit 1; }
[ -d /run/systemd/system ] || { echo "FAIL: systemd isn't running in WSL. Set [boot] systemd=true in /etc/wsl.conf, then wsl --shutdown."; exit 1; }
if [ "${USE_INSTALLED_TOOLS:-0}" = 1 ]; then
  command -v uv >/dev/null && command -v node >/dev/null || { echo "FAIL: USE_INSTALLED_TOOLS=1 needs uv and node on PATH."; exit 1; }
else
  ( cd "$TOOLS" && sha256sum -c SHA256SUMS --quiet ) || { echo "FAIL: tool checksums don't match. The USB copy may be damaged."; exit 1; }
  $SUDO tar -xzf "$TOOLS"/uv-x86_64-unknown-linux-gnu.tar.gz -C /usr/local/bin --strip-components=1
  $SUDO rm -rf "$NODE_DIR" && $SUDO mkdir -p "$NODE_DIR"
  $SUDO tar -xzf "$TOOLS"/node-*-linux-x64.tar.gz -C "$NODE_DIR" --strip-components=1
  for b in node npm npx; do $SUDO ln -sf "$NODE_DIR/bin/$b" "/usr/local/bin/$b"; done
fi
echo "   uv: $(uv --version)   node: $(node --version)"

# 1) copy the tree. The kit's copy includes node_modules/ + dist/, so no npm install or build is needed.
# The BFF database (app-ui/server/data) and .venv are never copied or deleted: a fresh install starts
# empty, and a re-install keeps its users and its Python.
echo "[1/4] copy front-end tree"
as_user mkdir -p "$DEST"
KEEP=(--exclude .git --exclude .venv --exclude app-ui/server/data)
for d in app-ui/node_modules app-ui/dist; do [ -e "$USB_ROOT/alis-frontend/$d" ] || KEEP+=(--exclude "$d"); done
if command -v rsync >/dev/null; then
  as_user rsync -a --delete "${KEEP[@]}" "$USB_ROOT/alis-frontend/" "$DEST/"
else
  echo "   rsync not present; using tar (no stale-file removal on a re-install)"
  as_user tar -C "$USB_ROOT/alis-frontend" "${KEEP[@]}" -cf - . | as_user tar -C "$DEST" -xf -
fi
if [ "${ONLINE:-0}" = 1 ] && [ ! -e "$DEST/app-ui/node_modules" ]; then
  ( cd "$DEST/app-ui" && as_user npm ci --no-audit --no-fund --loglevel=error )
fi
# Keep existing user data. Never copy it from the kit. Tighten modes if a previous
# install left the database world-writable (live Dell was observed at 777 on ext4).
DATA_DIR="$DEST/app-ui/server/data"
as_user mkdir -m 700 -p "$DATA_DIR"
as_user chmod 700 "$DATA_DIR" || true
as_user find "$DATA_DIR" -maxdepth 1 -type f \( -name 'uiapi.db' -o -name 'uiapi.db-wal' -o -name 'uiapi.db-shm' -o -name 'uiapi.db-journal' \) -exec chmod 600 {} \; || true

# 2) Python deps for the BFF. The kit's wheels are built for Python 3.12, whatever the distro's own
# python3 is, so the venv is 3.12: an existing one is kept, and a new one never uses the system Python.
echo "[2/4] Python deps (BFF)"
[ "${ONLINE:-0}" = 1 ] || export UV_PYTHON_DOWNLOADS=never
if [ ! -d "$DEST/.venv" ]; then
  as_user uv venv --python 3.12 "$DEST/.venv" \
    || { echo "FAIL: no Python 3.12. Install it with 'uv python install 3.12' on a machine with internet."; exit 1; }
fi
VENV_PY="$(as_user "$DEST/.venv/bin/python" -c 'import sys; print("%d.%d" % sys.version_info[:2])')"
[ "$VENV_PY" = 3.12 ] || { echo "FAIL: $DEST/.venv is Python $VENV_PY; the BFF's wheels need 3.12."; exit 1; }
BFF_DEPS=(fastapi uvicorn httpx pydantic pymupdf pdfplumber ezdxf openai pyyaml qdrant-client redis requests python-multipart cryptography "bcrypt==5.0.0")
if [ "${ONLINE:-0}" = 1 ]; then
  PINS="$(mktemp)"; chmod 644 "$PINS"
  ( cd "$DEST" && as_user uv export --frozen --no-dev --no-hashes --no-emit-project --quiet ) > "$PINS"
  as_user uv pip install --python "$DEST/.venv/bin/python" --only-binary :all: -c "$PINS" "${BFF_DEPS[@]}" \
    || { rm -f "$PINS"; echo "FAIL: wheel install"; exit 1; }
  rm -f "$PINS"
else
  as_user uv pip install --python "$DEST/.venv/bin/python" --no-index --find-links "$WHEELS" "${BFF_DEPS[@]}" \
    || { echo "FAIL: offline wheel install"; exit 1; }
fi

# 3) docker: none for the front-end (bespoke UI runs node+python directly)
echo "[3/4] docker images: none (the UI runs on node and python directly)"

# 4) install + enable the systemd units, pointed at the Spark orchestrator
echo "[4/4] systemd autostart (BFF :8250 + front-end :5174)"
$SUDO cp "$DEST/deploy/systemd/alis-uiapi.service"    /etc/systemd/system/
$SUDO cp "$DEST/deploy/systemd/alis-frontend.service" /etc/systemd/system/
# point the BFF at the Spark orchestrator (:8200, never Ollama)
$SUDO sed -i "s#^Environment=ALIS_ORCH_URL=.*#Environment=ALIS_ORCH_URL=${ORCH_URL}#" \
  /etc/systemd/system/alis-uiapi.service
# the units ship with example paths: run them as this user, from this install
$SUDO sed -i -E "s#^User=.*#User=${RUN_USER}#; s#/(home/[^/]+|opt/alis)/(alis-)?frontend#${DEST}#g" \
  /etc/systemd/system/alis-uiapi.service /etc/systemd/system/alis-frontend.service
$SUDO systemctl daemon-reload
if [ -z "${START:-}" ]; then
  if $SUDO grep -Eqs '^ALIS_ORCH_TOKEN=.+' "$ENV_FILE"; then START=1; else START=0; fi
fi
# scoped restart rule: this user can restart these two units without a password, and nothing else
SUDOERS_TMP="$(mktemp)"
sed -E "s/^[a-z_][a-z0-9_-]* ALL=/${RUN_USER} ALL=/" "$DEST/deploy/auth/alis-frontend-restart.sudoers" > "$SUDOERS_TMP"
$SUDO visudo -cf "$SUDOERS_TMP" >/dev/null \
  || { rm -f "$SUDOERS_TMP"; echo "FAIL: the restart rule didn't pass visudo, so it wasn't installed."; exit 1; }
$SUDO install -o root -g root -m 0440 "$SUDOERS_TMP" /etc/sudoers.d/alis-frontend-restart
rm -f "$SUDOERS_TMP"

if [ "$START" != 1 ]; then
  echo "INSTALLED, NOT STARTED: the units are installed and left disabled, because the BFF needs its token."
  echo "Put ALIS_ORCH_TOKEN in $ENV_FILE (mode 0600), then: sudo systemctl enable --now alis-uiapi alis-frontend"
  exit 0
fi
$SUDO systemctl enable alis-uiapi.service alis-frontend.service
$SUDO systemctl restart alis-uiapi.service alis-frontend.service
echo "== verifying =="
sleep 8
ok=1
curl -fsS --max-time 6 -o /dev/null http://127.0.0.1:5174/ && echo "  front-end :5174 OK" || { echo "  front-end :5174 NOT UP"; ok=0; }
curl -fsS --max-time 6 -o /dev/null http://127.0.0.1:8250/api/health && echo "  BFF :8250 OK" || { echo "  BFF :8250 NOT UP"; ok=0; }
[ "$ok" = 1 ] || { echo "FAIL: read: journalctl -u alis-uiapi -u alis-frontend -n 50"; exit 1; }
echo "DONE. View at http://127.0.0.1:5174/"
case "$ORCH_URL" in *FILL_AT_DEPLOY*) echo "NOTE: ORCH_URL is still FILL_AT_DEPLOY. Set it; see README.txt step 3." ;; esac
echo "A re-install overwrites the code. User data and .venv are kept."
