# deploy/auth: least-privilege restart templates (not installed by default)

Two **review-only** files that replace a wide-open `(ALL) NOPASSWD: ALL` sudo rule
with a least-privilege restart path. Nothing here is installed by being in the repo — each must
be copied into place **with a root console open** (see `INSTALLATION.md`).

## The problem they solve

- A service account with `(ALL) NOPASSWD: ALL` is a large local-privilege liability, and
  should be replaced before real use.
- The service-restart quirk: a **bare** `systemctl restart alis-orchestrator` (no sudo) fails
  on a headless host — there is no interactive polkit agent for an SSH session, so it blocks on
  authentication and times out (`Failed to restart … Connection timed out`). The working
  invocation today is `sudo -n systemctl restart alis-orchestrator`, which only works *because*
  of `NOPASSWD: ALL`.
- So when the operator removes `NOPASSWD: ALL`, the restart path breaks unless it is replaced.

## Pick ONE

| File | Mechanism | Result after install |
|---|---|---|
| `50-alis-manage-units.rules` | polkit JS rule (`/etc/polkit-1/rules.d/`) | **bare** `systemctl restart alis-orchestrator` works — no sudo, no password. Cleanest. |
| `alis-restart.sudoers` | sudoers drop-in (`/etc/sudoers.d/`) | `sudo -n systemctl restart alis-orchestrator` keeps working after `NOPASSWD: ALL` is removed. |

Both are scoped to **only** the `alis-orchestrator` / `alis-parse` units and **only** the
`alis` user. Install one, verify the restart works, then remove the broad sudo rule.

## Verified
- `alis-restart.sudoers` passes `visudo -cf` (syntax OK), and CI checks it on every push.
- On a headless host, bare `systemctl restart` times out, while `sudo -n systemctl restart
  alis-orchestrator` succeeds and the orchestrator comes back `active` with `/health` → 401
  (fail-closed auth intact).

## Why a console
Editing sudo/polkit auth is exactly the class of change that can lock the operator out of a remote
host, so apply these with a physical console as the safety net. This directory only *stages* them
for review.
