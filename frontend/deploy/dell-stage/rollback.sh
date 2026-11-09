#!/usr/bin/env bash
# Roll a Dell frontend/BFF tree back to the apply-to-existing.sh backup.
# Stops units that are running NOW (including units started after apply),
# then restores application-owned code. Does not revert production-owned
# trees. Does not restore uiapi.db.bak unless RESTORE_DB=1.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DEST="${DEST:?set DEST to the live frontend tree}"
BACKUP="${BACKUP:?set BACKUP to DEST.prev-TIMESTAMP}"
RESTORE_DB="${RESTORE_DB:-0}"
UNIT_DIR="${UNIT_DIR:-/etc/systemd/system}"
SYSTEMCTL="${SYSTEMCTL:-systemctl}"
EXCLUDES="${ALIS_RSYNC_EXCLUDES:-}"
LOCKDIR="${DEST}.alis-install.lock"
MARKER="${DEST}.alis-applied"
if [ "$(id -u)" = 0 ]; then SUDO=; else SUDO="${SUDO-sudo}"; fi

[ -d "$BACKUP" ] || { echo "FAIL: backup $BACKUP missing"; exit 1; }
[ -d "$DEST" ] || { echo "FAIL: DEST $DEST missing"; exit 1; }

if [ -z "$EXCLUDES" ]; then
  if [ -f "$BACKUP/preserve.excludes" ]; then
    EXCLUDES="$BACKUP/preserve.excludes"
  else
    EXCLUDES="$HERE/preserve.excludes"
  fi
fi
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

recorded_state() {
  local unit="$1" file
  for file in "$BACKUP/systemd-dropins/UNITS.txt" "$BACKUP/SERVICE_STATE.txt"; do
    if [ -f "$file" ]; then
      awk -F= -v u="$unit" '$1==u {print $2}' "$file" | tail -1
      return 0
    fi
  done
}

if ! mkdir "$LOCKDIR" 2>/dev/null; then
  echo "FAIL: another apply or rollback holds $LOCKDIR"
  exit 4
fi
trap 'rmdir "$LOCKDIR" 2>/dev/null || true' EXIT

if [ -f "$MARKER" ]; then
  recorded="$(tr -d '\n' < "$MARKER")"
  if [ "$recorded" != "$BACKUP" ]; then
    echo "FAIL: $MARKER records $recorded; refusing a different BACKUP=$BACKUP"
    echo "Use the recorded pre-install backup. A later .prev-* is not the original baseline."
    exit 4
  fi
fi

CURRENT_ACTIVE=()
for unit in "${UNITS[@]}"; do
  st="$(query_unit "$unit")"
  if [ "$st" = error ]; then
    echo "FAIL: systemctl is-active failed for $unit; refusing to restore over an unknown live tree"
    exit 5
  fi
  if [ "$st" = active ]; then
    CURRENT_ACTIVE+=("$unit")
  fi
done
if [ "${#CURRENT_ACTIVE[@]}" -gt 0 ]; then
  echo "== stopping ${CURRENT_ACTIVE[*]} before restoring application code"
  set +e
  $SUDO "$SYSTEMCTL" stop "${CURRENT_ACTIVE[@]}"
  stop_rc=$?
  set -e
  if [ "$stop_rc" -ne 0 ]; then
    echo "FAIL: systemctl stop returned $stop_rc; DEST was not restored"
    exit 5
  fi
  for unit in "${CURRENT_ACTIVE[@]}"; do
    now="$(query_unit "$unit")"
    if [ "$now" != inactive ]; then
      echo "FAIL: $unit still $now after stop; refusing to restore old files under a live tree"
      exit 5
    fi
  done
fi

echo "== restoring application-owned code (production-owned trees not reverted)"
$SUDO rsync -a --delete \
  --exclude-from="$EXCLUDES" \
  --exclude systemd-dropins \
  --exclude uiapi.db.bak \
  --exclude preserve.excludes \
  --exclude SERVICE_STATE.txt \
  "$BACKUP/" "$DEST/"

restore_release_dropin() {
  local unit="$1"
  local dest="$UNIT_DIR/${unit}.d"
  local snap="$BACKUP/systemd-dropins/${unit}.d/10-alis-release.conf"
  local state="absent"
  if [ -f "$BACKUP/systemd-dropins/STATE.txt" ]; then
    state=$(awk -F= -v u="$unit" '$1==u {print $2}' "$BACKUP/systemd-dropins/STATE.txt" | tail -1)
  fi
  if [ "$state" = present ] && [ -f "$snap" ]; then
    $SUDO mkdir -p "$dest"
    $SUDO install -m 0644 "$snap" "$dest/10-alis-release.conf"
    echo "[OK] restored 10-alis-release.conf for $unit"
  else
    if [ -f "$dest/10-alis-release.conf" ]; then
      $SUDO rm -f "$dest/10-alis-release.conf"
      echo "[OK] removed apply drop-in $dest/10-alis-release.conf"
    fi
  fi
}

for unit in "${UNITS[@]}"; do
  restore_release_dropin "$unit"
done
$SUDO "$SYSTEMCTL" daemon-reload

if [ "$RESTORE_DB" = 1 ] && [ -f "$BACKUP/uiapi.db.bak" ]; then
  echo "restoring SQLite from backup (loses writes after that backup; live modes unchanged)"
  $SUDO python3 - "$BACKUP/uiapi.db.bak" "$DEST/app-ui/server/data/uiapi.db" <<'PY'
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
fi

echo "== restoring pre-apply unit state"
for unit in "${UNITS[@]}"; do
  want="$(recorded_state "$unit")"
  if [ -z "$want" ]; then
    echo "FAIL: no recorded pre-apply state for $unit in UNITS.txt or SERVICE_STATE.txt"
    exit 5
  fi
  if [ "$want" = active ]; then
    set +e
    $SUDO "$SYSTEMCTL" start "$unit"
    start_rc=$?
    set -e
    if [ "$start_rc" -ne 0 ]; then
      echo "FAIL: systemctl start $unit returned $start_rc; not reporting rollback success"
      exit 5
    fi
  fi
done

echo "== verifying post-rollback unit state"
for unit in "${UNITS[@]}"; do
  want="$(recorded_state "$unit")"
  now="$(query_unit "$unit")"
  if [ "$now" = error ]; then
    echo "FAIL: systemctl is-active error for $unit after restore; not reporting rollback success"
    exit 5
  fi
  if [ "$want" = active ] && [ "$now" != active ]; then
    echo "FAIL: $unit intended active, now $now; not reporting rollback success"
    exit 5
  fi
  if [ "$want" = inactive ] && [ "$now" = active ]; then
    echo "FAIL: $unit intended inactive, still active over restored files; not reporting rollback success"
    exit 5
  fi
  echo "[OK] $unit is $now (intended $want)"
done

rm -f "$MARKER"
echo "ROLLED BACK to $BACKUP"
