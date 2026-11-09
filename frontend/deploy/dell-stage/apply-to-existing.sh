#!/usr/bin/env bash
# Apply a packed Dell frontend/BFF tree onto an existing install.
# One apply only. Does not start services (separate systemctl start).
# Does not change live SQLite modes. Running units are not overwritten
# unless APPLY_STOP=1 (explicit owner stop).
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PACK="${PACK:?set PACK to the unpacked alis-dell-frontend-* directory}"
DEST="${DEST:?set DEST to the live frontend tree, e.g. /home/mccleansvc/mcclean-frontend}"
RUN_USER="${RUN_USER:-mccleansvc}"
APPLY_START="${APPLY_START:-0}"
APPLY_STOP="${APPLY_STOP:-0}"
DRY_RUN="${DRY_RUN:-0}"
UNIT_DIR="${UNIT_DIR:-/etc/systemd/system}"
SYSTEMCTL="${SYSTEMCTL:-systemctl}"
EXCLUDES="${ALIS_RSYNC_EXCLUDES:-$HERE/preserve.excludes}"
STAMP="${ALIS_APPLY_STAMP:-$(date -u +%Y%m%dT%H%M%SZ)}"
BACKUP="${DEST}.prev-${STAMP}"
LOCKDIR="${DEST}.alis-install.lock"
MARKER="${DEST}.alis-applied"
if [ "$(id -u)" = 0 ]; then SUDO=; else SUDO="${SUDO-sudo}"; fi

[ -f "$PACK/SHA256SUMS" ] || { echo "FAIL: $PACK is not a packed tree"; exit 1; }
[ -d "$PACK/frontend/app-ui/dist" ] || { echo "FAIL: packed dist missing"; exit 1; }
[ -d "$DEST" ] || { echo "FAIL: DEST $DEST does not exist; this script updates an existing install"; exit 1; }
[ -f "$EXCLUDES" ] || { echo "FAIL: missing exclude list $EXCLUDES"; exit 1; }
[ -s "$EXCLUDES" ] || { echo "FAIL: exclude list $EXCLUDES is empty"; exit 1; }
if ! grep -qE '^[[:space:]]*[^#[:space:]]' "$EXCLUDES"; then
  echo "FAIL: exclude list $EXCLUDES has no protection entries"
  exit 1
fi
for need in app-ui/server/data .venv /app /config /compute /data /interface /scripts /docs; do
  grep -qxF "$need" "$EXCLUDES" || { echo "FAIL: exclude list $EXCLUDES missing $need"; exit 1; }
done

if [ -f "$UNIT_DIR/mcclean-uiapi.service" ]; then
  UNITS=(mcclean-uiapi.service mcclean-frontend.service)
else
  UNITS=(alis-uiapi.service alis-frontend.service)
fi

query_unit() {
  local rc
  set +e
  $SUDO "$SYSTEMCTL" is-active --quiet "$1"
  rc=$?
  set -e
  case "$rc" in
    0) echo active ;;
    3|4) echo inactive ;;
    *) echo error ;;
  esac
}

echo "== verifying packed hashes"
( cd "$PACK" && if command -v sha256sum >/dev/null; then sha256sum -c SHA256SUMS --quiet; else shasum -a 256 -c SHA256SUMS >/dev/null; fi )

if [ "$DRY_RUN" = 1 ]; then
  echo "== read-only synchronization plan (no backup, chmod, chown, unit write, stop, or restart)"
  rsync -a --delete --dry-run --itemize-changes \
    --exclude-from="$EXCLUDES" \
    --exclude deploy/dell-stage/pack.sh \
    --exclude deploy/dell-stage/office_http.py \
    --exclude deploy/dell-stage/test_dell_stage.py \
    "$PACK/frontend/" "$DEST/"
  echo "DRY_RUN complete; production state was not modified"
  exit 0
fi

if ! mkdir "$LOCKDIR" 2>/dev/null; then
  echo "FAIL: another apply or rollback holds $LOCKDIR"
  exit 4
fi
trap 'rmdir "$LOCKDIR" 2>/dev/null || true' EXIT

if [ -f "$MARKER" ]; then
  echo "FAIL: $DEST already has a successful apply recorded at $(cat "$MARKER")"
  echo "The original pre-install backup is kept. Roll back with rollback.sh before applying again."
  echo "Do not re-run apply-to-existing.sh to start services; use systemctl start."
  exit 4
fi

ACTIVE_UNITS=()
for unit in "${UNITS[@]}"; do
  st="$(query_unit "$unit")"
  if [ "$st" = error ]; then
    echo "FAIL: systemctl is-active failed for $unit; DEST was not modified"
    exit 5
  fi
  if [ "$st" = active ]; then
    ACTIVE_UNITS+=("$unit")
  fi
done
if [ "${#ACTIVE_UNITS[@]}" -gt 0 ] && [ "$APPLY_STOP" != 1 ]; then
  echo "FAIL: units are active (${ACTIVE_UNITS[*]})."
  echo "FAIL: refuse a quiet code replacement; apply would overwrite a running tree (mixed-version runtime)."
  echo "Stop the units yourself, or set APPLY_STOP=1 (explicit owner stop) with APPLY_START=0."
  echo "Dry-run remains allowed while units are active: DRY_RUN=1"
  echo "APPLY_START=1 does not authorize overwrite of a live tree."
  exit 3
fi

if [ -e "$BACKUP" ]; then
  echo "FAIL: backup $BACKUP already exists (timestamp collision). Refusing to overwrite that baseline."
  exit 4
fi
if ! mkdir "$BACKUP"; then
  echo "FAIL: could not create exclusive backup $BACKUP"
  exit 4
fi

echo "== backing up $DEST -> $BACKUP"
$SUDO mkdir -p "$BACKUP/systemd-dropins"
$SUDO rsync -a --exclude app-ui/server/data --exclude .venv "$DEST/" "$BACKUP/"
$SUDO cp "$EXCLUDES" "$BACKUP/preserve.excludes"

units_tmp="$(mktemp)"
for unit in "${UNITS[@]}"; do
  echo "${unit}=$(query_unit "$unit")" >> "$units_tmp"
done
$SUDO cp "$units_tmp" "$BACKUP/systemd-dropins/UNITS.txt"
$SUDO cp "$units_tmp" "$BACKUP/SERVICE_STATE.txt"
rm -f "$units_tmp"

snapshot_dropins() {
  local unit="$1"
  local src="$UNIT_DIR/${unit}.d"
  local dst="$BACKUP/systemd-dropins/${unit}.d"
  if [ -d "$src" ]; then
    echo "${unit}=present" | $SUDO tee -a "$BACKUP/systemd-dropins/STATE.txt" >/dev/null
    $SUDO mkdir -p "$dst"
    $SUDO rsync -a "$src/" "$dst/"
  else
    echo "${unit}=absent" | $SUDO tee -a "$BACKUP/systemd-dropins/STATE.txt" >/dev/null
  fi
}
snapshot_dropins "${UNITS[0]}"
snapshot_dropins "${UNITS[1]}"

DATA="$DEST/app-ui/server/data"
DB="$DATA/uiapi.db"
if [ -f "$DB" ]; then
  echo "== online SQLite backup (does not change live modes)"
  $SUDO python3 - "$DB" "$BACKUP/uiapi.db.bak" <<'PY'
import sqlite3, sys
src, dst = sys.argv[1:]
s = sqlite3.connect(f"file:{src}?mode=ro", uri=True)
d = sqlite3.connect(dst)
try:
    s.backup(d)
    d.commit()
finally:
    d.close(); s.close()
PY
  $SUDO chmod 600 "$BACKUP/uiapi.db.bak"
fi

if [ "$APPLY_STOP" = 1 ] && [ "${#ACTIVE_UNITS[@]}" -gt 0 ]; then
  echo "== APPLY_STOP=1: stopping ${ACTIVE_UNITS[*]} before code sync"
  set +e
  $SUDO "$SYSTEMCTL" stop "${ACTIVE_UNITS[@]}"
  stop_rc=$?
  set -e
  if [ "$stop_rc" -ne 0 ]; then
    echo "FAIL: systemctl stop returned $stop_rc; DEST was not modified"
    exit 5
  fi
  for unit in "${ACTIVE_UNITS[@]}"; do
    if [ "$(query_unit "$unit")" != inactive ]; then
      echo "FAIL: $unit still active after stop; DEST was not modified"
      exit 5
    fi
  done
fi

printf '%s\n' "$BACKUP" > "$MARKER"

echo "== syncing packed frontend (production-owned trees kept; live sqlite modes unchanged)"
$SUDO rsync -a --delete --itemize-changes \
  --exclude-from="$EXCLUDES" \
  --exclude deploy/dell-stage/pack.sh \
  --exclude deploy/dell-stage/office_http.py \
  --exclude deploy/dell-stage/test_dell_stage.py \
  "$PACK/frontend/" "$DEST/"
$SUDO rm -f \
  "$DEST/deploy/dell-stage/pack.sh" \
  "$DEST/deploy/dell-stage/office_http.py" \
  "$DEST/deploy/dell-stage/test_dell_stage.py"

if [ "${ALIS_APPLY_TEST_FAIL:-}" = rsync ]; then
  echo "TEST FAIL after rsync (drop-ins not written)"
  exit 1
fi

write_dropins() {
  local uiapi="$1" frontend="$2"
  echo "== writing drop-ins (unit names preserved; operator files in .d/ are not replaced)"
  $SUDO mkdir -p "$UNIT_DIR/${uiapi}.d" "$UNIT_DIR/${frontend}.d"
  $SUDO install -m 0644 "$PACK/frontend/deploy/dell-stage/overlay/mcclean-uiapi.drop-in.conf" \
    "$UNIT_DIR/${uiapi}.d/10-alis-release.conf"
  $SUDO install -m 0644 "$PACK/frontend/deploy/dell-stage/overlay/mcclean-frontend.drop-in.conf" \
    "$UNIT_DIR/${frontend}.d/10-alis-release.conf"
  $SUDO "$SYSTEMCTL" daemon-reload
}

if [ -f "$UNIT_DIR/mcclean-uiapi.service" ]; then
  write_dropins mcclean-uiapi.service mcclean-frontend.service
else
  echo "NOTE: mcclean-uiapi.service not found. Leaving unit names unchanged."
fi

if [ "${ALIS_APPLY_TEST_FAIL:-}" = dropins ]; then
  echo "TEST FAIL after drop-ins (simulating failed start)"
  exit 1
fi

if [ "$APPLY_START" != 1 ]; then
  echo "APPLIED, NOT STARTED. Backup: $BACKUP"
  echo "Live SQLite modes were not changed. Use correct-sqlite-mode.sh after a verified backup."
  echo "Do not re-run this script to start services. Record backup hashes, then:"
  echo "  sudo systemctl start ${UNITS[*]}"
  exit 0
fi
set +e
$SUDO "$SYSTEMCTL" start "${UNITS[@]}"
start_rc=$?
set -e
if [ "$start_rc" -ne 0 ]; then
  echo "FAIL: systemctl start returned $start_rc; code is applied, backup is $BACKUP"
  exit 5
fi
for unit in "${UNITS[@]}"; do
  if [ "$(query_unit "$unit")" != active ]; then
    echo "FAIL: $unit did not become active; not reporting STARTED. Backup: $BACKUP"
    exit 5
  fi
done
echo "STARTED. Verify: curl -fsS http://127.0.0.1:8250/api/health"
