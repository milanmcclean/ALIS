# Security

The platform assists; it doesn't certify. Everything it produces starts `unverified`, and only a person can change that. Sign-off is bound to a hash of the exact bytes reviewed, so a later change makes it stale.

## Trust boundaries

| Boundary | Control |
|---|---|
| User to BFF | Roster-gated sign-up, sign-in by username or email, bcrypt passwords, lockouts after repeated failures, server-side role checks |
| User to user | Conversations, uploads, jobs, settings, connectors, and secrets are scoped to their owner. Another user's answers as if it doesn't exist |
| BFF to orchestrator (:8200) | Fail-closed bearer token on every endpoint, including `/health` and uploads, plus a firewall scoped to one host |
| Platform to source files | Read-only OS mount plus `resolve_source_path` confinement |
| Upload to the curated index | Separate per-session collections. Upload code can't name the curated one, and promotion is a manual, reviewed step |
| Uploaded file to the orchestrator | Size cap, type allowlist checked by first bytes, confined spool path, and parsing in separate processes, so a malformed file can't take the service down |
| Platform to internet | None. Web search isn't offered in the app; its route is reachable only by a signed-in user and fails on a front-end without the search airlock installed, which is the deployed state. The external-LLM airlock (`compute/airlock/`) is off too, with no endpoint configured |

## Credentials

- The service token lives in `~/.alis-secrets/secrets.env` (mode 0600), with only a fingerprint in logs. Carry it to the
  front-end PC by hand. Never print it anywhere that logs terminal output.
- User passwords are bcrypt hashes in the BFF's database. Resets are admin-only and out-of-band; nothing is emailed.
- A user's own secrets, such as a personal API key, are encrypted with AES-256-GCM under a key derived per user from `ALIS_VAULT_KEY_FILE` (mode 0600). No route returns one, and the admin console shows only that a secret exists. Root on the front-end host can read the key file, so this protects the database and its backups, not a compromised host.
- `ALIS_SEED_DEV_ADMIN=1` creates a development `admin/admin` account. It's off by default. **Never set it in production.**

## Exposed ports

| Port | Bind | Purpose |
|---|---|---|
| 8200 | Loopback by default; the front-end PC only after the firewall is applied | Orchestrator |
| 5174 | Front-end PC, published to the office LAN | UI, which proxies `/api` to the BFF |
| 8250 | Front-end PC, **loopback only** | BFF. Never published: it's reached only through the UI's proxy |
| 8100, 11434, 6333, 6379 | Loopback | OCR, Ollama, Qdrant, Redis |

## Privilege

- **Compute node:** `deploy/auth/` holds a sudoers rule and a polkit alternative, scoped to the orchestrator and parser units. Install one before removing broad sudo. Remove the service account from the `docker` group too, because that group is root-equivalent.
- **Front-end PC:** the installer adds `deploy/auth/alis-frontend-restart.sudoers`, scoped to `alis-uiapi` and `alis-frontend`, after a `visudo` check. The admin console's restart buttons use it.
- **Admin console:** no path from a request to a shell. It restarts named services from a fixed allowlist with fixed arguments.

## Hardening order

Apply before real use: rotate the token, keep :8200 on loopback until the firewall is live, apply
`deploy/nftables/alis-orch.nft` with the front-end PC's real `/32`, and install a scoped restart rule from `deploy/auth/`
before removing any broad sudo grant. Steps are in [INSTALLATION.md](INSTALLATION.md#4-firewall-compute-node) and [its hardening section](INSTALLATION.md#8-rotate-the-token-and-reduce-privilege).

## Known gaps

- A compute node deployed before this repo's schema-route change still answers `/docs`, `/redoc`, and `/openapi.json` on :8200
  without a token, and relies on the firewall until it's redeployed. They expose the API schema only. The repo keeps them off
  unless `ALIS_DEBUG=1`, which is for local development.
- The token and uploaded documents cross the wire in clear text on the LAN path. The host-scoped firewall limits who can reach
  the port, not who can observe the network.
- User sign-in and session tokens also cross the office LAN in clear text until the HTTPS terminator in
  `frontend/deploy/dell-stage/overlay/caddy/` is deployed. The UI's static server answers every response, proxied `/api`
  included, with `Access-Control-Allow-Origin: *`, so any origin can read its unauthenticated routes.
- BFF sessions don't expire. A token stays valid until the user signs out or changes password or an administrator revokes
  it, and it's stored unhashed in the database (mode 0600).
- No per-project authorization exists inside the curated index. Uploads, jobs, and flagged results are scoped to the user who made them. The admin sees every user's flagged results in the review queue, to oversee them, and can see and disable a user's connectors without seeing their secrets.
- Per-user owner-scoping is implemented and covered by an automated two-user BFF TestClient suite. That is not complete multi-user or adversarial security acceptance. Redis write access can forge job provenance; provenance is a marker, not user authentication.
- Uploaded files are parsed by PyMuPDF, pdfplumber, and ezdxf without an OS sandbox. Separate processes contain a crash, not a
  compromise. Treat uploads as coming from the organization's own staff.
- Deleted index points stay in Qdrant's files until compaction, and any snapshot of a live collection copies them. See
  [docs/PARSING.md](docs/PARSING.md).

## Reporting

Report suspected vulnerabilities privately to the repository owner.
