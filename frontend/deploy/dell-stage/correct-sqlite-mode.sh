#!/usr/bin/env bash
# Owner-authorized SQLite mode correction. Not invoked by apply-to-existing.sh.
# Modes only: 700 on the data directory, 600 on uiapi.db and wal/shm/journal.
# Does not restart units, rewrite SQLite, or run unless CONFIRM is set after a
# verified backup. Live Dell 777 remains until that token is set.
set -euo pipefail
DB="${DB:-/home/mccleansvc/mcclean-frontend/app-ui/server/data/uiapi.db}"
DIR="$(dirname "$DB")"
OWNER="${OWNER:-mccleansvc}"
CONFIRM="${CONFIRM:-}"
if [ "$(id -u)" = 0 ]; then SUDO=; else SUDO="${SUDO-sudo}"; fi

if [ "$CONFIRM" != "I_HAVE_A_VERIFIED_BACKUP" ]; then
  echo "Refusing. Set CONFIRM=I_HAVE_A_VERIFIED_BACKUP after the SQLite backup hashes exist."
  echo "Proposed: keep owner $OWNER; chmod 700 $DIR; chmod 600 $DB and wal/shm/journal"
  echo "Does not restart mcclean-uiapi. Does not rewrite the database."
  exit 2
fi
[ -f "$DB" ] || { echo "FAIL: $DB missing"; exit 1; }
[ -d "$DIR" ] || { echo "FAIL: $DIR missing"; exit 1; }

print_mode() {
  if stat -c '%a %U %G %n' "$1" >/dev/null 2>&1; then
    stat -c '%a %U %G %n' "$1"
  else
    stat -f '%OLp %Su %Sg %N' "$1"
  fi
}

chown_keep_owner() {
  if [ "$(uname -s)" = Linux ]; then
    $SUDO chown "$OWNER:$OWNER" "$@"
  else
    $SUDO chown "$OWNER" "$@"
  fi
}

echo "BEFORE"
print_mode "$DIR"
print_mode "$DB"

chown_keep_owner "$DIR" "$DB"
$SUDO chmod 700 "$DIR"
$SUDO chmod 600 "$DB"
for side in wal shm journal; do
  if [ -f "$DB-$side" ]; then
    chown_keep_owner "$DB-$side"
    $SUDO chmod 600 "$DB-$side"
  fi
done

echo "AFTER"
print_mode "$DIR"
print_mode "$DB"
echo "DONE. No restart. Confirm mcclean-uiapi is still active and /api/health succeeds."
echo "Do not leave 777 in place if this failed."
