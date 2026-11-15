# Deployment

Three tiers, on separate machines, each with one job. This page shows the shape. [INSTALLATION.md](../INSTALLATION.md) is the install guide, in order.

```mermaid
flowchart TB
    subgraph LAN["Office LAN"]
        subgraph T1["Tier 1 · Client workstations · Windows"]
            APP["Native shell, or a browser<br/>target_url = FRONTEND-LAN-IP:5174"]
        end
        subgraph T2["Tier 2 · Front-end PC · Windows + WSL2"]
            NET["Mirrored networking or portproxy<br/>opens only :5174"]
            VITE["alis-frontend · :5174"]
            UIAPI["alis-uiapi (BFF) · 127.0.0.1:8250"]
            DB[("SQLite<br/>users, history, sign-off")]
        end
        subgraph T3["Tier 3 · Compute node · ARM64 Ubuntu"]
            NFT["nftables: :8200 from<br/>FRONTEND-LAN-IP only"]
            ORCH["alis-orchestrator · :8200"]
            LOCAL["Loopback only<br/>Ollama :11434 · Parse :8100<br/>Qdrant :6333 · Redis :6379"]
            RO[/"Organization's files, read-only mount"/]
            SPOOL[/"data/uploads, writable"/]
        end
    end
    ADMIN["Administrator<br/>Tailscale, SSH"]
    APP -->|":5174"| NET --> VITE -->|"/api"| UIAPI
    UIAPI --> DB
    UIAPI -->|"bearer token, :8200"| NFT --> ORCH
    ORCH --> LOCAL
    ORCH --> RO
    ORCH --> SPOOL
    ADMIN -.->|"SSH"| ORCH
    ADMIN -.->|"SSH"| UIAPI
    UIAPI -.->|"fallback only"| NFT
```

| Tier | Holds | Doesn't hold |
|---|---|---|
| Client workstations | An app that opens a window | Any code, data, credential, or VPN |
| Front-end PC | The UI, BFF, accounts, conversation history, the service token | Models, the index, the organization's files. Uploads pass straight through |
| Compute node | Models, indexes, jobs, the upload spool, the read-only source | User accounts |

## Configuration points

Everything per-deployment is a value you set, never a constant in the code.

| Value | Where | Set to |
|---|---|---|
| `target_url` | `alis-shell.conf.json` beside `SET-OFFICE-ADDRESS.bat` | `http://FRONTEND-LAN-IP:5174` |
| `FRONTEND_V4` | `/etc/alis-orch.nft` | One real front-end address, never a subnet |
| `ORCH_URL` | Environment variable for `install-frontend.sh`, written into `alis-uiapi.service` | `http://SPARK-LAN-IP:8200` |
| `ALIS_ORCH_TOKEN` | `~/.alis-secrets/secrets.env` on the compute node, `/etc/alis/uiapi.env` on the front-end PC | The 43-character service token, carried by hand |
| `source_root` | `config/config.spark.yaml` | The read-only mount |
| `INGEST_EXCLUSIONS_FILE` | `deploy.config` | Optional. The list of documents ingest must never re-add. Empty means none |
| `upload:` | `config/config.spark.yaml` | Optional. Limits and retention. The defaults are in `app/uploads/policy.py` |
| `ALIS_SESSION_IDLE_TTL_S`, `ALIS_SESSION_ABSOLUTE_TTL_S` | BFF environment | Optional. Session lifetime in seconds without use and in all. Defaults 30 and 90 days |
| `ALIS_WEBSEARCH_ENABLED` | BFF environment | `1` only on a host with the search airlock installed. Otherwise the route answers 503 |
| `ALIS_MCP_COMMANDS` | BFF environment | Optional. JSON map from connector type to a vetted launch command, e.g. `{"revit": ["/opt/mcp/revit-server"]}`. Empty means the connector probe reports no transport |
| `ALIS_AI_PROVIDERS_ENABLED` | BFF environment | `1` to let users add external AI providers. Off by default |
| `ALIS_AI_PROVIDER_PRIVATE_HOSTS` | BFF environment | Optional. Comma-separated provider hosts allowed even though they resolve to private addresses, for a deployment's own OpenAI-compatible server |
| `ALIS_EVIDENCE_TABLES`, `ALIS_EVIDENCE_CONTRACT`, `ALIS_LEXICAL_MUTATION_AWARE` | Orchestrator service environment, or `evidence_tables_enabled`, `evidence_contract_enabled`, `lexical_mutation_aware_enabled` in the config | Optional, off by default. `1` turns on deterministic table answers, the evidence contract, and content-aware lexical index invalidation. The lexical one is read from the environment only. See [PIPELINE.md](PIPELINE.md#evidence-checks) |
| `ALIS_EVIDENCE_DIRECT_DOCUMENT`, `ALIS_EVIDENCE_PROJECT_REVISION` | Orchestrator | Defined, off by default, and currently without effect: no answer path reads them yet |

Reserve both LAN addresses in DHCP, because the firewall and `target_url` depend on them.

Qdrant runs with an open-file limit of 65,536 (`compute/containers/docker-compose.yml`). With the default limit, a node
with many session collections stops being able to create new ones.

## Office HTTPS

Sign-in should not cross the office LAN in clear text. The front-end host can run a reverse proxy (Caddy, from
`frontend/deploy/dell-stage/overlay/caddy/Caddyfile.office-https`) on its LAN address at :443, in front of the UI on
127.0.0.1:5174, with a certificate from a private CA. The BFF and the compute node stay where they are. The CA's
certificate is trusted on each office device; its private key never leaves the host. Allow :443 in the host firewall
from the office subnet only, and once office devices have signed in over HTTPS, remove the LAN rule for :5174, so the
plain-HTTP path is left on loopback. Certificates, keys and addresses are deployment data and stay out of this
repository.

## Network paths

- **Users to the front end:** office LAN, :5174. WSL2 isn't reachable from the LAN by default, so this needs [WSL2-LAN-ACCESS.md](WSL2-LAN-ACCESS.md), validated from a second PC.
- **BFF to orchestrator:** office LAN. Tailscale is a documented fallback.
- **Administrator:** Tailscale, for SSH. Users never use it.

Release qualification uses `./build.sh` (add `--qualify` when disposable Redis/Qdrant must be present). Those suites never restart production services.

## Updating

| Component | How | Downtime |
|---|---|---|
| Orchestrator | `orchestrator/deploy/redeploy-orchestrator.sh` | One restart |
| Front-end PC | The offline installer from a checkout of this repository, then restart its two units | One restart |
| Client workstations | Nothing: the app loads the UI from the front-end PC | None |

- **Sessions end once when the BFF first stores token digests** (2026-11-12 and later): users sign in again. Rolling back ends them a second time; no database change needs reversing.
- **The BFF adds five columns on first start** from the 2026-11-14 release: `account_requests.archived_at`, `archived_by` and `previous`, `conversations.capability` and `resumable_uploads.capability`. The previous BFF still opens the migrated database.
- **When the BFF and the orchestrator both change, install the BFF first and roll it back last.** The BFF removes discarded Plan Review candidates from members' responses, so it must be in place whenever an orchestrator that records them is running.

### Maintenance mode and startup readiness

New work is admitted only when the compute node can take it. Work already accepted keeps running and stays readable.

- **Maintenance.** On the compute node, `ALIS_CONFIG=spark .venv/bin/python scripts/maintenance.py on --reason "redeploy"`
  writes the flag file (`maintenance_flag_path`, default `data/maintenance.json`); `off` removes it; `status` prints it.
  While the file exists, `POST /jobs` and the upload routes answer 503 with the reason and a Retry-After, the UI's status
  line shows the reason, and `GET /ready` is 503. Put the node in maintenance before a redeploy or a model change, and take
  it out once `/ready` answers 200. The flag is a file, so it survives a restart and needs no token to set.
- **Startup.** Right after the service starts, new work is refused with a short Retry-After until the queue, the vector
  store, the model server and the embedding server answer (`startup_required_services`), for at most
  `startup_ready_timeout_s` (default 120 s). Then the gate opens whatever is still down, and `/health` reports it as
  before. `GET /ready` is 200 once new work is admitted, so a deployment check waits on it rather than on `systemctl
  is-active`, which reports active before the service listens.

### Alerts and the queue runner

- **Outage alerts.** The orchestrator's process heartbeat writes to Redis every two seconds, and each attempt is an
  observation of the queue store. Two consecutive failures open an outage, dated from the first; the next success closes
  it. Each transition is one line on the `alis.alerts` logger, which the journal keeps: `ALERT redis outage began at
  <time> after <n> consecutive failures: <error>` at ERROR, and `ALERT redis outage ended after <n> s` at WARNING. Nothing
  is logged per failure, so an hour's outage is two lines. Read them with `journalctl -u <orchestrator unit> | grep ALERT`.
  `/health` reports the state under `alerts` (`active`, and for each dependency `state`, `since`, `down_for_s`, `outages`
  and `last_outage`); the BFF relays `active` and the queue store's state, and the UI's status line reads
  "Compute node degraded" while something is down. Submissions during the outage get HTTP 503 as before. Alerting is
  in-process: it reaches the journal, `/health` and the UI, and no pager. [RUNBOOK.md](RUNBOOK.md#queue-store-outage)
  says what to do.
- **The queue runner stays off.** The background runner, whose execution is at-least-once (README, known limitations),
  starts only when it is both requested (`queue_runner_enabled: true`, or `ALIS_QUEUE_RUNNER_ENABLED=1`) and
  acknowledged (`queue_runner_ack: "reviewed"`, or `ALIS_QUEUE_RUNNER_ACK=reviewed`), the acknowledgement meaning the
  preserved queue state was reviewed first. A request without it stays off: the service logs one `ALERT queue runner`
  line at start, and `/health` reports `queue_runner.requested` true, `enabled` false and the reason under `enforced`.
  The redeploy's verification compares `queue_runner.enabled` with `EXPECT_QUEUE_RUNNER` (default `false`) and rolls
  back on a mismatch, so a deployment cannot turn the runner on unnoticed.

### Redeploying the orchestrator

From a checkout, on the machine with the repository:

```bash
git archive HEAD orchestrator | ssh compute-node 'W=$(mktemp -d /tmp/alis-deploy.XXXX); tar x -C "$W"; bash "$W/orchestrator/deploy/redeploy-orchestrator.sh" --source "$W/orchestrator"; rc=$?; rm -rf "$W"; exit $rc'
```

That's a dry run, and it changes nothing. Add `--apply` to deploy. The script:

1. Checks that the existing `.venv` can import the main dependencies and upload modules. It installs no packages. A missing dependency outside that list surfaces at restart, and the rollback in step 6 handles it.
2. Backs up the tree's code, config, and git history to `~/alis-backups/`.
3. Syncs the code directories, then restarts the service using the scoped sudo rule.
4. Verifies health, token enforcement, `/docs` off, and the upload route.
5. Confirms the secrets file, systemd unit, deployed config, and every curated point are unchanged.
6. Rolls itself back on any failure, and exits non-zero.

To name a deployment's tree, unit, collection, secrets path, and exclusion list, copy `deploy.config.example` to `deploy.config` and pass `--deploy-config`. To roll back later, on the compute node:

```bash
bash ~/alis-orchestrator/deploy/redeploy-orchestrator.sh --rollback ~/alis-backups/orchestrator-TIMESTAMP.tgz
```

It never writes `.venv`, `data/`, `logs/`, `.git`, `docs/`, or `config/config.spark.yaml`. It writes `config/ingest_exclusions.txt` only when `INGEST_EXCLUSIONS_FILE` names a list. It doesn't restart OCR. It has been tested on a throwaway copy of an older running tree, with a stand-in for `systemctl`, including the failed-deploy rollback.
