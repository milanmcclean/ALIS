# Security

The platform assists; it doesn't certify. Everything it produces starts `unverified`, and only a person can change that. Sign-off is bound to a hash of the exact bytes reviewed, so a later change makes it stale.

This page describes what **this repository's source** does. The source corresponds to the release installed on 2026-11-14; [VALIDATION.md](VALIDATION.md#source-correspondence) lists where they differ, including one security correction that is here and not installed. A control described here is still not proof of what production runs: [Documented, verified and open](#documented-verified-and-open) separates the three.

## Trust boundaries

| Boundary | Control |
|---|---|
| User to BFF | Roster-gated sign-up, sign-in by username or email, bcrypt passwords, lockouts after repeated failures, server-side role checks. The database stores a SHA-256 digest of each session token, never the token, so a copy of the database yields no usable session. A session ends after `ALIS_SESSION_IDLE_TTL_S` without use (30 days) or `ALIS_SESSION_ABSOLUTE_TTL_S` in all (90 days); `POST /api/auth/logout-all` ends every session of the account |
| User to user | Conversations, uploads, jobs, settings, connectors, and secrets are scoped to their owner. Another user's answers as if it doesn't exist |
| Member to administrator data | Candidates that Plan Review's vision read raised and its rules discarded are kept for administrators and removed from every route a member can reach: status, result, cancel, conversation messages and the text derived from them. A route-by-route matrix checks every route against member, administrator and anonymous callers in CI |
| BFF to orchestrator (:8200) | Fail-closed bearer token on every endpoint, including `/health` and uploads: an app-wide FastAPI dependency checks a 256-bit token with constant-time comparison, the server refuses to start with no token configured, and a failure logs a fingerprint, never the token. nftables admits :8200 only from one host, on a dedicated unit the service `Requires`, so it can't start without the firewall |
| Schema routes | `/docs`, `/redoc` and `/openapi.json` are off unless `ALIS_DEBUG=1` |
| BFF exposure | Bound to loopback, reached only through the UI's proxy |
| Platform to source files | Read-only OS mount plus `resolve_source_path` realpath confinement, with no bypass flag |
| Upload to the curated index | Separate per-session collections. Upload code can't name the curated one, and promotion is a manual, reviewed step |
| Uploaded document to organization records | A request limited to the uploaded document gathers no organization records, and neither do checklist checks, checklist drafting or document markup. If a session's document can't be read, the answer fails closed and goes to review; it is never answered from other records instead |
| Uploaded file to the orchestrator | Size cap, type allowlist checked by first bytes, confined spool path, and parsing in separate processes, so a malformed file can't take the service down |
| Platform to internet | None by default. Web search isn't offered in the app; its route answers 503 unless `ALIS_WEBSEARCH_ENABLED=1` and the search airlock is installed on the host, and even then it runs a placeholder provider that makes no outbound request. Connecting the SearXNG backend, which is in development, would send search queries to outside search engines through the airlock. The external-LLM airlock (`compute/airlock/`) is off too, with no endpoint configured |
| BFF to external AI providers | Off unless `ALIS_AI_PROVIDERS_ENABLED=1`. A user stores their own key for an OpenAI-compatible endpoint; each message sent needs that request's consent. The provider's host must resolve only to public addresses, unless the deployment names it in `ALIS_AI_PROVIDER_PRIVATE_HOSTS`, so a user can't point the BFF at loopback, the office network or a link-local address. The request goes to the exact address that was checked, with the provider's name in the Host header and the TLS server name, so a DNS answer that changes in between can't redirect it. Redirects aren't followed. The audit log records the provider and model, never the key or the content |
| BFF to connector addresses | A connector URL may name a workstation on the office network, since a connector targets one. It may not name the BFF's own host (`localhost`, `*.localhost`), a cloud instance-metadata host, or a literal loopback or link-local address |
| Refusals | A request refused because its document is outside the permitted source location is answered and saved without the path or the source root |
| BFF to MCP connector servers | The probe runs only a command the deployment lists for that connector type in `ALIS_MCP_COMMANDS`, never one from a user: no shell, its own process group, only `PATH` and locale in its environment, a deadline per request, at most 1 MiB per message and 16 MiB per session. It initializes and lists tools; it never calls one. Tool output is data |

## Credentials

- The service token lives in `~/.alis-secrets/secrets.env` (mode 0600), with only a fingerprint in logs. Carry it to the
  front-end PC by hand. Never print it anywhere that logs terminal output.
- User passwords are bcrypt hashes in the BFF's database. Resets are admin-only and out-of-band; nothing is emailed.
- A user's own secrets, such as a personal API key or an external provider's key, are encrypted with AES-256-GCM under a key derived per user from `ALIS_VAULT_KEY_FILE` (mode 0600). No route returns one, and the admin console shows only that a secret exists. Root on the front-end host can read the key file, so this protects the database and its backups, not a compromised host.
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

## Documented, verified and open

| Control | In this source | Verified on the installation |
|---|---|---|
| `:8200` firewall scoped to the front-end host | Yes | Yes, live and read-only, 2026-11-11: every request in seven days came from the front end or loopback, and probes from elsewhere were dropped |
| Fail-closed service token, constant-time comparison | Yes | Yes: `/health` and `/ready` answered 401 without the token at each installation |
| Loopback binds for Redis, Qdrant, Ollama, OCR and the BFF | Yes | Yes, 2026-11-11 |
| Schema routes off on `:8200` | Yes | Yes, 2026-11-11 |
| Owner-only modes on the token and database files | Yes | Yes, 2026-11-11 |
| Session expiry and sign-out everywhere | Yes | Installed on the front-end host 2026-11-11; verified by the BFF suite, not by a live expiry test |
| External-provider opt-in and destination guard | Yes | Installed with providers off; tested only against a local mock provider |
| MCP command allowlist and process isolation | Yes | Installed with no transport configured; tested against disposable servers |
| MCP output read in bounded pieces, even without line breaks | Yes | **Not installed.** The installed BFF reads a whole line before checking its size. No MCP server is configured, so the installed code never starts one |
| Session tokens stored as digests | Yes | Installed on the front-end host 2026-11-12: existing sessions ended once and users signed in again. A stored digest presented as a token is refused (BFF suite) |
| Connector URLs refused for `localhost` and cloud-metadata host names | Yes | Installed on the front-end host 2026-11-12; BFF suite |
| Discarded Plan Review candidates hidden from members; member and administrator routes separated | Yes | Installed 2026-11-14. The route matrix (658 checks over 90 routes) runs in CI; the owner's signed-in member check in a browser on 2026-11-14 confirmed the separation |
| Plan Review reads untrusted page text in linear time, with bounds on what one page and one file can yield | Yes | Installed on the compute node 2026-11-14; hostile-input suites in CI |
| Web search route answers 503 | Yes | Installed on the front-end host |
| HTTPS at the front end | A terminator is in `frontend/deploy/dell-stage/overlay/caddy/` | The HTTPS address answered from the host itself; no office client's check is recorded, and the plain-HTTP path stays open |
| Scoped sudo in place of the broad grant | Rules are in `deploy/auth/` | **Open** at the 2026-11-11 review: the compute node's service account still held the broad grant |
| systemd hardening of the units, SSH without passwords, OS updates | Not in this source | **Open** at the 2026-11-11 review |
| Independent multi-user security acceptance | Two-user BFF suite only | **Not done** |

Evidence and dates are in [VALIDATION.md](VALIDATION.md#security-review). Items marked open are as of that review; later fixes made directly on the hosts aren't recorded here.

## Unresolved risks

- A compute node deployed before this repo's schema-route change still answers `/docs`, `/redoc`, and `/openapi.json` on :8200
  without a token, and relies on the firewall until it's redeployed. They expose the API schema only. The repo keeps them off
  unless `ALIS_DEBUG=1`, which is for local development.
- The token and uploaded documents cross the wire in clear text on the LAN path. The host-scoped firewall limits who can reach
  the port, not who can observe the network.
- User sign-in and session tokens also cross the office LAN in clear text over plain HTTP on :5174. A deployment can
  serve the UI over HTTPS with the terminator in `frontend/deploy/dell-stage/overlay/caddy/` (see
  [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md#office-https)); the plain-HTTP path stays open until its LAN firewall rule is removed. The UI's static server answers every response, proxied `/api`
  included, with `Access-Control-Allow-Origin: *`, so any origin can read its unauthenticated routes.
- **The installed BFF lacks the bounded MCP read in this source.** It reads a server's whole line before checking its
  size, so a server that never sends a line break could make it buffer without limit. No deployment has an MCP server
  configured, so the installed code never starts one; installing `frontend/app-ui/server/mcp_client.py` closes it.
- **Plan Review's stair-limit check compares notes pairwise.** On one sheet, each stair note that states a rise or
  tread is compared with every note that states a limit (`orchestrator/app/review/plan.py`). Notes are capped at 8,000
  per page, where a worst-case sheet takes about half a second, so a hostile upload of many such sheets can hold a
  Plan Review job for minutes. Comparing each stair note with the strictest limit per scope would make it linear.
- **A per-user record of which conversation belongs to which capability** (`alis.workspaces.<username>` in
  `localStorage`) stays in the browser after sign-out. It holds conversation ids and capability names, no token or
  content.
- **The browser keeps the session token in `localStorage`** (`alis.token`, `frontend/app-ui/src/api/client.ts`) and
  sends it as a bearer header. Any script that runs in the UI's origin can read it, so a cross-site scripting flaw would
  expose the session, and it survives the browser closing. An `HttpOnly`, `Secure`, `SameSite` cookie would keep it out
  of script's reach.
- **External providers may be configured with plain `http://` URLs.** The destination guard accepts `http` as well as
  `https` for a public host (`frontend/app-ui/server/ai_providers.py`), so a user's provider key and the content they
  consent to send would cross the internet unencrypted. Only `https` should be accepted for a public host.
- External providers receive whatever a user consents to send. Keep them off unless they're needed. A host named in
  `ALIS_AI_PROVIDER_PRIVATE_HOSTS` is trusted by name: it is neither checked nor pinned.
- An MCP server that calls `setsid()` leaves the process group and survives the probe's cleanup. Containing that needs
  OS-level isolation (namespaces or cgroups), which the BFF doesn't apply.
- No per-project authorization exists inside the curated index. The project and revision identity code is installed, but
  nothing enforces it and no entitlement policy is defined. Uploads, jobs, and flagged results are scoped to the user who made them. The admin sees every user's flagged results in the review queue, to oversee them, and can see and disable a user's connectors without seeing their secrets.
- Per-user owner-scoping is implemented and covered by an automated two-user BFF TestClient suite. That is not complete multi-user or adversarial security acceptance. Redis write access can forge job provenance; provenance is a marker, not user authentication.
- Uploaded files are parsed by PyMuPDF, pdfplumber, and ezdxf without an OS sandbox. Separate processes contain a crash, not a
  compromise. Treat uploads as coming from the organization's own staff.
- Deleted index points stay in Qdrant's files until compaction, and any snapshot of a live collection copies them. See
  [docs/PARSING.md](docs/PARSING.md).

## Reporting

Report suspected vulnerabilities privately to the repository owner.
