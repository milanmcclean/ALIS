# Dell SQLite migration report

Live database before this release:

- Path: `/home/mccleansvc/mcclean-frontend/app-ui/server/data/uiapi.db`
- Size ~312 KB, mode `777`, journal `delete`, `PRAGMA user_version=0`
- Tables: audit, audit_archives, connector_types, conversations, jobs,
  login_failures, messages, resumable_uploads, review_decisions, roster,
  sessions, system_settings, uploads, user_secrets, user_settings, users
- No `account_requests` table
- WAL/SHM absent at observation

Candidate BFF (`Store._migrate` + `_SCHEMA`):

- No destructive `DROP` / `ALTER` that rewrites user rows
- `CREATE TABLE IF NOT EXISTS account_requests` on first open
- `PRAGMA journal_mode=WAL` (creates `-wal` / `-shm`; must be mode `600`)
- Display-name / disabled / starred columns already present on live
- `_seed_admin` does nothing unless the user table is empty **and**
  `ALIS_SEED_DEV_ADMIN=1`
- Vault key path honors `MCCLEAN_VAULT_KEY_FILE` so live secrets keep decrypting

Disposable proof: `test_sqlite_permissions.py` opens a 777 live-like copy,
tightens modes to `700`/`600`, adds `account_requests`, and keeps user `ann`
and conversation `Sheet set A1`. Online `sqlite3.Connection.backup()` round-trip
integrity_check is `ok`.

Required production migrations declared by the release manifest: none.
Required operational step: backup, then mode correction, then start.

Applied at installation: the startup migration added `account_requests`, the
integrity check passed, and existing users and data were kept. See `VALIDATION.md`
at the repository root.
