# Architecture

ALIS has two deployable components, each self-contained because they ship to separate machines.

| Component | Runs on | Purpose |
|---|---|---|
| `orchestrator/` | ARM64 compute node (NVIDIA DGX Spark) | Job orchestration, parser, agents, retrieval, model serving config |
| `frontend/` | x86-64 Windows PC with WSL2 | React UI, BFF, user accounts, admin console, planned DWG conversion point |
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
       checklist_drafter | document_reader | document_ingest | document_markup | rendering_refiner | general_assist
  -> core solve(): Reasoner -> Researcher (RAG) -> Executor
       LLMClient -> resolve_tier(cfg, tier) -> OpenAI-compatible endpoint
  -> document_reader: extract_document_set() -> vector text first, blind pages to vision
```

**How jobs run.** `POST /jobs` records the job in the queue and runs it at once on a four-thread pool, so interactive work
doesn't wait. The two Redis lists it enqueues to record state; nothing consumes them. Uploads are different: they sit on
their own lane (`alis:jobs:ingest`) with one consumer thread, so only one file at a time competes for the GPU, and a
claimed job survives a restart. See [WORKFLOWS.md](WORKFLOWS.md).

Every model call uses the OpenAI-compatible API, for both Ollama and vLLM. That's why swapping the serving layer is
mostly a config change.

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

A job with a `session_id` searches that session's collection first and then takes a few curated passages as reference. Each passage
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

## Network paths

- **BFF to orchestrator:** office LAN primary, Tailscale as a documented fallback.
- **Users to the front-end PC:** the office LAN, on :5174. Nothing is installed on their PCs for this.
- **Administrator:** Tailscale, for remote SSH and admin access. Users don't use it.
- **Everything else on the compute node** binds loopback today. :8200 is the only port meant to face the network, and only
  from the front-end PC. The generated vLLM serve commands set no bind address, and the firewall covers only :8200, so check that when
  standing up the heavy tier.

See also [SERVICE-AUTH.md](SERVICE-AUTH.md), [READ-ONLY-SOURCE.md](READ-ONLY-SOURCE.md),
[WEB-SEARCH-SECURITY.md](WEB-SEARCH-SECURITY.md), and [DEPLOYMENT.md](DEPLOYMENT.md).
