# Architecture

ALIS has two deployable components, each self-contained because they ship to separate machines.

| Component | Runs on | Purpose |
|---|---|---|
| `orchestrator/` | ARM64 compute node (NVIDIA DGX Spark) | Job orchestration, parser, agents, retrieval, model serving config |
| `frontend/` | x86-64 Windows PC with WSL2 | React UI, BFF, user accounts, admin console, opt-in external providers and MCP connector probe; the planned DWG conversion point |
| `frontend/app-ui/src-tauri/` | Each user's Windows PC | Thin native window onto the served UI; bundles no UI |

Both components carry their own copy of the shared core (`schemas/`, `config/loader.py`, the parser), listed in
`shared_core_version.txt`. The copies have diverged, so don't run `scripts/sync_shared_core.sh` until they're reconciled: it would overwrite role-specific files.

## Data flow

```mermaid
flowchart TB
    subgraph IN["Ways in"]
        Q["Question in the app"]
        U["document upload in the app"]
        C["Curated ingest<br/>scripts, run deliberately"]
    end
    subgraph EDGE["Front-end PC"]
        BFF["BFF<br/>checks the user, adds the service token"]
    end
    subgraph COMPUTE["Compute node"]
        API["FastAPI :8200<br/>token check, rate limit"]
        JOB["Job envelope<br/>status, progress, provenance"]
        LANE["Ingest lane<br/>one consumer"]
        ORCH["Orchestrator<br/>routes by application"]
        AG["Task agent"]
        SP["Sheet pipeline<br/>extract → OCR → embed"]
        EX{"Exclusion<br/>manifest"}
        KB[("Curated collection")]
        SS[("Session collection")]
        SPOOL[/"Upload spool"/]
        SRC[/"Read-only source"/]
    end
    Q --> BFF --> API --> JOB --> ORCH --> AG
    U --> BFF
    API -->|"streamed to disk"| SPOOL
    API --> LANE --> ORCH
    AG -->|"document_ingest"| SP
    SPOOL --> SP --> SS
    AG -->|"search"| SS
    AG -->|"search, reference"| KB
    SRC --> C --> EX --> KB
```

Two paths write to Qdrant, and they can't cross. Upload code only knows session collections, and curated ingest only
runs from the scripts, after the exclusion check.

## One job, end to end

```text
Native shell or browser
  -> BFF (:8250): authenticates the user against its own SQLite
  -> POST /jobs with the service bearer token
  -> app/server/main.py (:8200): token check, rate limit
  -> app/orchestrator: deterministic control flow, picks a retriever (session + curated, or curated)
  -> app/agents/tasks/registry: picks the task agent
       general_assist | system_info | plan_review | checklist_drafter | document_reader | document_ingest
       | document_markup (contract stub) | rendering_refiner (not stood up)
  -> core solve(): Reasoner -> Researcher (RAG) -> Executor
       LLMClient -> resolve_tier(cfg, tier) -> OpenAI-compatible endpoint
  -> document_reader: extract_document_set() -> vector text first, blind pages to vision
```

**How jobs run.** `POST /jobs` records the job and registers it to the orchestrator process that accepted it, in one
atomic step, and that process runs it at once on a four-thread pool, so interactive work doesn't wait. The job sits on
its Redis lane as before, but this path only ever moves its own job: it never runs, reorders or acknowledges other
entries, including work an earlier release queued. Uploads are different: they sit on their own lane
(`alis:jobs:ingest`) with one consumer thread, so only one file at a time competes for the GPU, and a claimed upload
survives a restart. See [WORKFLOWS.md](WORKFLOWS.md).

Every model call uses the OpenAI-compatible API, for both Ollama and vLLM. That's why swapping the serving layer is
mostly a config change.

## Job lifecycle

With the optional queue runner off, the default, a job submitted over HTTP has one owner from start to finish. The code
is `app/orchestrator/targeted.py`, `RedisJobQueue` in `app/orchestrator/queue.py`, and `_run_background` in
`app/server/main.py`. `test_targeted_dispatch.py`, `test_targeted_dispatch_recovery.py`,
`test_targeted_heartbeat_race.py` and `test_execution_lifecycle.py` cover it, the last with real processes, killed
workers and Redis stalls.

- **Ownership.** The job record and its owner are written in one atomic operation, to `alis:queue:http:owner` and
  `alis:queue:http:phase`. Each process keeps a heartbeat, `alis:queue:process:<id>`, alive with a 10-second TTL.
- **One job, one worker.** The owner's worker claims exactly that job. It fences the job only while it still owns it
  and no cancellation was requested, then writes the result and the final state in one fenced operation.
- **Reconciliation.** Every process runs a reconciler. It resolves its own job once that job's worker has given up,
  for example after a Redis outage. It resolves another process's job only once that process's heartbeat and the job's
  fence have both expired, and it checks both inside the same Redis transaction that resolves the job. A running
  service resolves its own unfinished work without a restart, and never touches work a live worker holds. After a crash
  that takes about 15 seconds, the life of a fence.
- **Never re-run automatically.** An unfinished job is reported, not run again:

  | Situation | Final state | Safe to retry |
  |---|---|---|
  | A result was saved | `completed` or `needs_review` | Not needed |
  | Cancellation was requested | `job_cancelled` | No |
  | The job never started | `interrupted_before_start` or `dispatch_unavailable` | Yes |
  | The job may have started | `interrupted_by_restart` or `execution_interrupted` | Only for job types that change nothing outside ALIS; `rendering_refinement` does |
  | The result couldn't be saved | `result_persistence_unavailable` | Yes |

- **Admission.** Before a job or an upload is accepted, `app/orchestrator/gate.py` checks an operator's maintenance flag
  and, for a bounded time after start, whether the required dependencies answer. A refusal is HTTP 503 with the reason
  and a Retry-After, which the BFF relays; reads are never refused. `/health` adds a `gate` object, and `/ready` answers
  200 only while new work is admitted. `test_submission_gate.py` covers it.
- **Outages.** A submission while the queue is unavailable gets HTTP 503 and isn't accepted. Startup claim recovery
  keeps retrying in the background until Redis returns. The heartbeat doubles as the Redis probe: `app/orchestrator/alerts.py`
  turns two consecutive failed beats into one `ALERT ... outage began` line in the journal and a `down` state under
  `alerts` on `/health`, and the next good beat into the `ended` line. Nothing is logged per failure. `test_outage_alerts.py`
  covers it.
- **Runner policy.** The optional background runner starts only when `app/orchestrator/runner_policy.py` sees both the
  request (`queue_runner_enabled`) and the acknowledgement that the preserved queue state was reviewed
  (`queue_runner_ack: "reviewed"`). A request alone is refused, logged once as an `ALERT`, and reported on `/health`
  under `queue_runner`. `test_runner_enforcement.py` covers it, including the redeploy's check of the flag.
- **Existing data.** No migration. Job records, results, the lanes and the fence keys are unchanged, and the new keys
  are empty except while a job is in flight. `/health` adds a `targeted_dispatch` object, and `queue.lanes` adds
  `targeted`.
- **Limits.** Automatic execution is at most once, but a caller retrying an uncertain job can repeat an external
  effect. In a long Redis stall an owner can still finish after its fence lapses. While it lives, nobody else can start
  or resolve its job, and if another process resolved the job first, the late result is refused. With the queue runner
  on, jobs follow the runner's own recovery, which is at least once (README, known limitations).

## Model tiers

`schemas.common.ModelTier` is `everyday | heavy | vision | image`. `resolve_tier` reads `model_tiers:` from config. A tier may
declare a `fallback_endpoint`; it resolves to its primary only when `vllm_resident()` returns `True`. An unknown or
negative result falls back, so an indeterminate probe can never select the heavy tier.

The shipped `config.spark.yaml` routes the heavy, everyday, and vision tiers to Ollama. Rendering has its own backend setting. To stand up the heavy tier, serve it through vLLM on :8000
and repoint `model_tiers.heavy`. The heavy model and batch ingest must not run at the same time on one GPU; the combined
memory demand exceeds the pool. [MODELS.md](MODELS.md) has the numbers.

## Parser

Vector text first, OCR for scanned sheets, and the same never-fabricate extractors over both. [PARSING.md](PARSING.md) has the detail.

## Retrieval

`scripts/ingest_corpus.py` handles text-layer PDFs and `scripts/ingest_blind.py` handles image-only pages. Both chunk
and embed into the collection named by `--collection`, which defaults to `alis_kb`, after skipping anything on the exclusion
manifest. Point ids derive from `source::chunk_index`, so re-ingesting a document is idempotent. At startup the orchestrator compares
`embedding_dim` with the live collection and fails loud on a proven mismatch, because a silent mismatch would produce
confident wrong grounding.

A job with a `session_id` searches that session's collection first and then takes a few curated passages as reference, unless the request is limited to the uploaded document, in which case it takes none. If the session's collection can't be read, the job fails closed rather than answering from curated passages alone. Each passage
says which it is (`source_scope`), and so does its citation.

## State ownership

| State | Owner |
|---|---|
| Users, roster, conversations, review decisions | BFF SQLite on the front-end PC |
| Job state and progress | Orchestrator, persisted to Redis |
| Job results | Orchestrator memory. An upload's sheet list also survives in the job's progress |
| Curated knowledge index | Qdrant on the compute node |
| Uploaded documents | Spool under `data/uploads/` and a per-session Qdrant collection, dropped by policy |
| Which conversation owns which upload | BFF SQLite. A conversation with uploads is the session of the same id |
| What must never be re-ingested | The deployment's list, by hash only, installed as `config/ingest_exclusions.txt` and never tracked |
| Organization's source documents | Read-only mount; never written by the platform |
| Service token | `~/.alis-secrets/secrets.env` on the compute node, plus the BFF's environment |
| Sessions, dismissed suggestions, external provider entries | BFF SQLite. Provider keys are user secrets, encrypted per user |
| Which commands may start an MCP connector server | The deployment's `ALIS_MCP_COMMANDS`, never a user |

## Network paths

- **BFF to orchestrator:** office LAN primary, Tailscale as a documented fallback.
- **Users to the front-end PC:** the office LAN, on :5174. Nothing is installed on their PCs for this.
- **Administrator:** Tailscale, for remote SSH and admin access. Users don't use it.
- **BFF to external AI providers:** only when the deployment turns them on, only to public addresses, and only for a
  request the user consents to. Local inference stays the default.
- **BFF to an MCP connector server:** a child process on the front-end PC over stdio, started from the deployment's list.
- **Everything else on the compute node** binds loopback today. :8200 is the only port meant to face the network, and only
  from the front-end PC. The generated vLLM serve commands set no bind address, and the firewall covers only :8200, so check that when
  standing up the heavy tier.

See also [SERVICE-AUTH.md](SERVICE-AUTH.md), [READ-ONLY-SOURCE.md](READ-ONLY-SOURCE.md),
[WEB-SEARCH-SECURITY.md](WEB-SEARCH-SECURITY.md), and [DEPLOYMENT.md](DEPLOYMENT.md).
