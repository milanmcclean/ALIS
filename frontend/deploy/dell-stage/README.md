# Dell front-end / BFF staging package

This directory is the deployable Dell application package, not a description of
one. Install only after production preservation and authorization.

Do not run `apply-to-existing.sh` or `correct-sqlite-mode.sh` against live Dell
from a development tree. Run them on the office PC from the packed tree.

## What is in scope

- React production `dist` + admin `dist-admin`
- FastAPI BFF, SQLite, systemd overlay for **existing** `mcclean-*` names
- Owner-only SQLite modes (`700` / `600`)
- Office HTTPS terminator configuration
- Rollback of the frontend/BFF tree

Not in scope: Spark, Redis, Qdrant, models, GitHub push, production permission
changes, Windows MSI hardware qualification.

## Build the package

From the repository root, on the build machine:

```bash
bash frontend/deploy/dell-stage/pack.sh
```

Output: `frontend/deploy/dell-stage/out/alis-dell-frontend-<shortsha>/`

Contains hashed `frontend/` tree (no `.venv`, no `node_modules`, no `server/data`),
`SOURCE.txt`, `STARTUP.txt`, `ROLLBACK.txt`, `SHA256SUMS`.

## Isolated proof (already automated)

```bash
PYTHONPATH=frontend:frontend/app-ui/server ALIS_ORCH_TOKEN=test-only-token \
  uv run --project frontend python frontend/app-ui/server/test_sqlite_permissions.py
PYTHONPATH=frontend:frontend/app-ui/server ALIS_ORCH_TOKEN=test-only-token \
  uv run --project frontend python frontend/deploy/dell-stage/test_dell_stage.py
```

`test_dell_stage.py` packs, verifies hashes, starts the real BFF against disposable
SQLite with Spark unreachable, and serves the hashed SPA over HTTPS with a
disposable certificate.

## Production sequence (authorization required)

1. Complete the preservation plan backup of Dell SQLite (online backup), env
   files, and the live tree. Do not proceed without hashes.
2. Copy the packed directory to Dell. Verify `SHA256SUMS`.
3. Read-only dry-run (`DRY_RUN=1`; this performs no backup, sync, permission, unit, or service operation):

Run each gate in its own shell, or unset `DRY_RUN` before apply. A leftover
`DRY_RUN=1` would skip the real apply.

```bash
export PACK=/path/to/alis-dell-frontend-<shortsha>
export DEST=/path/to/live/frontend
export DRY_RUN=1 APPLY_STOP=0 APPLY_START=0
sudo -E bash frontend/deploy/dell-stage/apply-to-existing.sh
```

4. SQLite mode correction, only with a verified backup:

```bash
CONFIRM=I_HAVE_A_VERIFIED_BACKUP \
DB=/path/to/live/frontend/app-ui/server/data/uiapi.db \
OWNER=<service account that owns the database> \
sudo -E bash frontend/deploy/dell-stage/correct-sqlite-mode.sh
```

5. One apply, **not started**. If units are active, `APPLY_STOP=1` is required.
   `APPLY_START=1` does not authorize overwrite of a live tree. Do not re-run
   apply to start services.

```bash
export PACK=/path/to/alis-dell-frontend-<shortsha>
export DEST=/path/to/live/frontend
unset DRY_RUN
export APPLY_START=0 APPLY_STOP=1
sudo -E bash frontend/deploy/dell-stage/apply-to-existing.sh
```

6. After backup hashes are recorded, start the units separately:

```bash
sudo systemctl start mcclean-uiapi.service mcclean-frontend.service
```

   Then run `post-install-acceptance.sh` (read-only by default) with
   `ALIS_ACCEPTANCE_DEST` set to the live tree and `ALIS_ACCEPTANCE_LIVE=1`, which
   turns on the checks that only make sense on the installed host (the BFF must
   reach the compute node). A unit reports
   active before it listens, so a health request sent straight after start can be
   refused. The acceptance run first waits up to `ALIS_ACCEPTANCE_READY_TIMEOUT`
   seconds (default 60) for the origin and BFF to answer, and stops with both
   endpoints' last status if they don't.

   The acceptance compares the served SPA with the qualified release's identity in
   `expected-identity.json` (bundle names and hashes). A front-end release that
   changes the bundle must refresh that record from the pack's `SOURCE.txt`
   (`spa_js_asset`, `spa_css_asset` and the `spa_*` hashes) before acceptance runs,
   or the asset checks fail against the new build.

7. HTTPS cut-over is separate. Fill host and certificate paths in
   `overlay/caddy/Caddyfile.office-https`, bind preview to loopback
   (`ALIS_UI_BIND=127.0.0.1` in the frontend drop-in), publish :443, keep
   :8250 loopback. Tailscale remains administrator SSH.

## Schema

No declared destructive migration. Startup `CREATE TABLE IF NOT EXISTS` adds
`account_requests` to the observed live schema (user_version 0). Users and
conversations are preserved. WAL is enabled on first open of the new BFF;
`-wal`/`-shm` must stay mode `600`.

## Password recovery

Supported: administrator `reset_password.py` on the Dell, out of band.
Unsupported: email, magic-link, or grant tokens. The UI says so.

## Rollback

```bash
export PACK=/path/to/alis-dell-frontend-<shortsha>
export DEST=/path/to/live/frontend
export BACKUP=/path/to/live/frontend.prev-TIMESTAMP
export APPLY_START=0
sudo -E bash "$PACK/frontend/deploy/dell-stage/rollback.sh"
```

Set `RESTORE_DB=1` only to replace the migrated database with the backup copy.

## Windows / Tauri

Optional client. Hardware procedure: `frontend/app-ui/docs/WINDOWS_SHELL_ACCEPTANCE.md`.
Not qualified. Do not claim MSI or WebView2 success from this package.
