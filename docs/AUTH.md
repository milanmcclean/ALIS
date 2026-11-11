# Authentication — roster-gated sign-up + sealed admin reset

Self-owned auth in the BFF (`app-ui/server/`). Keeps the existing **bcrypt** hashing and the
**bearer-token / SQLite session** scheme; preserves per-user owner scoping. Adds real
self-registration and a sealed admin reset. No email / SMTP / outbound capability was added —
the box stays sealed.

## Sign-up — roster-gated
- A **roster** table (`store.py`) holds authorized user emails. **Seeding the roster
  AUTHORIZES self-registration — it does not create accounts.** An email on the roster can sign
  up and set its own password; a non-roster email is **rejected server-side** (403).
- Seed before deploy: `seed_roster.py` (a CSV/file or a single email). Sample: `roster.sample.csv`.
  - `~/alis-frontend/.venv/bin/python seed_roster.py roster.csv`
- `POST /api/auth/register {email, password, display_name?}` → enforces, in order: roster
  authorization → no duplicate (403) → password policy (400) → `create_user` (bcrypt). On success
  the user is logged in. UI: the Login screen's **Create account** toggle.
- Password policy (`authpolicy.validate_password`): ≥10 chars; not trivial/denylisted; not all-same;
  not all-numeric; not the email local-part. (Defaults — tune in `authpolicy.py`.)

## Reset — admin-only, NO email egress
- `POST /api/auth/admin/reset {identifier, new_password}` — **admin role required** (a normal user
  gets 403). Sets a new bcrypt hash and **revokes the target's existing sessions**. **Nothing is
  emailed** — the admin conveys the new password out-of-band (sealed box).
- CLI, as an alternative to the admin console:
  `reset_password.py <email-or-username> [new-password]` — auto-generates a strong password if
  omitted and prints it for the admin to relay.

## Sign-in
- "Username or email" takes either, matched exactly but without regard to case. A wrong password and an unknown
  name fail the same way, with the same timing.

## Sessions
- A session ends after `ALIS_SESSION_IDLE_TTL_S` without use (default 30 days) or `ALIS_SESSION_ABSOLUTE_TTL_S` after
  sign-in (default 90 days), whichever comes first. Use slides the idle clock, at most once a minute.
- `POST /api/auth/logout-all` ends every session of the signed-in account, the current one included. Regardless of these
  limits, signing out ends that session, a password change ends the account's other sessions, and disabling the account
  or an admin's sign-out-everywhere ends all of them.
- The `last_seen` column is added on first start and seeded from `created_at`; older code ignores it.

## Lockouts
- Failures are kept in the database, so a restart doesn't clear them. Five failures for one name from one
  address in 15 minutes lock that pair, twenty lock the account from anywhere, and thirty lock the address.
  A lockout answers `429` with `Retry-After`. The admin can clear one from the console. The client address is
  read from `X-Forwarded-For` only when the request comes from the UI's own proxy on loopback.

## Sealed posture (no new egress)
- New/changed auth code imports only `store` (SQLite), `bcrypt`, `secrets`/stdlib, and the in-memory
  limiter. No `smtplib`/`requests`/`httpx`/`urllib`/`socket`; the only `.connect(` is the local
  SQLite DB. No new dependency. Verified statically + at runtime (BFF holds no non-loopback
  connections).

## Preserved
- bcrypt hashing; bearer-token/SQLite sessions; per-user `user_id` scoping (a new user can't see
  another's Recents/conversations in the BFF TestClient suite). That suite is not complete
  multi-user security acceptance. No accounts are seeded unless `ALIS_SEED_DEV_ADMIN=1`
  (development only).
