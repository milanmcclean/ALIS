"""SQLite owner-only modes and live-schema compatibility on a disposable copy.

Does not touch production. Recreates the observed Dell table set (user_version 0,
no account_requests, delete journal, mode 777) and opens it with the current Store.
"""
from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[1]))

TMP = Path(tempfile.mkdtemp(prefix="alis-sqlite-perm-"))
DB = TMP / "uiapi.db"
os.chmod(TMP, 0o777)

LIVE_TABLES = """
CREATE TABLE users (
    id TEXT PRIMARY KEY, username TEXT UNIQUE NOT NULL, email TEXT, display_name TEXT,
    password_hash TEXT NOT NULL, role TEXT NOT NULL DEFAULT 'member',
    disabled INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL);
CREATE TABLE conversations (
    id TEXT PRIMARY KEY, user_id TEXT NOT NULL, title TEXT NOT NULL, mode TEXT NOT NULL,
    starred INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL, updated_at REAL NOT NULL);
CREATE TABLE messages (
    id TEXT PRIMARY KEY, conversation_id TEXT NOT NULL, role TEXT NOT NULL,
    content TEXT NOT NULL, meta TEXT, created_at REAL NOT NULL);
CREATE TABLE sessions (token TEXT PRIMARY KEY, user_id TEXT NOT NULL, created_at REAL NOT NULL);
CREATE TABLE roster (email TEXT PRIMARY KEY, display_name TEXT, role TEXT NOT NULL DEFAULT 'member',
    added_at REAL NOT NULL, registered INTEGER NOT NULL DEFAULT 0);
CREATE TABLE jobs (job_id TEXT PRIMARY KEY, conversation_id TEXT NOT NULL, user_id TEXT NOT NULL,
    mode TEXT NOT NULL, saved INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL);
CREATE TABLE uploads (upload_id TEXT PRIMARY KEY, conversation_id TEXT NOT NULL, user_id TEXT NOT NULL,
    job_id TEXT NOT NULL, filename TEXT NOT NULL, size INTEGER NOT NULL, sha256 TEXT NOT NULL, created_at REAL NOT NULL);
CREATE TABLE resumable_uploads (upload_id TEXT PRIMARY KEY, conversation_id TEXT NOT NULL, user_id TEXT NOT NULL,
    filename TEXT NOT NULL, size INTEGER NOT NULL, conversation_new INTEGER NOT NULL, created_at REAL NOT NULL);
CREATE TABLE review_decisions (id TEXT PRIMARY KEY, message_id TEXT NOT NULL UNIQUE, job_id TEXT,
    state TEXT NOT NULL, artifact_hash TEXT NOT NULL, reviewer_id TEXT NOT NULL, reviewer_name TEXT NOT NULL,
    note TEXT, created_at REAL NOT NULL, updated_at REAL NOT NULL);
CREATE TABLE audit (id TEXT PRIMARY KEY, ts REAL NOT NULL, actor TEXT, action TEXT NOT NULL,
    target TEXT, detail TEXT, level TEXT NOT NULL DEFAULT 'info');
CREATE TABLE audit_archives (name TEXT PRIMARY KEY, sha256 TEXT NOT NULL, entries INTEGER NOT NULL,
    first_ts REAL, last_ts REAL, cleared_by TEXT NOT NULL, cleared_at REAL NOT NULL);
CREATE TABLE login_failures (key TEXT NOT NULL, ts REAL NOT NULL);
CREATE TABLE system_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_by TEXT, updated_at REAL NOT NULL);
CREATE TABLE user_settings (user_id TEXT NOT NULL, key TEXT NOT NULL, value TEXT NOT NULL, updated_at REAL NOT NULL, PRIMARY KEY (user_id, key));
CREATE TABLE user_secrets (user_id TEXT NOT NULL, name TEXT NOT NULL, blob BLOB NOT NULL, created_at REAL NOT NULL, updated_at REAL NOT NULL, PRIMARY KEY (user_id, name));
CREATE TABLE connector_types (id TEXT PRIMARY KEY, label TEXT NOT NULL, description TEXT NOT NULL,
    approved INTEGER NOT NULL DEFAULT 0, approved_by TEXT, approved_at REAL);
"""

conn = sqlite3.connect(str(DB))
conn.executescript(LIVE_TABLES)
conn.execute("INSERT INTO users VALUES (?,?,?,?,?,?,?,?)",
             ("user-ann", "ann", "ann@example.com", "Ann", "x", "member", 0, 1.0))
conn.execute("INSERT INTO conversations VALUES (?,?,?,?,?,?,?)",
             ("conv-1", "user-ann", "Sheet set A1", "knowledge_qa", 0, 1.0, 1.0))
conn.execute("PRAGMA user_version=0")
conn.execute("PRAGMA journal_mode=DELETE")
conn.commit()
conn.close()
os.chmod(DB, 0o777)
os.chmod(TMP, 0o777)

import store  # noqa: E402

store.DB_PATH = DB
store.Store.__init__.__defaults__ = (DB,)
S = store.Store(DB)
PASSED: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    if not ok:
        raise SystemExit(f"FAIL: {name} {detail}")
    PASSED.append(name)
    print(f"  ok  {name}")


def mode_of(path: Path) -> str:
    return oct(path.stat().st_mode)[-3:]


check("directory is 700", mode_of(TMP) == "700", mode_of(TMP))
check("database is 600", mode_of(DB) == "600", mode_of(DB))
wal, shm = DB.with_name(DB.name + "-wal"), DB.with_name(DB.name + "-shm")
if wal.is_file():
    check("wal is 600", mode_of(wal) == "600", mode_of(wal))
if shm.is_file():
    check("shm is 600", mode_of(shm) == "600", mode_of(shm))

tables = {r["name"] for r in S.db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
check("account_requests added", "account_requests" in tables, str(sorted(tables)))
check("users preserved", S.db.execute("SELECT username FROM users").fetchone()["username"] == "ann")
check("conversation preserved", S.db.execute("SELECT title FROM conversations").fetchone()["title"] == "Sheet set A1")
check("no extra admin seeded", S.db.execute("SELECT COUNT(*) AS n FROM users").fetchone()["n"] == 1)

bak = TMP / "uiapi.bak"
src = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
dst = sqlite3.connect(str(bak))
src.backup(dst)
dst.commit()
dst.close()
src.close()
os.chmod(bak, 0o600)
verify = sqlite3.connect(f"file:{bak}?mode=ro", uri=True)
check("backup integrity", verify.execute("PRAGMA integrity_check").fetchone()[0] == "ok")
check("backup still has Ann", verify.execute("SELECT username FROM users").fetchone()[0] == "ann")
verify.close()

from vault import key_path  # noqa: E402

os.environ["MCCLEAN_VAULT_KEY_FILE"] = "/tmp/mcclean-vault-test.key"
os.environ.pop("ALIS_VAULT_KEY_FILE", None)
check("live vault overlay is used", str(key_path()) == "/tmp/mcclean-vault-test.key")

print(f"\nALL {len(PASSED)} CHECKS PASSED")
