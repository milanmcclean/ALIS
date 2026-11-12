# ALIS

**Agentic Local Inference Substrate.** A self-hosted document intelligence stack, built from these capabilities:

- **Grounded retrieval** over a private corpus: vector search with a relevance floor, and refusal when nothing clears it.
- **Multimodal document understanding:** a text layer first, OCR and layout models for scanned or vector-only sheets, DXF entities and measures, and structured field extraction.
- **Streaming large-file ingestion** with per-sheet processing and per-session isolation: a multi-gigabyte file is spooled without buffering and becomes searchable one sheet at a time.
- **A Reasoner → Researcher → Executor agent pipeline** with deterministic orchestration around it.
- **On-prem multi-model serving:** Ollama and vLLM behind one OpenAI-compatible routing table, on a single GPU with a shared memory pool.
- **Provenance and never-fabricate generation:** every value carries its source, confidence, and verification state, and an unreadable input is reported, not guessed.
- **Plan review:** rules and a verified vision read flag possible problems on an uploaded plan, each marked where it is on an annotated copy, with a written list. Always for a person to check, never a ruling.
- **Answers about the system itself,** such as which models are loaded, what's in the archive, and what was uploaded last, from its real state rather than the documents.
- **Per-user isolation:** each person's conversations, settings, connected accounts, model choice, and encrypted secrets are theirs alone.
- **A fail-closed trust boundary:** bearer token plus host-scoped firewall, a loopback-only backend, read-only source mounts, and scoped sudo.

Nothing leaves the machines it runs on unless a deployment turns on external AI providers and a user chooses one for a request. Example modules such as checklist checking sit on top of these capabilities and can be replaced.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/alis_system_dark.gif">
  <source media="(prefers-color-scheme: light)" srcset="docs/images/alis_system_light.gif">
  <img src="docs/images/alis_system_light.gif" alt="ALIS architecture, animated. Workstations open the React UI on the front-end PC, whose loopback-only BFF keeps users and history in SQLite and calls the DGX Spark compute node on :8200 with a bearer token. There, the orchestrator runs the agent pipeline over Ollama and vLLM, keeps job state in Redis, reads uploads sheet by sheet into per-chat Qdrant collections with Nemotron-Parse for scanned sheets, and only reads the curated collection. Other machines are blocked at :8200.">
</picture>

*The animation steps through five flows: a question, an upload, curated ingest, a blocked connection, and administration. [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) describes the same paths in text.*

![Streaming ingestion in the UI: sheets appear as they are read, on a fictional sample document set](docs/images/ingestion.png)

*A fictional sample document set mid-ingestion. Sheets appear as they're read, and the session can be queried before the file finishes.*

## System at a glance

Recorded at hardware commissioning. Installed models load on demand; they are not implied resident.

| Layer | Spec |
|---|---|
| Hardware | NVIDIA DGX Spark: GB10 (Grace-Blackwell) GPU, driver 580.159.03, CUDA 13.0 |
| CPU | 20 cores, ARM64: 10 Cortex-X925 at up to 3.9 GHz and 10 Cortex-A725 at up to 2.8 GHz, 24 MiB L3 |
| Memory | 121.7 GiB unified, shared by CPU and GPU, plus 16 GiB swap |
| Storage, OS | 3.7 TB NVMe. Ubuntu 24.04.4, kernel 6.17 (aarch64) |
| Serving | Ollama 0.32 on :11434. vLLM on :8000, one process per model, when stood up. Nemotron-Parse under PyTorch on :8100 |
| Vector store | Qdrant 1.13.6 in Docker, 127.0.0.1:6333. 768-dimension cosine |
| Queue and job state | Redis 7 in Docker, 127.0.0.1:6379, append-only persistence |
| API | Python 3.12, FastAPI 0.138, Uvicorn 0.49, Pydantic 2.13 on :8200 |
| Parsing | PyMuPDF 1.27, pdfplumber 0.11, ezdxf 1.4 |
| Front end | React 18, TypeScript, Vite 5, Tailwind 3 on :5174; FastAPI, SQLite, bcrypt, httpx on 127.0.0.1:8250 |
| Native shell | Tauri 2 (Rust, WebView2). Bundles no UI: it opens a window on the served one |
| Test and CI | 101 suites in `./build.sh` without GPU. Suites that need disposable Redis/Qdrant skip unless `--qualify`. `./build.sh --live` adds 4 owner-gated live-service suites. gitleaks, Playwright |

## Models and routing

| Model | Role | Parameters | Quantization | Context | Tier | Serving | Size | State |
|---|---|---|---|---|---|---|---|---|
| Qwen3 30B A3B Instruct (MoE) | Planning, Q&A, drafting | 30.5B | Q8_0 | 262,144 | `everyday`, and `heavy` until vLLM is up | Ollama | 32 GB | Installed; load on demand |
| Qwen3-VL 32B Instruct | Plan review's vision read; any user may choose it to answer | 33.4B | Q8_0 | 262,144 | `vision` | Ollama | 35 GB | Installed; load on demand. Also the OCR alternative, selected by `vision_backend: qwen3vl` |
| nomic-embed-text v1.5 | Embeddings, 768-d | 137M | F16 | 2,048 | none | Ollama | 274 MB | Installed; load on demand |
| NVIDIA Nemotron-Parse v1.1 | OCR and layout | n/a | bfloat16 | n/a | default `vision_backend` | PyTorch, `serve.py` | 3.6 GB | Installed; load on demand |
| NVIDIA Nemotron 3 Super 120B-A12B | Heavy reasoning | 120B total, 12B active | NVFP4 | 262,144 | `heavy` | vLLM | 80 GB | Historical run on this hardware, then stopped. Not a current serving proof |
| FLUX.1 Kontext [dev] | Image refinement | n/a | n/a | n/a | `image` | ComfyUI, on demand | n/a | On hold behind `image_refinement_enabled`. Needs a commercial licence |

Each user picks which installed model answers them, from a label under the message box, within what the admin allows and what fits in memory. A switch shows how long the load took, and the model that answered is named in each answer's provenance.

All LLM traffic uses the OpenAI-compatible API, so moving between Ollama and vLLM is a config change. Each application has a fixed tier, and a Reasoner step can escalate to `heavy` on reasoning-heavy wording or length. `resolve_tier` (`app/agents/core/base.py`) maps a tier to an endpoint:

```python
overrides = cfg.get("model_tiers") or {}
if t in overrides:
    o = overrides[t]
    if o.get("fallback_endpoint") or o.get("fallback_model"):
        if resident is True:                      # vllm_resident() probed the primary
            return o["endpoint"], o["model"]
        return o.get("fallback_endpoint", o["endpoint"]), o.get("fallback_model", o["model"])
    return o["endpoint"], o["model"]
```

An unknown or negative residency falls back, so an indeterminate probe can never select the heavy model.

### The vLLM-versus-ingest memory constraint

**Heavy model work or OCR ingest, never both.** CPU and GPU share one pool. Memory figures below are from hardware commissioning, not a current serving measurement:

| Load | Memory |
|---|---|
| Nemotron 120B weights alone | 75 GiB |
| vLLM serving it | about 92.5 GiB |
| vLLM with an idle Nemotron-Parse | about 100 GiB |
| Qwen3 30B, Qwen3-VL 32B on Ollama | 32 GB, 35 GB |

Running vLLM, a full ingest, and a measurement sweep together ended in `NV_ERR_NO_MEMORY`. The ingestion path enforces the rule: before each scanned sheet it probes the heavy endpoint, holds while anything answers, and after a timeout reports the sheet as `deferred`, not read. Text-layer sheets continue, since they only need the small embedder. Batch ingest scripts don't check, and that's on the operator. [docs/MODELS.md](docs/MODELS.md) has the detail.

## Streaming ingestion

```mermaid
sequenceDiagram
    autonumber
    actor U as User
    participant UI as UI (XHR)
    participant B as BFF :8250
    participant O as Orchestrator :8200
    participant W as Ingest worker
    participant Q as Session collection
    participant K as Curated collection

    U->>UI: Drop a file
    UI->>B: POST /api/uploads, file as the raw body
    B->>B: Check session, type, first bytes, size
    B->>O: POST /uploads, stream, service token
    O->>O: Spool to disk with a running SHA-256
    O-->>B: 202 job id, checksum
    B->>B: Compare with its own checksum
    B-->>UI: Job id, conversation id
    O->>W: Ingest lane (Redis)
    loop Each sheet, text layers first
        W->>W: Extract in a worker process, or OCR
        W->>Q: Embed and upsert
        UI->>B: GET /api/jobs/id/status
        B->>O: Status
        O-->>UI: Sheets read so far
    end
    U->>UI: Ask a question
    UI->>B: POST /api/jobs in the same conversation
    B->>O: Job with session_id
    O->>Q: Search
    O->>K: Search, read only, as reference
    O-->>UI: Answer, citations by scope, partial note if still reading
```

- **Transport.** The browser streams the `File` by XHR, Vite's proxy and the BFF's `httpx` pass chunks through, and the orchestrator writes them to `<spool>/<session>/<upload>/<name>.part`. A 1.1 GB file ran over 7 minutes with the BFF flat at 52 MB. Node's 300-second `requestTimeout` is turned off in `vite.config.ts`, because it would otherwise cut long transfers.
- **Large files.** Above 256 MiB the UI sends 32 MiB chunks instead (`/api/uploads/resumable`), each with its own SHA-256. A failed chunk retries with backoff, and selecting the same file after a reload continues it. The orchestrator keeps its state in a manifest beside the `.part` file, so an upload survives a restart, and completing it joins the path above. A 220 MB file was sent through a simulated 6 MB/s link that kept cutting out, with the checksum matching and the server's memory flat. It hasn't run on the real office network or from a real browser. [docs/WORKFLOWS.md](docs/WORKFLOWS.md) has the protocol and the limits.
- **Rules.** A 5 GiB cap is enforced mid-stream. Types are allowlisted by extension and first bytes. 20 GiB must stay free. Both ends compute SHA-256 and compare. A refused upload leaves nothing behind, and the job id returns as soon as the last byte is on disk.
- **Job.** A dedicated Redis lane (`alis:jobs:ingest`) has one consumer thread, so one file at a time competes for the GPU. A claimed job moves to an active list and survives a restart. Point ids are deterministic, so a re-run is idempotent. Progress reuses the job-status route.
- **Per sheet.** PyMuPDF doesn't support threads, so text extraction runs in a spawned process pool (up to 8 workers), which also contains a crash from a malformed file. Text sheets index first. Scanned sheets follow through OCR, one at a time by default. One bad page is reported unread and doesn't fail the set.
- **Session isolation.** Each conversation gets its own collection, `alis_session_<id>`. Upload code can't name the curated collection. Answers search the session first, then take up to 3 curated passages as reference, and citations mark the scope. An automated test digests every curated point, including vectors, before and after.
- **Lifecycle.** Sessions are dropped on conversation delete, or after 14 idle days unless retained. Nothing merges into the curated collection automatically.

On the compute node, a 5-sheet sample with one scanned sheet was searchable in 2.5 seconds and finished in 6.8, with the OCR model already loaded. A set of hundreds of sheets hasn't been timed yet.

## Parse stack

| Stage | Component | Behavior |
|---|---|---|
| Text layer | PyMuPDF, with a pdfplumber cross-check | Used when a page has at least 15 characters |
| Blind-page detection | `extract.py`, `extract_worker.py` | Low text plus a raster image or at least 50 vector paths routes to vision, so text-as-curves pages aren't dropped |
| OCR | Nemotron-Parse v1.1, `vision.py` | Renders up to 6000 px and reads the whole page, edge strips, and a near-native corner crop, because a downscaled full page loses small text |
| Vision alternative | Qwen3-VL 32B | Selected by `vision_backend: qwen3vl` |
| Field extraction | Label patterns in `extract.py` | Header fields, areas, and callouts over text or OCR. A field is set only on a real match. A deployment can add patterns through `config/extraction_labels.local.yaml` |
| DXF | ezdxf, `app/uploads/dxf.py` | Per layout: stated units, extents, layer and type counts, positioned text, dimensions, block inserts with attributes, closed polyline areas and perimeters, and line, arc, and circle totals by layer. Nothing interprets what the geometry means, and external references and block contents aren't read. Limits are in [docs/PARSING.md](docs/PARSING.md#dxf) |
| DWG | Spooled, reported unread | No converter is installed on the compute node. Convert to DXF or PDF first. The ODA File Converter is the intended step, and it isn't wired in |

## Agents and provenance

`solve()` runs a plan through three agents, and the orchestrator around them is deterministic: it picks the agent and the retriever, runs it, and records the status.

| Agent | Does | Never does |
|---|---|---|
| **Reasoner** | Breaks a goal into typed, tier-assigned steps by rule | Substitute a generic plan when the model fails |
| **Researcher** | Retrieves passages with provenance | Invent a citation. No hits means no passages, and review |
| **Executor** | Produces output from the passages it was given | Ship a truncated or empty answer as finished |

When a step asks for a ranking or total over an uploaded table and `ALIS_EVIDENCE_TABLES` is on, the program parses the table and computes the answer, and the Executor states the computed block; with `ALIS_EVIDENCE_CONTRACT` on, an answer that contradicts it is flagged for review. The engine refuses rather than computes when the table's coverage, columns or rows are uncertain. An uploaded document that can't be read fails closed, and a request limited to the uploaded document never gathers organization records. [docs/PIPELINE.md](docs/PIPELINE.md#evidence-checks) has the details.

Every extracted or retrieved value is a `ProvenancedValue`: the value plus method, confidence, source, and a verification state that starts `unverified`. Only a person changes that state, and sign-off is bound to a hash of the exact bytes reviewed. [docs/PIPELINE.md](docs/PIPELINE.md) lists what each task agent does and which are stubs.

## Security boundary

| Boundary | Mechanism |
|---|---|
| Network to orchestrator | nftables admits :8200 only from one host, on a dedicated unit the service `Requires`, so it can't start without the firewall |
| Caller to orchestrator | An app-wide FastAPI dependency checks a 256-bit bearer token on every route, including `/health`, with constant-time comparison. No token configured means the server refuses to start. Failures log a fingerprint, never the token |
| Schema routes | `/docs`, `/redoc`, and `/openapi.json` are off unless `ALIS_DEBUG=1` |
| User to BFF | Roster-gated sign-up, bcrypt, server-side role checks, per-user ownership of jobs and uploads, and sessions that expire after 30 idle days or 90 days in all |
| BFF exposure | Bound to loopback. Reached only through the UI's proxy |
| Source files | Read-only OS mount plus `resolve_source_path` realpath confinement, with no bypass flag |
| Uploaded files | Confined spool paths, type checks, and parsing in separate processes |
| Privilege | Scoped sudoers rules for named units. The admin console has no path from a request to a shell |
| Egress | None by default. External AI providers are off unless the deployment turns them on, and then reach only public addresses |
| Connector servers | Started only from commands the deployment lists, without a shell, in their own process group, with a minimal environment and bounded output |

[SECURITY.md](SECURITY.md) has the full model and the known gaps.

## Verification

| Component | Status |
|---|---|
| Orchestrator, parser, agents, retrieval | Prior hardware commissioning with real models and a real document set. Offline `./build.sh` covers parser, agents, and retrieval. Gates G1–G5 have since passed on the installed releases, each once |
| Ingestion, OCR, embedding, grounded query | Prior throwaway-copy run on the target hardware, with the curated index proven unchanged by digest. Not a current OCR-job or embedding-job pass |
| Browser to BFF to orchestrator | Prior tunnel run through the front-end host's UI and BFF: sign-in, capabilities, plan review, model switching, and the admin console. Automated BFF two-user owner-scoping exists; that is not complete multi-user security acceptance |
| Security negatives | Automated, with a real server and real HTTP where it matters |
| **Compute node deployment** | **Installed:** release `156b30b` with the model unload endpoint (2026-11-11) and the source-isolation, evidence and answer-path changes (2026-11-12) applied in place, one orchestrator, background runner disabled. At each installation, health checks passed, the job dispatcher was serving, and the Redis queues, job records and curated collection were unchanged; G1–G5 passed on the releases before it, whose runtime it keeps. See [VALIDATION.md](VALIDATION.md) |
| **Front-end host deployment** | **Installed** on the target WSL2/Ubuntu 26.04 host, on the existing account database, which was migrated in place. At installation, the UI and the UI API answered health checks, the SQLite integrity check passed, and existing accounts and data were kept. The UI API reaches the installed compute node with its service token. Session expiry, the connector and provider back end and the corrected UI were installed on 2026-11-11, and two UI updates on 2026-11-12. **Not yet validated** over the office LAN or end to end |
| **Native shell** | Installer builds; **not yet verified** on a client workstation |
| **Windows scripts** | The LAN script's mirrored networking and boot task have run on the target; the result is **not yet validated from a second PC**. The install launcher, portproxy path, and client scripts have **never yet run** |
| Web-search airlock | Pipeline tested. **Not offered in the app:** its route returns canned placeholder text, so the UI doesn't show it |
| Output quality | **Not yet judged by a domain reviewer** on the current model tier |
| Uploaded-document answers | **Installed and in use** (2026-11-12): an unreadable uploaded document fails closed, a document-only request gathers no organization records, list and "what isn't specified" questions see the whole document, and a missing specification gets an "examined, not specified" reply. Tested offline over the real retrievers; one real-model check per change on the compute node |
| Evidence modules | **Three enabled** (2026-11-12): deterministic table ranking and totals, the evidence contract, and mutation-aware lexical invalidation. Direct-document answers and project/revision authorization are installed but **not active**. Unit and integration suites; one real-model budget check on the compute node. See [VALIDATION.md](VALIDATION.md#evidence-by-feature) |
| Model load and unload, connectors, external providers | **Mostly simulated.** Admin load/unload ran against a stub node and a simulated model server; on the compute node, the node API loaded and unloaded two real models, but not yet from the console. The MCP transport ran against disposable servers, and no deployment has one configured. Providers ran against a local mock, never a real provider account. See [VALIDATION.md](VALIDATION.md#evidence-by-feature) |
| Job queue, cancel, crash recovery | HTTP jobs have one owner each, are reconciled, and are never re-run automatically ([job lifecycle](docs/ARCHITECTURE.md#job-lifecycle)). Tested with real processes, killed workers, Redis stalls and concurrent submissions. The queue runner's claim-generation fencing is tested separately: the previous live-claim stall duplicate (LEASE-1), upload-strand, and claim-strand cases pass. The runner remains off, as installed. All of this ran on disposable Redis; production jobs are not part of the installation evidence |
| Hardware/model gates G1–G5 | **All five passed** on 2026-11-10, each once, on synthetic inputs ([VALIDATION.md](VALIDATION.md)): G1 a Qwen3 30B answer grounded in the index, with citations; G2 a Qwen3-VL read of a synthetic title block; G3 Nemotron-Parse OCR of a synthetic PDF through the upload path; G4 embedding a disposable corpus and searching it; G5 Nemotron 120B started on vLLM at the documented memory setting and answered once. Chat models are not implied resident; vLLM is not part of the installed application's routing, and the lower memory setting once proposed for it was measured on 2026-11-11 and refused by vLLM, so 0.75 stays the only supported setting (G6) |

## Build

Python 3.12+, [uv](https://docs.astral.sh/uv/), and Node 22.18+ (CI and the deployment kit use Node 26).

```bash
git clone <your-private-remote> alis && cd alis
./build.sh            # offline: no GPU or services needed
./build.sh --live     # adds the suites that need a model endpoint, Qdrant, and Redis
```

Settings come from `config/config.<env>.yaml`, selected by `ALIS_CONFIG`. Tracked values are placeholders. Per-deployment names, addresses, and branding belong in an untracked `deploy.config` and `config/deploy.yaml`; see [deploy.config.example](deploy.config.example). Secrets live outside the tree, in `~/.alis-secrets/secrets.env` (mode 0600).

## Package and install

| Artifact | Command | Build on |
|---|---|---|
| Desktop shell installer (MSI) | `cd frontend/app-ui && npm install && npm run tauri icon src-tauri/icons/icon-source.png && npm run tauri:build` | Windows, with Rust, the Microsoft C++ Build Tools, and WebView2 |
| Front-end offline kit | `frontend/deploy/offline-install/stage-frontend-assets.sh`, then `check-frontend-assets.sh` | x86-64 Linux or WSL2 |
| Orchestrator | `orchestrator/deploy/redeploy-orchestrator.sh`, from a `git archive` of this repository. See [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md#redeploying-the-orchestrator) | The compute node |

[INSTALLATION.md](INSTALLATION.md) installs them in order.

## Documentation

| Read this | For |
|---|---|
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | Components, data flow, state ownership |
| [docs/WORKFLOWS.md](docs/WORKFLOWS.md) | Corpus query and ingestion flows, shells, serve scripts |
| [docs/PIPELINE.md](docs/PIPELINE.md) | The agent pipeline and each task agent's state |
| [docs/MODELS.md](docs/MODELS.md) | Every model, routing, the memory constraint |
| [docs/PARSING.md](docs/PARSING.md) | Reading a sheet, curated ingest, exclusions |
| [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) | Three-tier topology, redeploy |
| [docs/RUNBOOK.md](docs/RUNBOOK.md) | Operating the installation: outages, maintenance, rollback, restore |
| [docs/EXTENDING.md](docs/EXTENDING.md) | Plug-in points and what still needs wiring |
| [SECURITY.md](SECURITY.md) | Trust boundaries and hardening |
| [INSTALLATION.md](INSTALLATION.md) | Installing, in order, with the firewall and privilege hardening |
| [COMPATIBILITY.md](COMPATIBILITY.md) | The versions this has run on, and what hasn't been tried |
| [VALIDATION.md](VALIDATION.md) | What the production installation verified, how this source relates to it, and the G1–G6 records |
| [docs/ADD-A-BACKEND.md](docs/ADD-A-BACKEND.md), [docs/SERVICE-AUTH.md](docs/SERVICE-AUTH.md), [docs/AUTH.md](docs/AUTH.md), [docs/ADMIN.md](docs/ADMIN.md), [docs/READ-ONLY-SOURCE.md](docs/READ-ONLY-SOURCE.md), [docs/WEB-SEARCH-SECURITY.md](docs/WEB-SEARCH-SECURITY.md), [docs/WSL2-LAN-ACCESS.md](docs/WSL2-LAN-ACCESS.md) | Focused references |

## Known limitations

- **DWG is stored, not read,** because the compute node has no converter. DXF reading reports entities and computes measures, but doesn't interpret what they mean, and doesn't follow external references or expand blocks. A DXF over 1 GiB is refused, because the reader loads the whole file.
- **The checklist module is an example, and checks presence only.** It finds sheets and extracted fields, not whether their values are right. One labelled example checklist ships, and real checklists are deployment data. See [docs/EXTENDING.md](docs/EXTENDING.md#more-checklists-and-document-classes).
- **Retrieval can't tell current from superseded revisions,** and dense numeric text can outrank prose. The revision-identity code is installed but nothing enforces it yet.
- **A ranking over a mixed set of pages may be refused.** The table engine joins every retrieved passage of the document, so when a ranking question retrieves pages other than the budget table, the safeguard flags the answer for review instead of computing it. It never computes a wrong figure, but the answer then needs a person.
- **Whole-document coverage stops at 120 chunks.** Beyond that, a larger document falls back to the most relevant passages, and an "examined, not specified" reply says how much of it was examined.
- **No per-project access control** inside the curated collection.
- **Plan review doesn't check building codes.** It applies rules to what the sheets say, and keeps only the vision model's findings it can locate and confirm. Notes from the organization's records are shown for comparison, not as requirements. Scanned sheets receive the same OCR-text and rendered-sheet vision pass, but any finding is marked only at sheet level, not at a precise spot.
- **The heavy tier runs on the same model as the everyday tier** until vLLM is stood up.
- **Image refinement is on hold.** FLUX.1 Kontext [dev] is non-commercial by default, so the capability stays out of the UI until a Black Forest Labs licence is in place. The code and workflows are all here, and [compute/comfyui/setup.md](orchestrator/compute/comfyui/setup.md) says how to bring it back.
- **The background queue runner is off by default; keep it off.** With it on, jobs leave the owned HTTP lifecycle for the runner's at-least-once recovery, and the runner would also run work an earlier release left on the lanes. Stranded-claim recovery on restart isn't closed for the runner.
- **An interrupted HTTP job needs a person to retry it.** Automatic execution is at most once: a job that may have started is reported as interrupted, about 15 seconds after a crash, and not run again. Retrying one that changes something outside ALIS can repeat that change. With the runner on, recovery is at least once instead: a stall of 15 seconds or more can let a stale and a current generation both run side effects, and only the current generation's result and state persist.
- **Work queued by an earlier release stays queued.** The HTTP path never runs, reorders or removes it, so what to do with it is a decision for the deployment.
- **D-1 — long stall during upload ingest.** An upload whose run ends without a final state, as after an interruption of 15 seconds or more, is now requeued and read again; sheet writes are idempotent. This is tested by simulation and hasn't yet been re-run against a real stall.
- **D-3 — upload requeue loop.** While another generation holds an ingest job's key, the upload worker can requeue in a tight loop and emit a burst of errors for up to 15 seconds, then continue.
- **While Redis is down, `/health` may return an error instead of a structured unavailable state.** It does not report healthy.
- **Model load and unload, MCP connectors and external providers are simulator-tested only.** None has run against the compute node's models, a real MCP server or a real provider account. External providers are reached only through the API: the conversation UI doesn't offer one yet. An MCP server that detaches into its own session escapes the process-group cleanup; containing that needs OS-level isolation.
- **Two-user data scoping is implemented and unit-tested on the BFF.** Independent multi-user security acceptance is not complete.
- **Installed, hardware gates passed once.** The release runs in production, passed its health checks at installation, and gates G1–G5 have passed once each, on synthetic inputs; neither the office LAN path nor the Windows shell has been validated.
- **Recovery rehearsed once, from unencrypted copies.** A local restore drill on 2026-11-11 brought the Redis, Qdrant and front-end data and the release source back in a disposable environment and started both services against them ([VALIDATION.md](VALIDATION.md#restore-drill)); the encrypted backup set has not been exercised.
- **Security reviewed once, read-only.** The installed deployment was reviewed live on 2026-11-11 ([VALIDATION.md](VALIDATION.md#security-review)): the firewall, loopback binds and file modes hold; TLS at the front-end and privilege reduction are still open; session expiry has since been installed. [VALIDATION.md](VALIDATION.md) has what was checked, and how this source relates to the installed release.
- **Chunked upload has run in a real browser through a dropped connection and a reload, with a 300 MiB file over a tunnel,** not on a production network, and nothing near the 5 GiB limit has been tried. Uploads at or below 256 MiB still restart if the connection drops.
- **A bulk ingest is only as good as the review behind it.** The exclusion manifest and the application-data filter stop what they name, not what nobody has looked at, so a real `--full` over the whole source root refuses to run without `--reviewed`, set after reading its `--dry-run`.

## License

ALIS is source-available, not open source. Milan McClean licenses it under the [PolyForm Strict License 1.0.0](LICENSE) (`PolyForm-Strict-1.0.0`).

In short, with the license text governing: anyone may use ALIS for a noncommercial purpose, such as personal study, research or a hobby project, and charitable, educational, public research, public safety or health, environmental protection and government organizations may use it. The license does not permit changing ALIS, building new works from it, distributing it, or commercial use. Other uses need a separate license from the copyright holder; these terms don't limit licenses granted that way.

Third-party software keeps its own license, and the PolyForm terms don't apply to it. [NOTICE](NOTICE) names what ALIS depends on or fetches separately. The SPDX License List doesn't include PolyForm Strict, so package metadata declares it as `LicenseRef-PolyForm-Strict-1.0.0`.
