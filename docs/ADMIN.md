# Admin console

The privileged control surface. **Accounts:** create, edit, disable, delete, reset a password or email, sign a user out everywhere, clear a lockout, and see a user's activity. **Operations:** service health, the models users may choose and the default, loading and unloading a model on the compute node, the event log with detail, filters, paging, export, and clearing that archives first. **Debugging:** service state, logs, and restarts of named services. Users' connectors can be seen and disabled through the admin API.

## The one admin

A deployment has exactly one admin, and it's made on the machine itself:

```bash
cd frontend/app-ui/server
../../.venv/bin/python add_user.py <username> <password> "<Display Name>" <email> --admin
```

Sign-up and the roster never grant the role. A partial unique index in the database refuses a second admin, and the BFF refuses to start on a database that already has two.

`ALIS_SEED_DEV_ADMIN=1` creates a development `admin/admin` account on an empty database. Never use it in production.

## Access control

**To anyone but the admin, the admin surface doesn't exist.**

- **Server:** middleware runs before routing, reads the role from the session's database row, and answers every path under `/api/admin` and `/api/auth/admin` exactly as it answers an unknown path. It's the same 404 for no token, a bad token, a user's token, or a disabled admin, on any method. A guard on the route alone would give the route away, with a 405 for a wrong method or a redirect for a trailing slash. The interactive API docs are off for the same reason.
- **Client:** the console builds to its own bundle, `dist-admin/console.js`, outside the UI's static files. Only the admin's sign-in names it, and the UI then fetches it with the session's token. A user's browser never receives it, and the UI's own bundle doesn't contain the word. `build.sh` checks that.
- **Open health route:** `/api/health` has no sign-in, so it says up or down and nothing else.

`test_admin_hidden.py` proves all of this, and `build.sh` runs it.

The console shares :5174 with the users, so a port rule can't separate them. A path-level rule would be an extra layer; none exists today.

## Before go-live

- [ ] Admin account registered with a strong password.
- [ ] No development accounts in the database.
- [ ] Service-restart privilege limited to named units (`alis-orchestrator`, `alis-uiapi`, `alis-frontend`), with no broad sudo. The front-end installer adds the rule for its two units. The orchestrator's restart button fails on the front-end PC, because that unit runs on the compute node.

## Adding people

Add a user's email to the roster from the console, or with `app-ui/server/seed_roster.py`. They sign up themselves. Resets are by hand
and delivered in person; nothing is emailed, because the system is sealed.

When the console runs on a different host from a service it manages, service control returns a legible "not managed on this host" result
rather than an error.
