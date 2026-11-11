#!/usr/bin/env bash
# Owner-authorized SQLite mode correction. Not invoked by apply-to-existing.sh.
# Modes only: 700 on the data directory, 600 on uiapi.db and wal/shm/journal.
# Does not restart units, rewrite SQLite, or run unless CONFIRM is set after a
# verified backup. Live Dell 777 remains until that token is set.
set -euo pipefail
DB="${DB:?set DB to the live uiapi.db path}"
DIR="$(dirname "$DB")"
OWNER="${OWNER:-}"   # the service account that owns the database; required, never derived from the file
CONFIRM="${CONFIRM:-}"
if [ "$(id -u)" = 0 ]; then SUDO=; else SUDO="${SUDO-sudo}"; fi

if [ "$CONFIRM" != "I_HAVE_A_VERIFIED_BACKUP" ]; then
  echo "Refusing. Set CONFIRM=I_HAVE_A_VERIFIED_BACKUP after the SQLite backup hashes exist."
  echo "Proposed: keep owner ${OWNER:-<OWNER, the service account>}; chmod 700 $DIR; chmod 600 $DB and wal/shm/journal"
  echo "Does not restart mcclean-uiapi. Does not rewrite the database."
  exit 2
fi
[ -n "$OWNER" ] || { echo "FAIL: set OWNER to the service account that owns the database"; exit 1; }
[ "$OWNER" != root ] || { echo "FAIL: OWNER must not be root"; exit 1; }
id -u "$OWNER" >/dev/null 2>&1 || { echo "FAIL: OWNER $OWNER is not an account on this host"; exit 1; }
[ -f "$DB" ] || { echo "FAIL: $DB missing"; exit 1; }
[ -d "$DIR" ] || { echo "FAIL: $DIR missing"; exit 1; }
for p in "$DIR" "$DB" "$DB-wal" "$DB-shm" "$DB-journal"; do
  [ ! -L "$p" ] || { echo "FAIL: $p is a symlink; refusing"; exit 1; }
done

print_mode() {
  if stat -c '%a %U %G %n' "$1" >/dev/null 2>&1; then
    stat -c '%a %U %G %n' "$1"
  else
    stat -f '%OLp %Su %Sg %N' "$1"
  fi
}

echo "BEFORE"
print_mode "$DIR"
print_mode "$DB"

# The privileged part works on descriptors opened without following links, verifies the owner
# on the open descriptor, and locks the directory before anything inside it, so a path swapped
# between a check and a change is never followed. Ownership is kept, never transferred.
$SUDO python3 - "$OWNER" "$DIR" "$DB" <<'PY'
import os, pwd, stat, sys

owner, directory, db = sys.argv[1], sys.argv[2], sys.argv[3]
account = pwd.getpwnam(owner)


def settle(path: str, mode: int, is_dir: bool) -> bool:
    flags = os.O_RDONLY | os.O_NOFOLLOW | (os.O_DIRECTORY if is_dir else 0)
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        return False
    except OSError as exc:
        raise SystemExit(f"FAIL: {path}: {exc.strerror}; refusing")
    try:
        st = os.fstat(fd)
        if is_dir and not stat.S_ISDIR(st.st_mode):
            raise SystemExit(f"FAIL: {path} is not a directory; refusing")
        if not is_dir and not stat.S_ISREG(st.st_mode):
            raise SystemExit(f"FAIL: {path} is not a regular file; refusing")
        if st.st_uid != account.pw_uid:
            raise SystemExit(f"FAIL: {path} is owned by uid {st.st_uid}, not {owner}; refusing to change ownership")
        if sys.platform.startswith("linux"):
            os.fchown(fd, account.pw_uid, account.pw_gid)
        os.fchmod(fd, mode)
    finally:
        os.close(fd)
    return True


settle(directory, 0o700, True)
if not settle(db, 0o600, False):
    raise SystemExit(f"FAIL: {db} missing")
for side in ("wal", "shm", "journal"):
    settle(f"{db}-{side}", 0o600, False)
PY

echo "AFTER"
print_mode "$DIR"
print_mode "$DB"
echo "DONE. No restart. Confirm mcclean-uiapi is still active and /api/health succeeds."
echo "Do not leave 777 in place if this failed."
