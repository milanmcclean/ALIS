"""Minimal self-owned persistence for the bespoke front-end (SQLite).

Deliberately small: users + sessions (auth) and conversations + messages + jobs (history), with
bcrypt password hashing.
"""
from __future__ import annotations

import base64
import gzip
import hashlib
import json
import os
import re
import secrets
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Optional

import bcrypt

import vault
from connectors import public_legacy_config, validate_public_config
from authpolicy import LOGIN_LIMITS

DB_PATH = Path(os.getenv("ALIS_UI_DB") or Path(__file__).resolve().parent / "data" / "uiapi.db")
DB_DIR_MODE = 0o700
DB_FILE_MODE = 0o600


def protect_sqlite_files(path: Path) -> None:
    """Owner-only directory and SQLite files (db, WAL, SHM, leftover delete-journal).

    Live Dell currently has mode 777 on ext4. That is effective. This tightens the
    data directory and sqlite files after every open, including after WAL files appear.
    It does not chmod parent application directories or the vault key.
    """
    directory = Path(path).parent
    directory.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(directory, DB_DIR_MODE)
    except OSError:
        pass
    for name in (Path(path).name, f"{Path(path).name}-wal", f"{Path(path).name}-shm", f"{Path(path).name}-journal"):
        candidate = directory / name
        if candidate.is_file():
            try:
                os.chmod(candidate, DB_FILE_MODE)
            except OSError:
                pass

_SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id            TEXT PRIMARY KEY,
    username      TEXT UNIQUE NOT NULL,
    email         TEXT,
    display_name  TEXT,                         -- the user's name shown in the greeting
    password_hash TEXT NOT NULL,
    role          TEXT NOT NULL DEFAULT 'member',
    disabled      INTEGER NOT NULL DEFAULT 0,   -- a disabled account cannot log in (admin toggle)
    created_at    REAL NOT NULL
);
-- Local audit sink for admin actions + auth events. LOCAL ONLY — never an egress.
CREATE TABLE IF NOT EXISTS audit (
    id       TEXT PRIMARY KEY,
    ts       REAL NOT NULL,
    actor    TEXT,                               -- who did it (username/email, or 'system')
    action   TEXT NOT NULL,                      -- e.g. admin.reset, admin.restart, auth.login
    target   TEXT,                               -- what it acted on
    detail   TEXT,                               -- short human-readable note
    level    TEXT NOT NULL DEFAULT 'info'        -- info | warn | error
);
CREATE TABLE IF NOT EXISTS sessions (
    token      TEXT PRIMARY KEY,
    user_id    TEXT NOT NULL,
    created_at REAL NOT NULL
);
-- Pre-loaded user roster. An email here is AUTHORIZED to self-register; it is
-- NOT an account (no password, no session) until the user signs up. Seeding the
-- roster authorizes self-registration; it does not create users.
CREATE TABLE IF NOT EXISTS roster (
    email        TEXT PRIMARY KEY,             -- lower-cased authorized email
    display_name TEXT,                          -- optional name for the greeting on sign-up
    role         TEXT NOT NULL DEFAULT 'member',
    added_at     REAL NOT NULL,
    registered   INTEGER NOT NULL DEFAULT 0     -- set when this email completes sign-up
);
CREATE TABLE IF NOT EXISTS conversations (
    id         TEXT PRIMARY KEY,
    user_id    TEXT NOT NULL,
    title      TEXT NOT NULL,
    mode       TEXT NOT NULL,
    starred    INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS messages (
    id              TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL,
    role            TEXT NOT NULL,         -- 'user' | 'assistant'
    content         TEXT NOT NULL,
    meta            TEXT,                  -- JSON: job_id, requires_human_review, provenance, sources, raw
    created_at      REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS uploads (
    upload_id       TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL,
    user_id         TEXT NOT NULL,
    job_id          TEXT NOT NULL,
    filename        TEXT NOT NULL,
    size            INTEGER NOT NULL,
    sha256          TEXT NOT NULL,
    created_at      REAL NOT NULL
);
-- Who owns each chunked upload, from its first request. conversation_new: the conversation is created
-- when the file completes, so an abandoned upload leaves nothing in Recents.
CREATE TABLE IF NOT EXISTS resumable_uploads (
    upload_id        TEXT PRIMARY KEY,
    conversation_id  TEXT NOT NULL,
    user_id          TEXT NOT NULL,
    filename         TEXT NOT NULL,
    size             INTEGER NOT NULL,
    conversation_new INTEGER NOT NULL,
    created_at       REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS jobs (
    job_id          TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL,
    user_id         TEXT NOT NULL,
    mode            TEXT NOT NULL,
    saved           INTEGER NOT NULL DEFAULT 0,   -- assistant message persisted?
    created_at      REAL NOT NULL
);
-- Review decision-of-record. The DURABLE signature over a flagged result, kept beside
-- users/audit (NOT on the orchestrator, whose JobStatus is ephemeral RAM by design — the
-- wrong lifecycle for a sign-off). One row per artifact; 'pending' is the IMPLICIT default
-- (no row) so nothing is faked as decided. Every write also appends to `audit` (the
-- immutable who-did-what log); this row holds only the CURRENT decision.
CREATE TABLE IF NOT EXISTS review_decisions (
    id            TEXT PRIMARY KEY,               -- rev-<hex>
    message_id    TEXT NOT NULL UNIQUE,           -- the assistant result message reviewed = the artifact
    job_id        TEXT,                            -- producing job (display/lookup; from meta.job_id)
    state         TEXT NOT NULL,                  -- approved | rejected  (pending is implicit: no row)
    artifact_hash TEXT NOT NULL,                  -- sha256 of the EXACT bytes certified
    reviewer_id   TEXT NOT NULL,                  -- users.id of the decider
    reviewer_name TEXT NOT NULL,                  -- display_name snapshot at decision time
    note          TEXT,                            -- reviewer's note
    created_at    REAL NOT NULL,
    updated_at    REAL NOT NULL
);
-- Member-submitted account changes. Approvals live here, not in the browser.
-- Password values are never stored. Password-recovery approval does not mint a
-- password; the admin still uses the existing out-of-band reset.
CREATE TABLE IF NOT EXISTS account_requests (
    id              TEXT PRIMARY KEY,
    user_id         TEXT NOT NULL,
    kind            TEXT NOT NULL,               -- display_name | email | password_recovery
    state           TEXT NOT NULL,               -- pending | approved | rejected | expired
    proposed        TEXT NOT NULL DEFAULT '',
    requester_note  TEXT NOT NULL DEFAULT '',
    admin_note      TEXT NOT NULL DEFAULT '',
    resolved_by     TEXT NOT NULL DEFAULT '',
    created_at      REAL NOT NULL,
    resolved_at     REAL,
    expires_at      REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS account_requests_user ON account_requests(user_id, state);
"""


# What can be offered. Each stays off until the admin approves it.
CONNECTOR_TYPES = [
    ("bluebeam", "Bluebeam Revu", "PDF markup and review, through an MCP server on your workstation."),
    ("revit", "Autodesk Revit", "Building models, through an MCP server on your workstation."),
    ("autocad", "AutoCAD / CAD", "Drawings, through an MCP server on your workstation."),
    ("mcp", "Other MCP server", "Any other MCP server you run."),
]
_USERNAME = re.compile(r"[A-Za-z0-9._@-]{3,64}")
_EMAIL = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")
# Checked against when no account matches, so an unknown name takes as long as a wrong password.
_NO_SUCH_USER = bcrypt.hashpw(secrets.token_bytes(32), bcrypt.gensalt())


class UserError(ValueError):
    """Why an account change was refused. Safe to show the admin."""


ADMIN_ROLE = "admin"
MEMBER_ROLE = "member"
ACCOUNT_REQUEST_TTL = 14 * 24 * 3600
ACCOUNT_REQUEST_KINDS = ("display_name", "email", "password_recovery")
ACCOUNT_REQUEST_STATES = ("pending", "approved", "rejected", "expired")
# How a listing treats archived requests: leave them out, show only them, or show everything.
ACCOUNT_REQUEST_ARCHIVE_VIEWS = ("exclude", "only", "include")


class RegistrationError(Exception):
    """Self-registration / reset refusal. `.code` is a stable machine code; str() is user-safe."""
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


class ReviewError(Exception):
    """Sign-off refusal. `.code` is a stable machine code; str() is user-safe.

    Codes: not_found (no such flagged artifact), bad_state (decision not approved|rejected),
    artifact_changed (the reviewer's expected hash does not match the current bytes — the
    result was re-run/overwritten/tampered since it was seen; certifying it would sign
    DIFFERENT bytes than were reviewed, so it is REFUSED, never silently accepted)."""
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def _now() -> float:
    return time.time()


# Server-side session lifetime. Idle expiry ends a session that has not been used in this long; the
# absolute cap ends it regardless of use. Both are env-tunable so a deployment can shorten them without
# a code change. A valid request slides the idle clock (throttled). Revocation (logout, password
# change, disable, admin revoke) deletes the row immediately and is independent of these.
SESSION_IDLE_TTL_S = float(os.getenv("ALIS_SESSION_IDLE_TTL_S", str(30 * 24 * 3600)))       # 30 days
SESSION_ABSOLUTE_TTL_S = float(os.getenv("ALIS_SESSION_ABSOLUTE_TTL_S", str(90 * 24 * 3600)))  # 90 days
_SESSION_SLIDE_MIN_S = 60.0  # don't rewrite last_seen more than once a minute per session


def _token_key(token: str) -> str:
    """What is STORED for a session: the SHA-256 of the bearer token, never the token itself. The vault's
    at-rest promise ('a copy of the database alone reveals nothing') must hold for the sessions table too — a
    stolen uiapi.db must not yield live, replayable tokens. The client keeps the plaintext token; every lookup
    hashes the presented token and matches on the stored digest. (Deploying this invalidates pre-existing
    plaintext sessions once — users simply sign in again.)"""
    return hashlib.sha256((token or "").encode("utf-8")).hexdigest()


def _uid(prefix: str) -> str:
    return f"{prefix}-{secrets.token_hex(8)}"


def _snippet(content: str, q: str, width: int = 90) -> str:
    """A short window of `content` centered on the first case-insensitive hit."""
    if not content:
        return ""
    if not q:
        return content[:width].strip()
    i = content.lower().find(q.lower())
    if i < 0:
        return content[:width].strip()
    start = max(0, i - width // 3)
    end = min(len(content), i + len(q) + width)
    s = content[start:end].strip()
    return ("… " if start > 0 else "") + s + (" …" if end < len(content) else "")


class _FrozenCursor:
    """Snapshot of a SQLite cursor so callers can iterate after the connection lock is released."""

    def __init__(self, cur: sqlite3.Cursor):
        self._rows = cur.fetchall()
        self.lastrowid = cur.lastrowid
        self.rowcount = cur.rowcount
        self.description = cur.description
        self._i = 0

    def fetchone(self):
        if self._i >= len(self._rows):
            return None
        row = self._rows[self._i]
        self._i += 1
        return row

    def fetchall(self):
        rest = self._rows[self._i:]
        self._i = len(self._rows)
        return rest

    def __iter__(self):
        return iter(self._rows)


class _SerialSqlite:
    """One SQLite connection shared by FastAPI's threadpool. Serialize every use."""

    def __init__(self, conn: sqlite3.Connection):
        self._conn = conn
        self._lock = threading.RLock()

    def execute(self, *args, **kwargs):
        with self._lock:
            return _FrozenCursor(self._conn.execute(*args, **kwargs))

    def executemany(self, *args, **kwargs):
        with self._lock:
            return _FrozenCursor(self._conn.executemany(*args, **kwargs))

    def executescript(self, *args, **kwargs):
        with self._lock:
            return self._conn.executescript(*args, **kwargs)

    def commit(self):
        with self._lock:
            return self._conn.commit()

    def rollback(self):
        with self._lock:
            return self._conn.rollback()

    def close(self):
        with self._lock:
            return self._conn.close()

    @contextmanager
    def transaction(self):
        """Hold the connection lock for a multi-statement SQLite transaction."""
        with self._lock:
            try:
                yield
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise


class Store:
    def __init__(self, path: Path = DB_PATH):
        self.path = Path(path)
        protect_sqlite_files(self.path)
        conn = sqlite3.connect(str(self.path), check_same_thread=False, timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=5000")
        self.db = _SerialSqlite(conn)
        self.db.executescript(_SCHEMA)
        self._migrate()
        self.db.commit()
        self._seed_admin()
        protect_sqlite_files(self.path)

    def _migrate(self) -> None:
        """Add columns to pre-existing DBs: display_name + disabled (users), starred (conversations)."""
        ucols = {r["name"] for r in self.db.execute("PRAGMA table_info(users)")}
        if "display_name" not in ucols:
            self.db.execute("ALTER TABLE users ADD COLUMN display_name TEXT")
        if "disabled" not in ucols:
            self.db.execute("ALTER TABLE users ADD COLUMN disabled INTEGER NOT NULL DEFAULT 0")
        self.db.execute(
            "UPDATE users SET display_name = username WHERE display_name IS NULL OR display_name = ''"
        )
        ccols = {r["name"] for r in self.db.execute("PRAGMA table_info(conversations)")}
        if "starred" not in ccols:
            self.db.execute("ALTER TABLE conversations ADD COLUMN starred INTEGER NOT NULL DEFAULT 0")
        # Session idle tracking. Additive: older code ignores the column, so a rollback is clean and
        # existing sessions keep working (seeded to created_at).
        scols = {r["name"] for r in self.db.execute("PRAGMA table_info(sessions)")}
        if "last_seen" not in scols:
            self.db.execute("ALTER TABLE sessions ADD COLUMN last_seen REAL")
            self.db.execute("UPDATE sessions SET last_seen = created_at WHERE last_seen IS NULL")
        # Exactly one admin, enforced by the database. The roster can't carry the role either.
        self.db.execute("UPDATE roster SET role = ? WHERE role = ?", (MEMBER_ROLE, ADMIN_ROLE))
        admins = self.db.execute("SELECT COUNT(*) AS n FROM users WHERE role = ?", (ADMIN_ROLE,)).fetchone()["n"]
        if admins > 1:
            raise RuntimeError(f"{admins} admin accounts exist, and only one is allowed. Remove the others first.")
        self.db.execute("CREATE UNIQUE INDEX IF NOT EXISTS one_admin ON users(role) WHERE role = 'admin'")
        # Sign-in is case-insensitive, so two accounts differing only by case could never both be reached.
        try:
            self.db.execute("CREATE UNIQUE INDEX IF NOT EXISTS users_username_ci ON users(lower(username))")
            self.db.execute("CREATE UNIQUE INDEX IF NOT EXISTS users_email_ci ON users(lower(email)) WHERE email <> ''")
        except sqlite3.IntegrityError as e:
            raise RuntimeError("Two accounts differ only by the case of a username or email. Rename one first.") from e
        self.db.execute("""CREATE TABLE IF NOT EXISTS audit_archives (
            name TEXT PRIMARY KEY, sha256 TEXT NOT NULL, entries INTEGER NOT NULL, first_ts REAL, last_ts REAL,
            cleared_by TEXT NOT NULL, cleared_at REAL NOT NULL)""")
        self.db.execute("CREATE TABLE IF NOT EXISTS system_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_by TEXT, updated_at REAL NOT NULL)")
        self.db.execute("""CREATE TABLE IF NOT EXISTS user_settings (
            user_id TEXT NOT NULL, key TEXT NOT NULL, value TEXT NOT NULL, updated_at REAL NOT NULL, PRIMARY KEY (user_id, key))""")
        self.db.execute("""CREATE TABLE IF NOT EXISTS user_secrets (
            user_id TEXT NOT NULL, name TEXT NOT NULL, blob BLOB NOT NULL, created_at REAL NOT NULL, updated_at REAL NOT NULL,
            PRIMARY KEY (user_id, name))""")
        self.db.execute("""CREATE TABLE IF NOT EXISTS connector_types (
            id TEXT PRIMARY KEY, label TEXT NOT NULL, description TEXT NOT NULL, approved INTEGER NOT NULL DEFAULT 0,
            approved_by TEXT, approved_at REAL)""")
        self.db.execute("""CREATE TABLE IF NOT EXISTS connectors (
            id TEXT PRIMARY KEY, user_id TEXT NOT NULL, type_id TEXT NOT NULL, name TEXT NOT NULL, config TEXT NOT NULL,
            enabled INTEGER NOT NULL DEFAULT 1, disabled_by TEXT, created_at REAL NOT NULL)""")
        self.db.execute("CREATE INDEX IF NOT EXISTS connectors_user ON connectors(user_id)")
        self.db.executemany("INSERT OR IGNORE INTO connector_types (id, label, description) VALUES (?,?,?)", CONNECTOR_TYPES)
        self._migrate_connector_configs()
        self.db.execute("CREATE TABLE IF NOT EXISTS login_failures (key TEXT NOT NULL, ts REAL NOT NULL)")
        self.db.execute("CREATE INDEX IF NOT EXISTS login_failures_key ON login_failures(key, ts)")
        self.db.execute("""CREATE TABLE IF NOT EXISTS account_requests (
            id TEXT PRIMARY KEY, user_id TEXT NOT NULL, kind TEXT NOT NULL, state TEXT NOT NULL,
            proposed TEXT NOT NULL DEFAULT '', requester_note TEXT NOT NULL DEFAULT '',
            admin_note TEXT NOT NULL DEFAULT '', resolved_by TEXT NOT NULL DEFAULT '',
            created_at REAL NOT NULL, resolved_at REAL, expires_at REAL NOT NULL)""")
        self.db.execute("CREATE INDEX IF NOT EXISTS account_requests_user ON account_requests(user_id, state)")
        # Account-request archive. Additive: `archived_at` NULL means "in the working queue". Archiving never
        # touches `state`, so an archived request can't read as pending again. `previous` is the value an
        # approval replaced (empty on rows resolved before this column existed; never back-filled). Older
        # code names its columns on INSERT and ignores these, so a rollback opens this database unchanged.
        acols = {r["name"] for r in self.db.execute("PRAGMA table_info(account_requests)")}
        if "archived_at" not in acols:
            self.db.execute("ALTER TABLE account_requests ADD COLUMN archived_at REAL")
        if "archived_by" not in acols:
            self.db.execute("ALTER TABLE account_requests ADD COLUMN archived_by TEXT NOT NULL DEFAULT ''")
        if "previous" not in acols:
            self.db.execute("ALTER TABLE account_requests ADD COLUMN previous TEXT NOT NULL DEFAULT ''")
        # The capability a conversation was opened under, when the client declared one. NULL on every row
        # made before this column, and on any made by a client that doesn't declare it: those are never
        # checked, so they keep working exactly as before. Additive and ignored by older code.
        ccols = {r["name"] for r in self.db.execute("PRAGMA table_info(conversations)")}
        if "capability" not in ccols:
            self.db.execute("ALTER TABLE conversations ADD COLUMN capability TEXT")
        rcols = {r["name"] for r in self.db.execute("PRAGMA table_info(resumable_uploads)")}
        if "capability" not in rcols:
            self.db.execute("ALTER TABLE resumable_uploads ADD COLUMN capability TEXT")

    def _migrate_connector_configs(self) -> None:
        """Encrypt old connector JSON without returning legacy credentials to a browser.

        The complete old JSON is retained only in the per-user vault under a separate legacy name,
        allowing an operator to migrate it deliberately. The connector row is replaced with a
        validated public projection. New rows never use this path.
        """
        rows = self.db.execute("SELECT id, user_id, config FROM connectors WHERE config NOT LIKE 'v1:%'").fetchall()
        for row in rows:
            raw = row["config"]
            try:
                old = json.loads(raw)
            except (TypeError, ValueError):
                old = {}
            public = public_legacy_config(old)
            try:
                public = validate_public_config(public)
            except UserError:
                public = {}
            legacy_name = f"connector-legacy:{row['id']}"
            self.db.execute(
                "INSERT INTO user_secrets (user_id, name, blob, created_at, updated_at) VALUES (?,?,?,?,?) "
                "ON CONFLICT (user_id, name) DO UPDATE SET blob = excluded.blob, updated_at = excluded.updated_at",
                (row["user_id"], legacy_name, vault.seal(row["user_id"], legacy_name, str(raw)), _now(), _now()),
            )
            blob = vault.seal(row["user_id"], f"connector-config:{row['id']}", json.dumps(public, separators=(",", ":")))
            encoded = "v1:" + base64.b64encode(blob).decode("ascii")
            self.db.execute("UPDATE connectors SET config = ? WHERE id = ?", (encoded, row["id"]))

    # --- users / auth --------------------------------------------------------
    @staticmethod
    def _secret(password: str) -> bytes:
        """bcrypt reads 72 bytes, and refuses more rather than ignoring them."""
        return (password or "").encode("utf-8")[:72]

    def _seed_admin(self) -> None:
        cur = self.db.execute("SELECT COUNT(*) AS n FROM users")
        if cur.fetchone()["n"] == 0:
            # Development-only account; never created unless explicitly requested.
            if os.getenv("ALIS_SEED_DEV_ADMIN") == "1":
                self.create_user("admin", "admin", email="admin", display_name="Admin", role="admin")

    def create_user(
        self,
        username: str,
        password: str,
        email: str = "",
        display_name: str = "",
        role: str = "member",
    ) -> str:
        uid = _uid("user")
        username, email = username.strip(), (email or "").strip().lower()
        for candidate in {username, email} - {""}:
            if self._find_user(candidate):
                raise sqlite3.IntegrityError(f"{candidate!r} already identifies an account")
        ph = bcrypt.hashpw(self._secret(password), bcrypt.gensalt()).decode("utf-8")
        self.db.execute(
            "INSERT INTO users (id, username, email, display_name, password_hash, role, created_at) "
            "VALUES (?,?,?,?,?,?,?)",
            (uid, username, email, display_name or username, ph, role, _now()),
        )
        self.db.commit()
        return uid

    def verify_login(self, identifier: str, password: str) -> Optional[sqlite3.Row]:
        """Accept username OR email, whatever the case, on an exact match. A DISABLED account never
        authenticates, even with the right password. The password check runs whether or not the account
        exists, so the time taken doesn't say which names are real."""
        row = self._find_user(identifier)
        stored = row["password_hash"].encode("utf-8") if row else _NO_SUCH_USER
        matched = bcrypt.checkpw(self._secret(password), stored)
        return row if matched and row and not row["disabled"] else None

    def account_key(self, identifier: str) -> str:
        """What sign-in limits count against. One account has one key, by username or email, in any case. A name
        that isn't an account gets a key of its own and counts the same way, so limits don't reveal which is which."""
        row = self._find_user(identifier)
        return f"account:{row['id']}" if row else f"name:{(identifier or '').strip().lower()}"

    def login_wait(self, keys: dict) -> int:
        """Seconds until these keys may try again, or 0. `keys` is {scope: key}."""
        now, wait = _now(), 0.0
        for scope, key in keys.items():
            limit, window = LOGIN_LIMITS[scope]
            hits = [r["ts"] for r in self.db.execute(
                "SELECT ts FROM login_failures WHERE key = ? AND ts > ? ORDER BY ts", (key, now - window))]
            if len(hits) >= limit:
                wait = max(wait, hits[-limit] + window - now)
        return int(wait) + 1 if wait else 0

    def login_failed(self, keys: dict) -> None:
        now = _now()
        self.db.executemany("INSERT INTO login_failures (key, ts) VALUES (?, ?)", [(k, now) for k in keys.values()])
        self.db.execute("DELETE FROM login_failures WHERE ts < ?", (now - max(w for _, w in LOGIN_LIMITS.values()),))
        self.db.commit()

    def lockouts(self) -> list[dict]:
        """Who's locked out right now: each source or account over its limit, in words an admin can read."""
        now, out = _now(), []
        for r in self.db.execute("SELECT key, COUNT(*) AS n FROM login_failures WHERE ts > ? GROUP BY key", (now - max(w for _, w in LOGIN_LIMITS.values()),)):
            scope = "pair" if r["key"].startswith("pair:") else "source" if r["key"].startswith("source:") else "account"
            wait = self.login_wait({scope: r["key"]})
            if wait:
                who = r["key"].split(":", 1)[1]
                for uid in {part for part in who.replace("|", " ").split() if part.startswith(("account:", "user-"))}:
                    row = self.user_for_id(uid.removeprefix("account:"))
                    who = who.replace(uid, row["username"] if row else "a removed account")
                out.append({"scope": scope, "who": who.removeprefix("name:"), "failures": r["n"], "wait": wait})
        return sorted(out, key=lambda x: -x["wait"])

    def clear_lockouts(self) -> int:
        n = self.db.execute("DELETE FROM login_failures").rowcount
        self.db.commit()
        return n

    def login_clear(self, *keys: str) -> None:
        self.db.executemany("DELETE FROM login_failures WHERE key = ?", [(k,) for k in keys])
        self.db.commit()

    def create_session(self, user_id: str) -> str:
        token = secrets.token_urlsafe(32)
        now = _now()
        self.db.execute(
            "INSERT INTO sessions (token, user_id, created_at, last_seen) VALUES (?,?,?,?)",
            (_token_key(token), user_id, now, now),   # store the digest; the plaintext token is returned once
        )
        self.db.commit()
        return token

    def purge_expired_sessions(self) -> int:
        """Delete sessions past the idle or absolute lifetime. Opportunistic (called on login) and
        safe to run on a schedule."""
        now = _now()
        n = self.db.execute(
            "DELETE FROM sessions WHERE (? - created_at) > ? OR (? - COALESCE(last_seen, created_at)) > ?",
            (now, SESSION_ABSOLUTE_TTL_S, now, SESSION_IDLE_TTL_S),
        ).rowcount
        self.db.commit()
        return n

    def revoke_user_sessions(self, user_id: str) -> int:
        """Sign a user out of every session (their own 'sign out everywhere')."""
        n = self.db.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,)).rowcount
        self.db.commit()
        return n

    def user_for_id(self, user_id: str) -> Optional[sqlite3.Row]:
        return self.db.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()

    def user_for_token(self, token: str) -> Optional[sqlite3.Row]:
        key = _token_key(token)
        sess = self.db.execute(
            "SELECT user_id, created_at, last_seen FROM sessions WHERE token = ?", (key,)
        ).fetchone()
        if sess is None:
            return None
        now = _now()
        created = sess["created_at"]
        last = sess["last_seen"] if sess["last_seen"] is not None else created
        # Expired by idle or absolute lifetime: delete the row and present as no session.
        if (now - created) > SESSION_ABSOLUTE_TTL_S or (now - last) > SESSION_IDLE_TTL_S:
            self.db.execute("DELETE FROM sessions WHERE token = ?", (key,))
            self.db.commit()
            return None
        user = self.db.execute(
            "SELECT * FROM users WHERE id = ? AND disabled = 0", (sess["user_id"],)
        ).fetchone()
        if user is None:
            return None
        # Sliding renewal, throttled so an active session isn't rewritten on every request.
        if (now - last) > _SESSION_SLIDE_MIN_S:
            self.db.execute("UPDATE sessions SET last_seen = ? WHERE token = ?", (now, key))
            self.db.commit()
        return user

    def delete_session(self, token: str) -> None:
        self.db.execute("DELETE FROM sessions WHERE token = ?", (_token_key(token),))
        self.db.commit()

    # --- roster (authorize self-registration; does NOT create accounts) -------
    @staticmethod
    def _norm_email(email: str) -> str:
        return (email or "").strip().lower()

    def seed_roster(self, entries: list[dict]) -> int:
        """Pre-load authorized user emails. Idempotent (INSERT OR IGNORE — re-seeding
        never clobbers an entry or its `registered` flag). Returns the count newly added.
        `entries` = [{"email":..., "display_name":?, "role":?}]. Authorizes sign-up only, and never as admin."""
        added = 0
        for e in entries:
            email = self._norm_email(e.get("email", ""))
            if not email or "@" not in email:
                continue
            cur = self.db.execute(
                "INSERT OR IGNORE INTO roster (email, display_name, role, added_at) VALUES (?,?,?,?)",
                (email, (e.get("display_name") or "").strip(),
                 MEMBER_ROLE if e.get("role") == ADMIN_ROLE else (e.get("role") or MEMBER_ROLE), _now()),
            )
            added += cur.rowcount
        self.db.commit()
        return added

    def roster_entry(self, email: str) -> Optional[sqlite3.Row]:
        return self.db.execute(
            "SELECT * FROM roster WHERE email = ?", (self._norm_email(email),)
        ).fetchone()

    def is_on_roster(self, email: str) -> bool:
        return self.roster_entry(email) is not None

    def list_roster(self) -> list[dict]:
        return [dict(r) for r in self.db.execute("SELECT * FROM roster ORDER BY added_at")]

    # --- self-registration (roster-gated) ------------------------------------
    def email_taken(self, email: str) -> bool:
        email = self._norm_email(email)
        return self.db.execute(
            "SELECT 1 FROM users WHERE email = ? OR username = ? LIMIT 1", (email, email)
        ).fetchone() is not None

    def register_user(self, email: str, password: str, display_name: str = "") -> str:
        """Self-registration. Enforces, in order: roster authorization, no duplicate, and the
        password policy. Raises RegistrationError on any failure. The user sets their OWN
        password (bcrypt-hashed via create_user). username = email."""
        from authpolicy import WeakPassword, validate_password

        email = self._norm_email(email)
        entry = self.roster_entry(email)
        if entry is None:
            raise RegistrationError("not_on_roster", "This email is not authorized to register.")
        if self.email_taken(email):
            raise RegistrationError("already_registered", "An account for this email already exists.")
        try:
            validate_password(password, email=email)
        except WeakPassword as e:
            raise RegistrationError("weak_password", str(e))
        name = (display_name or entry["display_name"] or email.split("@", 1)[0]).strip()
        # Sign-up never grants admin, whatever a roster row says.
        role = entry["role"] if entry["role"] and entry["role"] != ADMIN_ROLE else MEMBER_ROLE
        uid = self.create_user(email, password, email=email, display_name=name, role=role)
        self.db.execute("UPDATE roster SET registered = 1 WHERE email = ?", (email,))
        self.db.commit()
        return uid

    # --- admin password reset (NO email egress; sealed) ----------------------
    def admin_reset_password(self, identifier: str, new_password: str) -> bool:
        """Set a new bcrypt hash for the user matching username OR email. Returns False if no
        such user. NO email is sent — the admin conveys the new password out-of-band (the box
        stays sealed). Existing sessions are revoked so the old password can't ride a live token."""
        from authpolicy import WeakPassword, validate_password

        ident = identifier.strip()
        row = self.db.execute(
            "SELECT * FROM users WHERE username = ? OR email = ? LIMIT 1", (ident, ident.lower())
        ).fetchone()
        if not row:
            return False
        try:
            validate_password(new_password, email=row["email"] or "")
        except WeakPassword as e:
            raise RegistrationError("weak_password", str(e))
        ph = bcrypt.hashpw(self._secret(new_password), bcrypt.gensalt()).decode("utf-8")
        self.db.execute("UPDATE users SET password_hash = ? WHERE id = ?", (ph, row["id"]))
        self.db.execute("DELETE FROM sessions WHERE user_id = ?", (row["id"],))  # revoke old sessions
        self.db.commit()
        return True

    def change_own_password(self, user_id: str, current: str, new: str, keep_token: Optional[str] = None) -> None:
        """Authenticated password change. Other sessions end; this token can stay. Conversations stay put."""
        from authpolicy import WeakPassword, validate_password

        row = self.user_for_id(user_id)
        if not row:
            raise UserError("no such user")
        if not bcrypt.checkpw(self._secret(current), row["password_hash"].encode("utf-8")):
            raise UserError("The current password is not correct.")
        try:
            validate_password(new, email=row["email"] or "")
        except WeakPassword as e:
            raise UserError(str(e)) from None
        if current == new:
            raise UserError("Choose a different password.")
        ph = bcrypt.hashpw(self._secret(new), bcrypt.gensalt()).decode("utf-8")
        self.db.execute("UPDATE users SET password_hash = ? WHERE id = ?", (ph, user_id))
        if keep_token:
            # Compare against the STORED digest, not the plaintext token — otherwise the current session's row
            # (stored hashed) never equals the plaintext keep_token and this would revoke EVERY session,
            # including the one the caller asked to keep.
            self.db.execute("DELETE FROM sessions WHERE user_id = ? AND token != ?",
                            (user_id, _token_key(keep_token)))
        else:
            self.db.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
        self.db.commit()

    def expire_stale_account_requests(self) -> int:
        now = _now()
        n = self.db.execute(
            "UPDATE account_requests SET state = 'expired', resolved_at = ? "
            "WHERE state = 'pending' AND expires_at < ?",
            (now, now),
        ).rowcount
        if n:
            self.db.commit()
        return n

    def _public_account_request(self, row: sqlite3.Row, *, for_admin: bool = False) -> dict:
        out = {
            "id": row["id"],
            "kind": row["kind"],
            "state": row["state"],
            "proposed": row["proposed"] or "",
            "requester_note": row["requester_note"] or "",
            "admin_note": row["admin_note"] or "",
            "resolved_by": row["resolved_by"] or "",
            "created_at": row["created_at"],
            "resolved_at": row["resolved_at"],
            "expires_at": row["expires_at"],
        }
        if for_admin:
            owner = self.user_for_id(row["user_id"])
            out["user_id"] = row["user_id"]
            out["username"] = owner["username"] if owner else ""
            out["display_name"] = owner["display_name"] if owner else ""
            out["email"] = owner["email"] if owner else ""
            # The archive is the admin's working-queue flag, so only the admin's view carries it.
            out["previous"] = row["previous"] or ""
            out["resolved_by_name"] = self._account_name(row["resolved_by"])
            out["archived"] = row["archived_at"] is not None
            out["archived_at"] = row["archived_at"]
            out["archived_by"] = row["archived_by"] or ""
            out["archived_by_name"] = self._account_name(row["archived_by"])
        return out

    def _account_name(self, user_id: str) -> str:
        """The username behind a stored user id, or the id itself if that account is gone."""
        if not user_id:
            return ""
        row = self.user_for_id(user_id)
        return row["username"] if row else user_id

    def get_account_request(self, request_id: str, *, for_admin: bool = False) -> Optional[dict]:
        self.expire_stale_account_requests()
        row = self.db.execute("SELECT * FROM account_requests WHERE id = ?", (request_id,)).fetchone()
        return self._public_account_request(row, for_admin=for_admin) if row else None

    def list_account_requests(self, user_id: Optional[str] = None, state: Optional[str] = None,
                              *, for_admin: bool = False, archived: str = "include",
                              kind: Optional[str] = None, who: Optional[str] = None,
                              start: Optional[float] = None, end: Optional[float] = None,
                              limit: Optional[int] = None) -> list[dict]:
        """Requests, newest first. `archived` says whether archived ones are left out, shown alone, or included
        (the default here, so a member's own list and every earlier caller see what they always did). `who`
        matches the requester's username, email or name, or the requested value; `start`/`end` bound when the
        request was made."""
        self.expire_stale_account_requests()
        clauses, args = [], []
        if user_id:
            clauses.append("r.user_id = ?")
            args.append(user_id)
        if state:
            if state not in ACCOUNT_REQUEST_STATES:
                raise UserError("Unknown request state.")
            clauses.append("r.state = ?")
            args.append(state)
        if archived not in ACCOUNT_REQUEST_ARCHIVE_VIEWS:
            raise UserError("Unknown archive view.")
        if archived == "exclude":
            clauses.append("r.archived_at IS NULL")
        elif archived == "only":
            clauses.append("r.archived_at IS NOT NULL")
        if kind:
            if kind not in ACCOUNT_REQUEST_KINDS:
                raise UserError("Unknown request type.")
            clauses.append("r.kind = ?")
            args.append(kind)
        needle = (who or "").strip().lower()
        if needle:
            # instr, not LIKE: what the admin typed is matched literally, with no wildcard characters.
            clauses.append("(instr(lower(COALESCE(u.username, '')), ?) > 0 OR instr(lower(COALESCE(u.email, '')), ?) > 0 "
                           "OR instr(lower(COALESCE(u.display_name, '')), ?) > 0 OR instr(lower(r.proposed), ?) > 0)")
            args += [needle] * 4
        if start is not None:
            clauses.append("r.created_at >= ?")
            args.append(float(start))
        if end is not None:
            clauses.append("r.created_at <= ?")
            args.append(float(end))
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        tail = ""
        if limit is not None:
            tail = " LIMIT ?"
            args.append(max(1, min(int(limit), 1000)))
        rows = self.db.execute(
            f"SELECT r.* FROM account_requests r LEFT JOIN users u ON u.id = r.user_id {where} "
            f"ORDER BY r.created_at DESC{tail}", args
        ).fetchall()
        return [self._public_account_request(r, for_admin=for_admin) for r in rows]

    def account_request_counts(self) -> dict:
        """How many requests sit in each view of the admin's queue. A state counts only what isn't archived."""
        self.expire_stale_account_requests()
        counts = {s: 0 for s in ACCOUNT_REQUEST_STATES}
        for r in self.db.execute("SELECT state, COUNT(*) AS n FROM account_requests WHERE archived_at IS NULL GROUP BY state"):
            if r["state"] in counts:
                counts[r["state"]] = r["n"]
        counts["archived"] = self.db.execute(
            "SELECT COUNT(*) AS n FROM account_requests WHERE archived_at IS NOT NULL").fetchone()["n"]
        return counts

    def _set_account_request_archived(self, request_id: str, archive: bool, admin_id: str, actor: str) -> dict:
        """Move a completed request out of the working queue, or back into it. Only the archive flag changes:
        the request's state, values, notes and dates are left exactly as they were, and nothing is deleted. A
        pending request can't be archived, and neither direction can make a request pending. The audit entry is
        written in the same transaction, so there is no archive or restore without its record."""
        self.expire_stale_account_requests()
        now = _now()
        with self.db.transaction():
            row = self.db.execute("SELECT * FROM account_requests WHERE id = ?", (request_id,)).fetchone()
            if not row:
                raise UserError("no such request")
            if archive:
                if row["state"] == "pending":
                    raise UserError("A pending request can't be archived. Approve or reject it first.")
                if row["archived_at"] is not None:
                    raise UserError("This request is already archived.")
                self.db.execute(
                    "UPDATE account_requests SET archived_at = ?, archived_by = ? "
                    "WHERE id = ? AND state != 'pending' AND archived_at IS NULL", (now, admin_id, request_id))
            else:
                if row["archived_at"] is None:
                    raise UserError("This request isn't archived.")
                self.db.execute(
                    "UPDATE account_requests SET archived_at = NULL, archived_by = '' WHERE id = ?", (request_id,))
            owner = self.user_for_id(row["user_id"])
            self.db.execute(
                "INSERT INTO audit (id, ts, actor, action, target, detail, level) VALUES (?,?,?,?,?,?,?)",
                (_uid("aud"), now, actor or "system",
                 "admin.account_request.archived" if archive else "admin.account_request.unarchived",
                 owner["username"] if owner else row["user_id"],
                 f"{row['kind']}; {row['state']}; request {request_id}", "info"),
            )
        return self.get_account_request(request_id, for_admin=True) or {}

    def archive_account_request(self, request_id: str, admin_id: str, actor: str) -> dict:
        return self._set_account_request_archived(request_id, True, admin_id, actor)

    def unarchive_account_request(self, request_id: str, admin_id: str, actor: str) -> dict:
        return self._set_account_request_archived(request_id, False, admin_id, actor)

    def create_account_request(self, user_id: str, kind: str, proposed: str = "",
                               requester_note: str = "") -> dict:
        if kind not in ACCOUNT_REQUEST_KINDS:
            raise UserError("That kind of request is not accepted.")
        self.expire_stale_account_requests()
        user = self.user_for_id(user_id)
        if not user:
            raise UserError("no such user")
        proposed = (proposed or "").strip()
        note = (requester_note or "").strip()[:500]
        if kind == "display_name":
            if not proposed or len(proposed) > 80:
                raise UserError("Choose a name of 1 to 80 characters.")
            if proposed == (user["display_name"] or ""):
                raise UserError("That's already the name on this account.")
        elif kind == "email":
            email = proposed.lower()
            if not _EMAIL.fullmatch(email):
                raise UserError("That doesn't look like an email address.")
            if email == (user["email"] or ""):
                raise UserError("That's already the email on this account.")
            other = self._find_user(email)
            if other and other["id"] != user_id:
                raise UserError("That email already belongs to an account.")
            proposed = email
        else:
            proposed = ""
        existing = self.db.execute(
            "SELECT id FROM account_requests WHERE user_id = ? AND kind = ? AND state = 'pending'",
            (user_id, kind),
        ).fetchone()
        now = _now()
        expires = now + ACCOUNT_REQUEST_TTL
        if existing:
            self.db.execute(
                "UPDATE account_requests SET proposed = ?, requester_note = ?, created_at = ?, expires_at = ? WHERE id = ?",
                (proposed, note, now, expires, existing["id"]),
            )
            self.db.commit()
            return self.get_account_request(existing["id"]) or {}
        rid = _uid("areq")
        self.db.execute(
            "INSERT INTO account_requests (id, user_id, kind, state, proposed, requester_note, admin_note, "
            "resolved_by, created_at, resolved_at, expires_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (rid, user_id, kind, "pending", proposed, note, "", "", now, None, expires),
        )
        self.db.commit()
        return self.get_account_request(rid) or {}

    def request_password_recovery(self, identifier: str) -> None:
        """Create a pending recovery request if the account exists. Callers must not disclose whether it did."""
        row = self._find_user(identifier)
        if not row or row["disabled"]:
            return
        self.create_account_request(row["id"], "password_recovery")

    def resolve_account_request(self, request_id: str, state: str, resolver_id: str,
                                admin_note: str = "") -> dict:
        self.expire_stale_account_requests()
        row = self.db.execute("SELECT * FROM account_requests WHERE id = ?", (request_id,)).fetchone()
        if not row:
            raise UserError("no such request")
        if row["state"] == "expired":
            raise UserError("This request expired. Ask the person to submit it again.")
        if row["state"] != "pending":
            raise UserError("This request was already resolved.")
        if state not in ("approved", "rejected"):
            raise UserError("A request is approved or rejected.")
        note = (admin_note or "").strip()[:500]
        previous = ""   # what an approval replaced, kept so the request still reads in full later
        if state == "approved":
            owner = self.user_for_id(row["user_id"])
            ident = owner["username"] if owner else ""
            if row["kind"] == "display_name" and ident:
                previous = owner["display_name"] or ""
                self.update_user(ident, display_name=row["proposed"])
            elif row["kind"] == "email" and ident:
                previous = owner["email"] or ""
                self.update_user(ident, email=row["proposed"])
        now = _now()
        self.db.execute(
            "UPDATE account_requests SET state = ?, admin_note = ?, resolved_by = ?, resolved_at = ?, previous = ? "
            "WHERE id = ?",
            (state, note, resolver_id, now, previous, request_id),
        )
        self.db.commit()
        return self.get_account_request(request_id, for_admin=True) or {}

    # --- admin: account management (all server-side; callers gate on role) ----
    def list_users(self) -> list[dict]:
        """Registered accounts (no password material). For the admin console user list."""
        rows = self.db.execute(
            "SELECT id, username, email, display_name, role, disabled, created_at "
            "FROM users ORDER BY created_at"
        ).fetchall()
        return [dict(r) for r in rows]

    def _find_user(self, identifier: str) -> Optional[sqlite3.Row]:
        """The account this username or email names, in any case, on an exact match. Username wins a tie."""
        ident = (identifier or "").strip().lower()
        if not ident:
            return None
        return self.db.execute(
            "SELECT * FROM users WHERE lower(username) = ? OR lower(email) = ? "
            "ORDER BY lower(username) = ? DESC LIMIT 1", (ident, ident, ident)
        ).fetchone()

    def update_user(self, identifier: str, *, username: Optional[str] = None, email: Optional[str] = None,
                    display_name: Optional[str] = None) -> Optional[dict]:
        """Change an account's username, email, or name. A username or email already naming another account is
        refused. Returns the updated row, or None if there's no such account."""
        row = self._find_user(identifier)
        if not row:
            return None
        changes = {}
        if username is not None:
            username = username.strip()
            if not _USERNAME.fullmatch(username):
                raise UserError("A username is 3 to 64 letters, digits, dots, dashes, underscores, or @.")
            changes["username"] = username
        if email is not None:
            email = email.strip().lower()
            if email and not _EMAIL.fullmatch(email):
                raise UserError("That doesn't look like an email address.")
            changes["email"] = email
        if display_name is not None:
            changes["display_name"] = display_name.strip()
        for value in {changes.get("username"), changes.get("email")} - {None, ""}:
            other = self._find_user(value)
            if other and other["id"] != row["id"]:
                raise UserError("That username or email already belongs to another account.")
        if changes:
            self.db.execute(f"UPDATE users SET {', '.join(f'{k} = ?' for k in changes)} WHERE id = ?",
                            (*changes.values(), row["id"]))
            self.db.commit()
        u = self.user_for_id(row["id"])
        return {"id": u["id"], "username": u["username"], "email": u["email"],
                "display_name": u["display_name"], "role": u["role"], "disabled": bool(u["disabled"])}

    def set_user_disabled(self, identifier: str, disabled: bool) -> Optional[dict]:
        """Disable/enable an account. Disabling also revokes its live sessions so it's locked
        out immediately. Returns the updated public row, or None if no such user."""
        row = self._find_user(identifier)
        if not row:
            return None
        self.db.execute("UPDATE users SET disabled = ? WHERE id = ?", (1 if disabled else 0, row["id"]))
        if disabled:
            self.db.execute("DELETE FROM sessions WHERE user_id = ?", (row["id"],))
        self.db.commit()
        u = self.user_for_id(row["id"])
        return {"id": u["id"], "username": u["username"], "email": u["email"],
                "display_name": u["display_name"], "role": u["role"], "disabled": bool(u["disabled"])}

    def remove_roster(self, email: str) -> bool:
        """Remove a roster authorization. Does NOT delete an already-registered account; it just
        revokes future self-registration for that email. Returns True if a row was removed."""
        cur = self.db.execute("DELETE FROM roster WHERE email = ?", (self._norm_email(email),))
        self.db.commit()
        return cur.rowcount > 0

    # --- audit sink (LOCAL ONLY — never an egress) ---------------------------
    def record_audit(self, actor: str, action: str, target: str = "", detail: str = "",
                     level: str = "info") -> None:
        self.db.execute(
            "INSERT INTO audit (id, ts, actor, action, target, detail, level) VALUES (?,?,?,?,?,?,?)",
            (_uid("aud"), _now(), actor or "system", action, target, detail, level),
        )
        self.db.commit()

    @staticmethod
    def _audit_where(*, action=None, level=None, user=None, start=None, end=None, text=None, before=None) -> tuple:
        where, args = [], []
        if action:
            where.append("(action = ? OR action LIKE ?)")
            args += [action, f"{action}.%"]
        if level:
            where.append("level = ?")
            args.append(level)
        if user:
            where.append("lower(actor) = ?")
            args.append(user.strip().lower())
        if start is not None:
            where.append("ts >= ?")
            args.append(float(start))
        if end is not None:
            where.append("ts <= ?")
            args.append(float(end))
        if text:
            where.append("(target LIKE ? OR detail LIKE ? OR actor LIKE ? OR action LIKE ?)")
            args += [f"%{text}%"] * 4
        if before is not None:
            where.append("ts < ?")
            args.append(float(before))
        return (" WHERE " + " AND ".join(where) if where else ""), args

    def audit_page(self, limit: int = 50, **filters) -> dict:
        """One page of the audit log, newest first. `next` is what to pass as `before` for the page after it."""
        limit = max(1, min(int(limit), 500))
        where, args = self._audit_where(**filters)
        rows = [dict(r) for r in self.db.execute(f"SELECT * FROM audit{where} ORDER BY ts DESC LIMIT ?", (*args, limit + 1))]
        counted = {k: v for k, v in filters.items() if k != "before"}
        cwhere, cargs = self._audit_where(**counted)
        total = self.db.execute(f"SELECT COUNT(*) AS n FROM audit{cwhere}", cargs).fetchone()["n"]
        return {"audit": rows[:limit], "next": rows[limit - 1]["ts"] if len(rows) > limit else None, "total": total}

    def audit_rows(self, **filters) -> list[dict]:
        """Every entry matching, oldest first, for an export."""
        where, args = self._audit_where(**filters)
        return [dict(r) for r in self.db.execute(f"SELECT * FROM audit{where} ORDER BY ts", args)]

    def audit_facets(self) -> dict:
        """What the log's filters can offer: its action types and who acted."""
        actions = sorted({r["action"] for r in self.db.execute("SELECT DISTINCT action FROM audit")})
        actors = sorted({r["actor"] for r in self.db.execute("SELECT DISTINCT actor FROM audit") if r["actor"]}, key=str.lower)
        return {"actions": actions, "families": sorted({a.split(".")[0] for a in actions}), "actors": actors}

    def clear_audit(self, actor: str) -> dict:
        """Empty the audit log, keeping it. The entries go to a checksummed archive first, and are only removed once
        that file reads back complete. Who cleared it, when, and the archive's checksum go in the new log and in a
        table clearing can't reach, so a clear can't be silent."""
        rows = self.audit_rows()
        folder = self.path.parent / "audit-archives"
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        name = f"audit-{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(3)}.jsonl.gz"
        temporary, final = folder / f"{name}.part", folder / name
        with gzip.open(temporary, "wt", encoding="utf-8") as out:
            for row in rows:
                out.write(json.dumps(row, sort_keys=True) + "\n")
        with gzip.open(temporary, "rt", encoding="utf-8") as back:
            if sum(1 for _ in back) != len(rows):
                temporary.unlink(missing_ok=True)
                raise RuntimeError("The archive didn't read back complete, so nothing was cleared.")
        digest = hashlib.sha256(temporary.read_bytes()).hexdigest()
        os.chmod(temporary, 0o600)
        os.replace(temporary, final)
        now = _now()
        self.db.execute("INSERT INTO audit_archives (name, sha256, entries, first_ts, last_ts, cleared_by, cleared_at) "
                        "VALUES (?,?,?,?,?,?,?)", (name, digest, len(rows), rows[0]["ts"] if rows else None,
                                                   rows[-1]["ts"] if rows else None, actor, now))
        self.db.execute("DELETE FROM audit")
        self.db.commit()
        self.record_audit(actor, "admin.audit_cleared", target=name,
                          detail=f"{len(rows)} entries archived first, sha256 {digest}", level="warn")
        return {"archive": name, "sha256": digest, "entries": len(rows)}

    def audit_archives(self) -> list[dict]:
        folder = self.path.parent / "audit-archives"
        out = []
        for r in self.db.execute("SELECT * FROM audit_archives ORDER BY cleared_at DESC"):
            row, path = dict(r), folder / r["name"]
            row["intact"] = path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest() == r["sha256"]
            out.append(row)
        return out

    def audit_archive_path(self, name: str) -> Optional[Path]:
        known = self.db.execute("SELECT 1 FROM audit_archives WHERE name = ?", (name,)).fetchone()
        path = self.path.parent / "audit-archives" / name
        return path if known and path.is_file() else None

    # --- admin: one account's whole picture ----------------------------------
    def users_overview(self) -> list[dict]:
        out = []
        for u in self.list_users():
            names = [n.lower() for n in (u["username"], u.get("email")) if n]
            marks = ",".join("?" * len(names))
            last = self.db.execute(f"SELECT MAX(ts) AS t FROM audit WHERE action = 'auth.login' AND lower(actor) IN ({marks})", names).fetchone()["t"]
            u.update(last_login=last, conversations=self.db.execute("SELECT COUNT(*) AS n FROM conversations WHERE user_id = ?", (u["id"],)).fetchone()["n"],
                     sessions=self.db.execute("SELECT COUNT(*) AS n FROM sessions WHERE user_id = ?", (u["id"],)).fetchone()["n"],
                     locked=self.login_wait({"account": self.account_key(u["username"])}) > 0)
            out.append(u)
        return out

    def user_activity(self, identifier: str, limit: int = 100, before: Optional[float] = None) -> Optional[dict]:
        """An account's audit trail and what it has done: as actor, or as the target of someone else's action."""
        row = self._find_user(identifier)
        if not row:
            return None
        names = [n.lower() for n in (row["username"], row["email"]) if n]
        marks = ",".join("?" * len(names))
        limit = max(1, min(int(limit), 500))
        cursor, cargs = ("AND ts < ?", [before]) if before is not None else ("", [])
        rows = [dict(r) for r in self.db.execute(
            f"SELECT * FROM audit WHERE (lower(actor) IN ({marks}) OR lower(target) IN ({marks})) {cursor} ORDER BY ts DESC LIMIT ?",
            (*names, *names, *cargs, limit + 1))]
        jobs = {r["mode"]: r["n"] for r in self.db.execute("SELECT mode, COUNT(*) AS n FROM jobs WHERE user_id = ? GROUP BY mode", (row["id"],))}
        return {"audit": rows[:limit], "next": rows[limit - 1]["ts"] if len(rows) > limit else None,
                "jobs": jobs, "uploads": self.db.execute("SELECT COUNT(*) AS n FROM uploads WHERE user_id = ?", (row["id"],)).fetchone()["n"],
                "conversations": [{"id": c["id"], "title": c["title"], "mode": c["mode"], "updated_at": c["updated_at"]}
                                  for c in self.list_conversations(row["id"])[:25]]}

    def unlock_account(self, identifier: str) -> bool:
        key = self.account_key(identifier)
        self.db.execute("DELETE FROM login_failures WHERE key = ? OR key LIKE ?", (key, f"pair:%|{key}"))
        self.db.commit()
        return True

    def revoke_sessions(self, identifier: str) -> int:
        row = self._find_user(identifier)
        if not row:
            return 0
        n = self.db.execute("DELETE FROM sessions WHERE user_id = ?", (row["id"],)).rowcount
        self.db.commit()
        return n

    def delete_user(self, identifier: str) -> Optional[dict]:
        """Remove an account and what's its own: conversations, jobs, uploads, sessions, and its roster entry, so it
        can't simply sign up again. The audit log and review decisions stay, because they're the record of what
        happened. The admin can't be deleted. What the compute node holds is returned for the caller to remove."""
        row = self._find_user(identifier)
        if not row:
            return None
        if row["role"] == ADMIN_ROLE:
            raise UserError("The admin account can't be deleted.")
        uid = row["id"]
        leftovers = {"sessions": self.user_upload_conversations(uid), "renders": self.conversation_render_jobs(uid),
                     "resumables": self.unclaimed_resumables(uid)}
        self.clear_conversations(uid)
        for table in ("jobs", "uploads", "resumable_uploads", "sessions", "user_settings", "user_secrets", "connectors", "account_requests"):
            self.db.execute(f"DELETE FROM {table} WHERE user_id = ?", (uid,))
        if row["email"]:
            self.db.execute("DELETE FROM roster WHERE lower(email) = ?", (row["email"].lower(),))
        self.unlock_account(row["username"])
        self.db.execute("DELETE FROM users WHERE id = ?", (uid,))
        self.db.commit()
        return leftovers

    def get_system_setting(self, key: str, default: Any = None) -> Any:
        row = self.db.execute("SELECT value FROM system_settings WHERE key = ?", (key,)).fetchone()
        return json.loads(row["value"]) if row else default

    def set_system_setting(self, key: str, value: Any, by: str) -> None:
        self.db.execute("INSERT INTO system_settings (key, value, updated_by, updated_at) VALUES (?,?,?,?) ON CONFLICT (key) DO UPDATE SET "
                        "value = excluded.value, updated_by = excluded.updated_by, updated_at = excluded.updated_at", (key, json.dumps(value), by, _now()))
        self.db.commit()

    def ai_provider_usage(self) -> dict:
        """For the admin: how many external providers each user has stored, and how many keys the vault holds
        for them. Counts only. No name, address or key leaves this method, and nothing here is contacted."""
        users, total = [], 0
        for r in self.db.execute(
                "SELECT u.username, s.value FROM user_settings s JOIN users u ON u.id = s.user_id "
                "WHERE s.key = 'ai_providers' ORDER BY lower(u.username)"):
            try:
                stored = json.loads(r["value"])
            except (TypeError, ValueError):
                stored = []
            n = len(stored) if isinstance(stored, list) else 0
            if n:
                users.append({"username": r["username"], "providers": n})
                total += n
        keys = self.db.execute("SELECT COUNT(*) AS n FROM user_secrets WHERE name LIKE 'aiprovider:%'").fetchone()["n"]
        return {"users": users, "providers": total, "stored_keys": keys}

    # --- what's a user's own: settings, secrets, connectors. Every call names the user. ---
    def get_settings(self, user_id: str) -> dict:
        return {r["key"]: json.loads(r["value"]) for r in self.db.execute("SELECT key, value FROM user_settings WHERE user_id = ?", (user_id,))}

    def set_setting(self, user_id: str, key: str, value: Any) -> None:
        self.db.execute("INSERT INTO user_settings (user_id, key, value, updated_at) VALUES (?,?,?,?) "
                        "ON CONFLICT (user_id, key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
                        (user_id, key, json.dumps(value), _now()))
        self.db.commit()

    def put_secret(self, user_id: str, name: str, value: str) -> None:
        now = _now()
        self.db.execute("INSERT INTO user_secrets (user_id, name, blob, created_at, updated_at) VALUES (?,?,?,?,?) "
                        "ON CONFLICT (user_id, name) DO UPDATE SET blob = excluded.blob, updated_at = excluded.updated_at",
                        (user_id, name, vault.seal(user_id, name, value), now, now))
        self.db.commit()

    def list_secrets(self, user_id: str) -> list[dict]:
        """Names and dates. No route returns a value, to the owner or anyone else."""
        return [dict(r) for r in self.db.execute("SELECT name, created_at, updated_at FROM user_secrets WHERE user_id = ? ORDER BY name", (user_id,))]

    def read_secret(self, user_id: str, name: str) -> Optional[str]:
        """For the code that uses a secret on its owner's behalf. Never for a response."""
        row = self.db.execute("SELECT blob FROM user_secrets WHERE user_id = ? AND name = ?", (user_id, name)).fetchone()
        return vault.unseal(user_id, name, row["blob"]) if row else None

    def delete_secret(self, user_id: str, name: str) -> bool:
        n = self.db.execute("DELETE FROM user_secrets WHERE user_id = ? AND name = ?", (user_id, name)).rowcount
        self.db.commit()
        return n > 0

    def connector_types(self, approved_only: bool = True) -> list[dict]:
        sql = "SELECT * FROM connector_types" + (" WHERE approved = 1" if approved_only else "") + " ORDER BY label"
        return [dict(r) for r in self.db.execute(sql)]

    def set_connector_type(self, type_id: str, approved: bool, by: str) -> bool:
        n = self.db.execute("UPDATE connector_types SET approved = ?, approved_by = ?, approved_at = ? WHERE id = ?",
                            (1 if approved else 0, by, _now(), type_id)).rowcount
        if not approved:
            self.db.execute("UPDATE connectors SET enabled = 0, disabled_by = ? WHERE type_id = ?", (f"type withdrawn by {by}", type_id))
        self.db.commit()
        return n > 0

    @staticmethod
    def _connector(row: sqlite3.Row) -> dict:
        data = dict(row)
        raw = data["config"]
        if isinstance(raw, str) and raw.startswith("v1:"):
            try:
                blob = base64.b64decode(raw[3:], validate=True)
                raw = vault.unseal(data["user_id"], f"connector-config:{data['id']}", blob)
            except (ValueError, vault.VaultError):
                # Keep the row visible and removable, but never return ciphertext or a partial
                # config. The UI can label this Unreadable from status and preserve ownership.
                return {**data, "config": None, "workstation": None, "scopes": [],
                        "status": "unreadable",
                        "status_detail": "configuration could not be decrypted; remove and recreate it",
                        "last_seen_at": None, "enabled": bool(data["enabled"])}
        try:
            config = json.loads(raw)
        except (TypeError, ValueError):
            return {**data, "config": None, "workstation": None, "scopes": [],
                    "status": "unreadable",
                    "status_detail": "configuration is invalid; remove and recreate it",
                    "last_seen_at": None, "enabled": bool(data["enabled"])}
        enabled = bool(data["enabled"])
        return {
            **data,
            "config": config,
            "workstation": config.get("workstation") if isinstance(config, dict) else None,
            "scopes": config.get("scopes", []) if isinstance(config, dict) else [],
            # This is deliberately not "connected": no probe/session exists in this release.
            "status": "recorded",
            "status_detail": "operator disabled" if not enabled else None,
            "last_seen_at": None,
            "enabled": enabled,
        }

    def add_connector(self, user_id: str, type_id: str, name: str, config: dict) -> dict:
        if not self.db.execute("SELECT 1 FROM connector_types WHERE id = ? AND approved = 1", (type_id,)).fetchone():
            raise UserError("That connector type isn't approved here.")
        cid = _uid("conn")
        config = validate_public_config(config)
        # Connector metadata may be shown back to its owner, but it is still sensitive deployment
        # state. Keep it encrypted beside the per-user secrets rather than as queryable SQLite text.
        blob = vault.seal(user_id, f"connector-config:{cid}", json.dumps(config, ensure_ascii=False, separators=(",", ":")))
        encoded = "v1:" + base64.b64encode(blob).decode("ascii")
        self.db.execute("INSERT INTO connectors (id, user_id, type_id, name, config, created_at) VALUES (?,?,?,?,?,?)",
                        (cid, user_id, type_id, name.strip()[:120] or type_id, encoded, _now()))
        self.db.commit()
        return self.get_connector(user_id, cid)

    def get_connector(self, user_id: str, connector_id: str) -> Optional[dict]:
        row = self.db.execute("SELECT * FROM connectors WHERE id = ? AND user_id = ?", (connector_id, user_id)).fetchone()
        return self._connector(row) if row else None

    def list_connectors(self, user_id: str) -> list[dict]:
        return [self._connector(r) for r in self.db.execute("SELECT * FROM connectors WHERE user_id = ? ORDER BY created_at", (user_id,))]

    def delete_connector(self, user_id: str, connector_id: str) -> bool:
        n = self.db.execute("DELETE FROM connectors WHERE id = ? AND user_id = ?", (connector_id, user_id)).rowcount
        self.db.execute("DELETE FROM user_secrets WHERE user_id = ? AND name = ?", (user_id, f"connector:{connector_id}"))
        self.db.execute("DELETE FROM user_secrets WHERE user_id = ? AND name = ?", (user_id, f"connector-legacy:{connector_id}"))
        self.db.execute("DELETE FROM user_secrets WHERE user_id = ? AND name = ?", (user_id, f"connector-config:{connector_id}"))
        self.db.commit()
        return n > 0

    def all_connectors(self) -> list[dict]:
        """For the admin: which user has which connector, and its state. Not its configuration or secret."""
        rows = self.db.execute("SELECT c.id, c.type_id, c.name, c.enabled, c.disabled_by, c.created_at, u.username "
                               "FROM connectors c JOIN users u ON u.id = c.user_id ORDER BY u.username, c.created_at")
        return [{**dict(r), "enabled": bool(r["enabled"])} for r in rows]

    def set_connector_enabled(self, connector_id: str, enabled: bool, by: str) -> bool:
        n = self.db.execute("UPDATE connectors SET enabled = ?, disabled_by = ? WHERE id = ?",
                            (1 if enabled else 0, None if enabled else by, connector_id)).rowcount
        self.db.commit()
        return n > 0

    def list_audit(self, limit: int = 100, level: Optional[str] = None) -> list[dict]:
        limit = max(1, min(int(limit), 500))
        if level:
            rows = self.db.execute(
                "SELECT * FROM audit WHERE level = ? ORDER BY ts DESC LIMIT ?", (level, limit)
            ).fetchall()
        else:
            rows = self.db.execute(
                "SELECT * FROM audit ORDER BY ts DESC LIMIT ?", (limit,)
            ).fetchall()
        return [dict(r) for r in rows]

    # --- conversations / messages -------------------------------------------
    @staticmethod
    def new_conversation_id() -> str:
        return _uid("conv")

    def create_conversation(self, user_id: str, title: str, mode: str, cid: Optional[str] = None,
                            capability: Optional[str] = None) -> str:
        """`capability` is recorded only when the client declared the capability it opened this conversation
        under. It is written here, once, and no method changes it afterwards."""
        cid = cid or self.new_conversation_id()
        now = _now()
        self.db.execute(
            "INSERT INTO conversations (id, user_id, title, mode, capability, created_at, updated_at) VALUES (?,?,?,?,?,?,?)",
            (cid, user_id, title[:80] or "Untitled", mode, capability or None, now, now),
        )
        self.db.commit()
        return cid

    def list_conversations(self, user_id: str) -> list[dict]:
        rows = self.db.execute(
            "SELECT * FROM conversations WHERE user_id = ? ORDER BY updated_at DESC",
            (user_id,),
        ).fetchall()
        return [dict(r) for r in rows]

    def get_conversation(self, user_id: str, cid: str) -> Optional[dict]:
        r = self.db.execute(
            "SELECT * FROM conversations WHERE id = ? AND user_id = ?", (cid, user_id)
        ).fetchone()
        return dict(r) if r else None

    # --- Recents actions (per-user; all scoped by user_id) -------------------
    def set_starred(self, user_id: str, cid: str, starred: bool) -> bool:
        cur = self.db.execute(
            "UPDATE conversations SET starred = ? WHERE id = ? AND user_id = ?",
            (1 if starred else 0, cid, user_id),
        )
        self.db.commit()
        return cur.rowcount > 0

    def rename_conversation(self, user_id: str, cid: str, title: str) -> bool:
        cur = self.db.execute(
            "UPDATE conversations SET title = ? WHERE id = ? AND user_id = ?",
            (title.strip()[:120] or "Untitled", cid, user_id),
        )
        self.db.commit()
        return cur.rowcount > 0

    def delete_conversation(self, user_id: str, cid: str) -> bool:
        owned = self.db.execute(
            "SELECT 1 FROM conversations WHERE id = ? AND user_id = ?", (cid, user_id)
        ).fetchone()
        if not owned:
            return False
        self.db.execute("DELETE FROM messages WHERE conversation_id = ?", (cid,))
        self.db.execute("DELETE FROM jobs WHERE conversation_id = ?", (cid,))
        self.db.execute("DELETE FROM conversations WHERE id = ? AND user_id = ?", (cid, user_id))
        self.db.commit()
        return True

    def clear_conversations(self, user_id: str) -> int:
        cids = [r["id"] for r in self.db.execute(
            "SELECT id FROM conversations WHERE user_id = ?", (user_id,))]
        for cid in cids:
            self.db.execute("DELETE FROM messages WHERE conversation_id = ?", (cid,))
            self.db.execute("DELETE FROM jobs WHERE conversation_id = ?", (cid,))
        self.db.execute("DELETE FROM conversations WHERE user_id = ?", (user_id,))
        self.db.commit()
        return len(cids)

    def add_message(self, cid: str, role: str, content: str, meta: Optional[dict] = None) -> dict:
        mid = _uid("msg")
        now = _now()
        self.db.execute(
            "INSERT INTO messages (id, conversation_id, role, content, meta, created_at) VALUES (?,?,?,?,?,?)",
            (mid, cid, role, content, json.dumps(meta or {}), now),
        )
        self.db.execute("UPDATE conversations SET updated_at = ? WHERE id = ?", (now, cid))
        self.db.commit()
        return {"id": mid, "conversation_id": cid, "role": role, "content": content,
                "meta": meta or {}, "created_at": now}

    def list_messages(self, cid: str) -> list[dict]:
        rows = self.db.execute(
            "SELECT * FROM messages WHERE conversation_id = ? ORDER BY created_at ASC", (cid,)
        ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["meta"] = json.loads(d.get("meta") or "{}")
            out.append(d)
        return out

    # --- search: "find across my work" (per-user) ---------------------------
    def search(self, user_id: str, q: str, limit: int = 30) -> dict:
        """Search the signed-in user's work. Returns grouped results.

        conversations — title OR message-content match (with a snippet).
        results       — past job-derived assistant messages (a checklist check, a
                        document read) matching the query.
        documents     — this user's own uploads, by filename.
        reviews       — flagged assistant results that need (or already have) sign-off.
        knowledge     — filled in by the route, from the compute node's archive.
        Empty groups are honest (status + note), never faked.
        """
        q = (q or "").strip()
        like = f"%{q}%"

        convs: dict[str, dict] = {}
        if q:
            for r in self.db.execute(
                "SELECT * FROM conversations WHERE user_id=? AND title LIKE ? ORDER BY updated_at DESC LIMIT ?",
                (user_id, like, limit),
            ):
                convs[r["id"]] = {"id": r["id"], "title": r["title"], "mode": r["mode"],
                                  "snippet": "", "updated_at": r["updated_at"]}
            for r in self.db.execute(
                "SELECT c.id cid, c.title, c.mode, c.updated_at, m.content FROM messages m "
                "JOIN conversations c ON c.id = m.conversation_id "
                "WHERE c.user_id=? AND m.content LIKE ? ORDER BY c.updated_at DESC LIMIT 120",
                (user_id, like),
            ):
                if r["cid"] not in convs:
                    convs[r["cid"]] = {"id": r["cid"], "title": r["title"], "mode": r["mode"],
                                       "snippet": _snippet(r["content"], q), "updated_at": r["updated_at"]}
        else:
            for r in self.db.execute(
                "SELECT * FROM conversations WHERE user_id=? ORDER BY updated_at DESC LIMIT ?",
                (user_id, limit),
            ):
                convs[r["id"]] = {"id": r["id"], "title": r["title"], "mode": r["mode"],
                                  "snippet": "", "updated_at": r["updated_at"]}
        conversations = sorted(convs.values(), key=lambda x: x["updated_at"], reverse=True)

        # results = assistant messages that came from a job (a real run)
        results = []
        for r in self.db.execute(
            "SELECT m.id, m.conversation_id, m.content, m.meta, c.title, c.mode, m.created_at "
            "FROM messages m JOIN conversations c ON c.id = m.conversation_id "
            "WHERE c.user_id=? AND m.role='assistant' ORDER BY m.created_at DESC LIMIT 200",
            (user_id,),
        ):
            meta = json.loads(r["meta"] or "{}")
            if not meta.get("job_id"):
                continue
            hay = f"{r['content'] or ''} {r['title'] or ''}".lower()
            if q and q.lower() not in hay:
                continue
            results.append({
                "id": r["id"], "conversation_id": r["conversation_id"], "title": r["title"],
                "mode": r["mode"], "snippet": _snippet(r["content"], q),
                "provenance": meta.get("provenance_summary"),
                "requires_human_review": bool(meta.get("requires_human_review")),
            })
            if len(results) >= limit:
                break

        reviews = [r for r in results if r.get("requires_human_review")]

        documents = [{"id": r["upload_id"], "conversation_id": r["conversation_id"], "title": r["filename"],
                      "snippet": f'In "{r["title"]}"' if r["title"] else "", "mode": r["mode"], "kind": "upload"}
                     for r in self.db.execute(
                         "SELECT u.upload_id, u.conversation_id, u.filename, c.title, c.mode FROM uploads u "
                         "JOIN conversations c ON c.id = u.conversation_id WHERE u.user_id = ? AND u.filename LIKE ? "
                         "ORDER BY u.created_at DESC LIMIT ?", (user_id, like, limit))]
        return {
            "conversations": {"status": "ok", "items": conversations},
            "documents": {"status": "ok", "items": documents},
            "results": {"status": "ok", "items": results},
            "reviews": {"status": "ok", "items": reviews},
        }

    # --- jobs (link a submitted job to its conversation for save-on-result) --
    def record_job(self, job_id: str, conversation_id: str, user_id: str, mode: str) -> None:
        self.db.execute(
            "INSERT OR REPLACE INTO jobs (job_id, conversation_id, user_id, mode, saved, created_at) "
            "VALUES (?,?,?,?,COALESCE((SELECT saved FROM jobs WHERE job_id=?),0),?)",
            (job_id, conversation_id, user_id, mode, job_id, _now()),
        )
        self.db.commit()

    # --- uploads (a conversation with uploads is an orchestrator session of the same id) --
    def record_upload(self, upload_id: str, conversation_id: str, user_id: str, job_id: str,
                      filename: str, size: int, sha256: str) -> None:
        self.db.execute(
            "INSERT INTO uploads (upload_id, conversation_id, user_id, job_id, filename, size, sha256, created_at) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (upload_id, conversation_id, user_id, job_id, filename, size, sha256, _now()))
        self.db.commit()

    def recent_uploads(self, user_id: str, limit: int = 5) -> list[dict]:
        """This user's own uploads, newest first, from when they really arrived."""
        return [dict(r) for r in self.db.execute(
            "SELECT u.filename, u.created_at, c.title AS conversation FROM uploads u "
            "LEFT JOIN conversations c ON c.id = u.conversation_id WHERE u.user_id = ? "
            "ORDER BY u.created_at DESC, u.rowid DESC LIMIT ?", (user_id, limit))]

    def conversation_has_uploads(self, conversation_id: str) -> bool:
        return self.db.execute("SELECT 1 FROM uploads WHERE conversation_id = ? LIMIT 1",
                               (conversation_id,)).fetchone() is not None

    def user_upload_conversations(self, user_id: str) -> list[str]:
        return [r["conversation_id"] for r in self.db.execute(
            "SELECT conversation_id FROM uploads WHERE user_id = ? UNION "
            "SELECT conversation_id FROM resumable_uploads WHERE user_id = ? AND conversation_new = 0", (user_id, user_id))]

    def unclaimed_resumables(self, user_id: str) -> list[str]:
        """Chunked uploads still partial whose conversation doesn't exist yet."""
        return [r["upload_id"] for r in self.db.execute(
            "SELECT upload_id FROM resumable_uploads WHERE user_id = ? AND conversation_new = 1", (user_id,))]

    def active_uploads(self, conversation_id: str) -> list[dict]:
        """Uploads whose result hasn't been saved yet, so a reopened conversation can resume showing them."""
        return [dict(r) for r in self.db.execute(
            "SELECT u.upload_id, u.job_id, u.filename, u.size FROM uploads u JOIN jobs j ON j.job_id = u.job_id "
            "WHERE u.conversation_id = ? AND j.saved = 0 ORDER BY u.created_at", (conversation_id,))]

    def active_jobs(self, conversation_id: str) -> list[dict]:
        """Chat jobs whose assistant message hasn't been saved. Document-read jobs stay on active_uploads."""
        return [dict(r) for r in self.db.execute(
            "SELECT j.job_id, j.mode FROM jobs j "
            "WHERE j.conversation_id = ? AND j.saved = 0 "
            "AND j.job_id NOT IN (SELECT job_id FROM uploads WHERE conversation_id = ?) "
            "ORDER BY j.created_at",
            (conversation_id, conversation_id),
        )]

    def forget_uploads(self, conversation_id: str) -> None:
        self.db.execute("DELETE FROM uploads WHERE conversation_id = ?", (conversation_id,))
        self.db.execute("DELETE FROM resumable_uploads WHERE conversation_id = ?", (conversation_id,))
        self.db.commit()

    def upload_recorded(self, upload_id: str) -> bool:
        return self.db.execute("SELECT 1 FROM uploads WHERE upload_id = ?", (upload_id,)).fetchone() is not None

    def record_resumable(self, upload_id: str, conversation_id: str, user_id: str, filename: str, size: int,
                         conversation_new: bool, capability: Optional[str] = None) -> None:
        self.db.execute(
            "INSERT INTO resumable_uploads (upload_id, conversation_id, user_id, filename, size, conversation_new, "
            "capability, created_at) VALUES (?,?,?,?,?,?,?,?)",
            (upload_id, conversation_id, user_id, filename, size, int(conversation_new), capability or None, _now()))
        self.db.commit()

    def get_resumable(self, user_id: str, upload_id: str) -> Optional[dict]:
        r = self.db.execute("SELECT * FROM resumable_uploads WHERE upload_id = ? AND user_id = ?",
                            (upload_id, user_id)).fetchone()
        return dict(r) if r else None

    def resumable_conversation_created(self, upload_id: str) -> None:
        self.db.execute("UPDATE resumable_uploads SET conversation_new = 0 WHERE upload_id = ?", (upload_id,))
        self.db.commit()

    def forget_resumable(self, upload_id: str) -> None:
        self.db.execute("DELETE FROM resumable_uploads WHERE upload_id = ?", (upload_id,))
        self.db.commit()

    def conversation_has_resumable(self, conversation_id: str) -> bool:
        return self.db.execute("SELECT 1 FROM resumable_uploads WHERE conversation_id = ? LIMIT 1",
                               (conversation_id,)).fetchone() is not None

    def conversation_render_jobs(self, user_id: str, cid: Optional[str] = None) -> list[str]:
        """Image refinement jobs of a user, or of one of their conversations. Their files live on the compute node."""
        sql = "SELECT job_id FROM jobs WHERE user_id = ? AND mode = 'rendering_refinement'"
        args = [user_id] + ([cid] if cid else [])
        return [r["job_id"] for r in self.db.execute(sql + (" AND conversation_id = ?" if cid else ""), args)]

    def get_job(self, job_id: str) -> Optional[dict]:
        r = self.db.execute("SELECT * FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
        return dict(r) if r else None

    def job_result_message(self, job_id: str) -> Optional[dict]:
        """The saved assistant message a job produced, with its metadata, or None if it has none yet."""
        job = self.get_job(job_id)
        if not job:
            return None
        for r in self.db.execute(
                "SELECT * FROM messages WHERE conversation_id = ? AND role = 'assistant' ORDER BY created_at DESC",
                (job["conversation_id"],)):
            meta = json.loads(r["meta"] or "{}")
            if meta.get("job_id") == job_id:
                return {**dict(r), "meta": meta}
        return None

    def get_message(self, message_id: str) -> Optional[dict]:
        r = self.db.execute("SELECT * FROM messages WHERE id = ?", (message_id,)).fetchone()
        return {**dict(r), "meta": json.loads(r["meta"] or "{}")} if r else None

    def mark_job_saved(self, job_id: str) -> None:
        self.db.execute("UPDATE jobs SET saved = 1 WHERE job_id = ?", (job_id,))
        self.db.commit()

    def save_job_result_once(self, job_id: str, conversation_id: str, content: str, meta: dict) -> bool:
        """Atomically persist the first terminal result for a job.

        Two browser polls can arrive concurrently. Claiming `jobs.saved` separately from inserting
        the message allowed duplicate assistant messages; the transaction makes retrieval idempotent.
        """
        now = _now()
        mid = _uid("msg")
        with self.db.transaction():
            row = self.db.execute("SELECT saved FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
            if not row or row["saved"]:
                return False
            self.db.execute(
                "INSERT INTO messages (id, conversation_id, role, content, meta, created_at) VALUES (?,?,?,?,?,?)",
                (mid, conversation_id, "assistant", content, json.dumps(meta or {}), now),
            )
            self.db.execute("UPDATE conversations SET updated_at = ? WHERE id = ?", (now, conversation_id))
            self.db.execute("UPDATE jobs SET saved = 1 WHERE job_id = ? AND saved = 0", (job_id,))
        return True

    # --- review decision-of-record (durable sign-off over flagged results) ----
    # The signature lives HERE (BFF-durable, beside users/audit), not on the orchestrator:
    # orchestrator JobStatus is ephemeral RAM by design — the wrong lifecycle for a sign-off.
    VALID_REVIEW_STATES = ("approved", "rejected")

    @staticmethod
    def _artifact_hash_for_row(content: Optional[str], meta_json: Optional[str]) -> str:
        """sha256 over the EXACT persisted bytes a reviewer sees: the human-readable result
        plus its `meta` (which carries `raw`, the full orchestrator envelope). Canonical
        sorted-key JSON so the digest is stable across equal content and changes iff the
        bytes change. This is what binds a sign-off to the artifact it certified."""
        try:
            meta = json.loads(meta_json or "{}")
        except (TypeError, ValueError):
            meta = {}
        payload = json.dumps({"content": content or "", "meta": meta},
                             sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        return "sha256:" + hashlib.sha256(payload.encode("utf-8")).hexdigest()

    @staticmethod
    def _is_flagged(meta: dict) -> bool:
        return bool(meta.get("requires_human_review"))

    def artifact_hash(self, message_id: str) -> Optional[str]:
        """Live hash of the persisted result message, or None if it does not exist."""
        r = self.db.execute(
            "SELECT content, meta FROM messages WHERE id = ? AND role = 'assistant'", (message_id,)
        ).fetchone()
        return self._artifact_hash_for_row(r["content"], r["meta"]) if r else None

    def _decision_row(self, message_id: str) -> Optional[sqlite3.Row]:
        return self.db.execute(
            "SELECT * FROM review_decisions WHERE message_id = ?", (message_id,)
        ).fetchone()

    def _assemble_item(self, r: sqlite3.Row, meta: dict) -> dict:
        """Shape one flagged artifact for the queue/detail views: current decision, the LIVE
        artifact hash, and `stale` = a decision exists but the bytes have changed under it."""
        live_hash = self._artifact_hash_for_row(r["content"], r["meta"])
        d = self._decision_row(r["id"])
        decision = None
        stale = False
        if d:
            decision = {"state": d["state"], "reviewer_id": d["reviewer_id"],
                        "reviewer_name": d["reviewer_name"], "note": d["note"],
                        "artifact_hash": d["artifact_hash"],
                        "created_at": d["created_at"], "updated_at": d["updated_at"]}
            stale = d["artifact_hash"] != live_hash
        return {
            "message_id": r["id"],
            "job_id": meta.get("job_id"),
            "conversation_id": r["conversation_id"],
            "conversation_title": r["title"],
            "mode": r["mode"],
            "owner_id": r["user_id"],
            "owner_name": r["owner_name"] or r["owner_username"],
            "created_at": r["created_at"],
            "provenance_summary": meta.get("provenance_summary"),
            "state": d["state"] if d else "pending",   # implicit pending = no row
            "artifact_hash": live_hash,
            "stale": stale,
            "decision": decision,
        }

    _ITEM_SELECT = (
        "SELECT m.id, m.conversation_id, m.content, m.meta, m.created_at, "
        "       c.user_id, c.title, c.mode, "
        "       u.display_name AS owner_name, u.username AS owner_username "
        "FROM messages m JOIN conversations c ON c.id = m.conversation_id "
        "JOIN users u ON u.id = c.user_id "
    )

    def get_review_item(self, message_id: str) -> Optional[dict]:
        """One flagged artifact + its current decision + live hash + staleness. Returns None
        if the message does not exist or is not a flagged assistant result."""
        r = self.db.execute(
            self._ITEM_SELECT + "WHERE m.id = ? AND m.role = 'assistant'", (message_id,)
        ).fetchone()
        if not r:
            return None
        meta = json.loads(r["meta"] or "{}")
        return self._assemble_item(r, meta) if self._is_flagged(meta) else None

    def message_owner(self, message_id: str) -> Optional[str]:
        row = self.db.execute("SELECT c.user_id FROM messages m JOIN conversations c ON c.id = m.conversation_id WHERE m.id = ?", (message_id,)).fetchone()
        return row["user_id"] if row else None

    def flagged_queue(self, state: Optional[str] = None, limit: int = 100, owner: Optional[str] = None) -> list[dict]:
        """Flagged results: one user's when `owner` is given, or everyone's for the admin. `state` optionally filters
        on the CURRENT decision: pending | approved | rejected, or 'stale' (a sign-off whose bytes have since changed)."""
        limit = max(1, min(int(limit), 500))
        rows = self.db.execute(
            self._ITEM_SELECT +
            "WHERE m.role = 'assistant' "
            "  AND COALESCE(json_extract(m.meta, '$.requires_human_review'), 0) = 1 "
            "ORDER BY m.created_at DESC"
        ).fetchall()
        items: list[dict] = []
        for r in rows:
            meta = json.loads(r["meta"] or "{}")
            if not self._is_flagged(meta):   # belt-and-braces; json_extract already filtered
                continue
            item = self._assemble_item(r, meta)
            if owner and self.message_owner(item["message_id"]) != owner:
                continue
            if state:
                if state == "stale":
                    if not item["stale"]:
                        continue
                elif item["state"] != state:
                    continue
            items.append(item)
            if len(items) >= limit:
                break
        return items

    def record_review_decision(self, message_id: str, state: str, reviewer_id: str,
                               reviewer_name: str, expected_hash: str,
                               note: str = "") -> dict:
        """Persist a sign-off (approved|rejected) bound to the EXACT bytes reviewed, and append
        an audit row — in ONE transaction, so 'every state change appends audit' is an invariant
        of the store, not a caller's responsibility.

        No decision is written unless `expected_hash` (what the reviewer saw) matches the
        artifact's CURRENT hash. On mismatch it raises ReviewError('artifact_changed') and
        writes NOTHING — a stale sign-off can never silently certify different bytes. Raises
        ReviewError('bad_state'|'not_found') otherwise. Returns the refreshed review item."""
        state = (state or "").strip().lower()
        if state not in self.VALID_REVIEW_STATES:
            raise ReviewError("bad_state", "decision must be 'approved' or 'rejected'.")

        r = self.db.execute(
            "SELECT content, meta FROM messages WHERE id = ? AND role = 'assistant'", (message_id,)
        ).fetchone()
        if not r:
            raise ReviewError("not_found", "no such result to review.")
        meta = json.loads(r["meta"] or "{}")
        if not self._is_flagged(meta):
            raise ReviewError("not_found", "this result is not flagged for review.")

        current_hash = self._artifact_hash_for_row(r["content"], r["meta"])
        if (expected_hash or "").strip() != current_hash:
            # LOUD refusal — the bytes changed since the reviewer saw them. No write.
            raise ReviewError(
                "artifact_changed",
                "the result changed since you reviewed it — re-review the current version.")

        now = _now()
        existing = self._decision_row(message_id)
        if existing:
            self.db.execute(
                "UPDATE review_decisions SET state=?, artifact_hash=?, reviewer_id=?, "
                "reviewer_name=?, note=?, updated_at=? WHERE message_id=?",
                (state, current_hash, reviewer_id, reviewer_name, note, now, message_id),
            )
        else:
            self.db.execute(
                "INSERT INTO review_decisions (id, message_id, job_id, state, artifact_hash, "
                "reviewer_id, reviewer_name, note, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (_uid("rev"), message_id, meta.get("job_id"), state, current_hash,
                 reviewer_id, reviewer_name, note, now, now),
            )
        # same transaction as the decision: the immutable who-did-what record
        self.db.execute(
            "INSERT INTO audit (id, ts, actor, action, target, detail, level) VALUES (?,?,?,?,?,?,?)",
            (_uid("aud"), now, reviewer_name or reviewer_id, "review.signoff", message_id,
             f"{state}; hash={current_hash}" + (f"; note={note[:80]}" if note else ""), "info"),
        )
        self.db.commit()
        return self.get_review_item(message_id)
