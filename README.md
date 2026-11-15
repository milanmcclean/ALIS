# ALIS

**Agentic Local Inference Substrate**

ALIS is a self-hosted document intelligence platform for architecture and design practices, run on the practice's own hardware so its drawings, specifications and project records stay inside the building. It answers questions from those documents with cited sources, reads uploaded drawing sets sheet by sheet, extracts structured fields, reviews plans and checks document packages against checklists, and leaves every result for a person to confirm.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/alis_system_dark.gif">
  <source media="(prefers-color-scheme: light)" srcset="docs/images/alis_system_light.gif">
  <img src="docs/images/alis_system_light.gif" alt="ALIS architecture, animated. Workstations open the React UI on the front-end PC, whose loopback-only BFF keeps users and history in SQLite and calls the DGX Spark compute node on :8200 with a bearer token. There, the orchestrator runs the agent pipeline over Ollama and vLLM, keeps job state in Redis, reads uploads sheet by sheet into per-chat Qdrant collections with Nemotron-Parse for scanned sheets, and only reads the curated collection. Other machines are blocked at :8200.">
</picture>

*The animation steps through five flows: a question, an upload, curated ingest, a blocked connection, and administration. [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) describes the same paths in text. By default nothing leaves the network; external AI providers and web search are off unless a deployment turns them on ([Security](#security)).*

![Streaming ingestion in the UI: sheets appear as they are read, on a fictional sample document set](docs/images/ingestion.png)

*A fictional sample document set mid-ingestion. Sheets appear as they're read, and the session can be queried before the file finishes.*

## Capabilities

**Available** means implemented, offered in the shipped application, and covered by its automated suites. **In development** means the code is in this repository but isn't offered in the application, or has only run against simulators or once on hardware. **Planned** means an intended product direction whose working implementation doesn't exist yet. Which paths have also run against real models and services is recorded in [VALIDATION.md](VALIDATION.md); where it doesn't record a capability, treat that capability as unverified on hardware.

| Capability | Status | What works today | What remains |
|---|---|---|---|
| Grounded questions over the practice's archive | Available | Vector and lexical retrieval over a curated collection with a relevance floor; answers cite their sources, and nothing that clears the floor means a refusal, not a guess | Retrieval can't yet tell a current revision from a superseded one |
| Drawing-set upload and streaming ingestion | Available | PDF, PNG, JPEG, TIFF and DXF up to 5 GiB, streamed to disk, read sheet by sheet into a per-conversation collection, searchable while the rest is still reading; resumable above 256 MiB | Not timed on a set of hundreds of sheets; the resumable path hasn't run on a production network |
| Scanned and vector-only sheets | Available | Text layer first; OCR and layout through Nemotron-Parse (or Qwen3-VL) for sheets without one, with guards against OCR that invents text | OCR holds while the heavy model is resident |
| Title-block and field extraction | Available | Label patterns over text or OCR for sheet number, revision, project fields, areas and callouts, each with provenance; a deployment can add its own patterns | Patterns target one example document class |
| DXF reading | Available | Units, extents, layers, positioned text, dimensions, block attributes, closed-polyline areas and line totals by layer | Doesn't interpret geometry, expand blocks or follow external references |
| DWG reading | Planned | DWG uploads are accepted, stored and reported as unread | A DWG-to-DXF converter step; none is installed |
| Plan review | Available | Rules over each sheet's notes plus a vision read whose findings are kept only when located and confirmed on a second look. Sheet numbers and titles come from the title block, every flagged sheet says why, and coverage lists what was indexed, examined and checked and what wasn't. The export is an annotated PDF, or a short report when nothing was found. Candidates the rules discarded are shown to administrators only. Always marked for review | Doesn't check building codes; it checks notes, so several kinds of drawing inconsistency go undetected; on scanned sheets, findings are sheet-level and sheet numbers aren't read; the report when nothing was found is of limited use to an architect |
| Checklist verification | Available | Deterministic checks of an uploaded set against a chosen checklist, with one labelled example checklist; every report requires review | Checks presence, not values; real checklists are deployment data; checklist drafting has no message composer, and a deployment's own checklist can't be cleared or dismissed |
| Multi-step research | Available | Plans a research question, answers each step from its own passages and synthesizes the findings | Corpus only; external search depends on Web Search below |
| Evidence checks for tables and claims | Available | Rankings, totals and percentages over an uploaded table are computed by the program from the complete table; the model's draft is delivered only if it states those figures, otherwise the program's answer is shown. An incomplete or ambiguous table is refused for review. Content-aware lexical invalidation. Each is behind its own flag: off by default in this source, turned on in the installed deployment | Direct-document answers and project/revision identity are In development: installed, but nothing routes to or enforces them |
| Questions about the system itself | Available | Which models are loaded, what's in the archive, what was uploaded last and what stays private, answered from the system's real state with no model or retrieval | |
| Review and sign-off | Available | Every result starts `unverified`; approve or reject is bound to a hash of the exact bytes reviewed | |
| Per-user workspace and model choice | Available | Conversations, uploads, jobs, settings, connected accounts and encrypted secrets scoped to their owner; each conversation keeps the capability it was started in; each user picks an installed model | No per-project access control inside the curated collection; material isn't carried from one capability's conversation to another |
| Administration | Available | A single admin console for accounts and account requests (archived, never deleted), the models users may choose, a read-only view of the AI-provider setting, the event log, service health and restarts of named services from a fixed allowlist; invisible to every other user | Loading and unloading models from the console has run only against a stub node |
| Web Search | In development | A separate search airlock and a self-hosted SearXNG adapter, with egress confinement and negative tests; the route answers 503 unless enabled | Standing up SearXNG, wiring the route to it (it still runs a placeholder provider) and offering it in the UI |
| MCP integrations | In development | A sandboxed stdio transport and a connector probe that starts only deployment-listed commands, initializes and lists tools | Calling tools from a workflow, a real MCP server, and the containment of servers that leave their process group |
| External AI providers | In development | Opt-in per deployment and per request, with a destination guard against private addresses; reachable through the API | Not offered in the conversation UI; tested only against a mock provider; plain HTTP is not yet refused ([SECURITY.md](SECURITY.md#unresolved-risks)) |
| Heavy reasoning tier | In development | Nemotron 3 Super 120B served once on vLLM on the target hardware (gate G5) | Not part of the installed routing; the heavy tier runs on the everyday model |
| Image refinement | In development | Agent, rendering backends, ComfyUI workflows and a hand-off manifest; on hold | ComfyUI isn't stood up, and FLUX.1 Kontext [dev] needs a commercial licence |
| Document Markup and Annotation | Planned | The `document_markup` contract routes and returns an empty, review-flagged markup set; plan review already marks its own findings on an annotated copy | The general markup and annotation engine |
| Native Windows shell | In development | A Tauri window onto the served UI; the installer builds | Not yet verified on a client workstation |

## Architecture

ALIS is an **LLM-assisted, deterministically orchestrated multi-agent pipeline**. Language models do the reading, planning and writing; ordinary code decides what runs. The orchestrator picks the task agent and the retriever, a Reasoner proposes steps that rules classify as research or execution and assign to a model tier, a Researcher retrieves passages with provenance, and an Executor writes from only those passages. The orchestrator itself never calls a model, and no model chooses a tool, opens a network connection or decides what data it may see.

That control is deliberate:

- **Security and data-access boundaries are enforced in code.** Which collections a request may read, whether a document-only request may gather organization records, and whether anything may leave the network are decided before a model is involved, so a prompt can't widen them.
- **Mathematical correctness is protected.** Rankings and totals over a budget or schedule are computed by the program and checked against the stated total; the model states the computed figures, and an answer that contradicts them goes to review.
- **Execution is reproducible.** The same job takes the same route through the same agents, with each step's tier and status recorded.
- **Source evidence is auditable.** Every extracted or retrieved value carries its source, method, confidence and verification state, and only a person changes that state.

Two further rules hold everywhere: **never fabricate**, so an unreadable input is reported rather than guessed, and **assist, don't certify**, so every report is for a person to check. [docs/PIPELINE.md](docs/PIPELINE.md) describes the agents and [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) the components, job lifecycle and state ownership.

## Technical stack

| Layer | Components |
|---|---|
| Compute node | NVIDIA DGX Spark (GB10, ARM64, 121.7 GiB unified memory) |
| Model serving | Ollama and vLLM behind one OpenAI-compatible routing table; Nemotron-Parse under PyTorch for OCR |
| Models | Qwen3 30B A3B (planning, Q&A, drafting), Qwen3-VL 32B (vision), nomic-embed-text (768-d embeddings), Nemotron-Parse v1.1 (OCR); Nemotron 3 Super 120B for the heavy tier when stood up |
| Orchestrator | Python 3.12, FastAPI, Pydantic; Redis for job state and the ingest lane; Qdrant for vectors |
| Parsing | PyMuPDF, pdfplumber, ezdxf |
| Front end | React 18, TypeScript, Vite, Tailwind; a FastAPI back end for the front end (BFF) with SQLite and bcrypt; Tauri 2 for the Windows shell |
| Build and test | `uv`, npm, Playwright, gitleaks in CI |

Exact versions, the commissioned hardware specification and what hasn't been tried are in [COMPATIBILITY.md](COMPATIBILITY.md); models, tiers and the shared-memory constraint are in [docs/MODELS.md](docs/MODELS.md).

## Getting started

Prerequisites: Python 3.12+, [uv](https://docs.astral.sh/uv/), and Node 22.18+ (CI and the deployment kit use Node 26).

```bash
git clone <your-private-remote> alis && cd alis
./build.sh            # offline: restores, builds the UI and runs the suites; no GPU or services needed
./build.sh --qualify  # also requires disposable Redis and Qdrant in Docker, as CI does
./build.sh --live     # adds owner-gated suites that need a model endpoint, Qdrant and Redis
```

Settings come from `config/config.<env>.yaml`, selected by `ALIS_CONFIG`. Tracked values are placeholders. Per-deployment names, addresses and branding belong in an untracked `deploy.config` and `config/deploy.yaml`; see [deploy.config.example](deploy.config.example). Secrets live outside the tree, in `~/.alis-secrets/secrets.env` (mode 0600).

| Artifact | Command | Build on |
|---|---|---|
| Desktop shell installer (MSI) | `cd frontend/app-ui && npm install && npm run tauri icon src-tauri/icons/icon-source.png && npm run tauri:build` | Windows, with Rust, the Microsoft C++ Build Tools and WebView2 |
| Front-end offline kit | `frontend/deploy/offline-install/stage-frontend-assets.sh`, then `check-frontend-assets.sh` | x86-64 Linux or WSL2 |
| Orchestrator | `orchestrator/deploy/redeploy-orchestrator.sh`, from a `git archive` of this repository; see [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md#redeploying-the-orchestrator) | The compute node |

[INSTALLATION.md](INSTALLATION.md) installs them in order, with the firewall and privilege hardening.

## Documentation

| Read this | For |
|---|---|
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | Components, data flow, job lifecycle, state ownership |
| [docs/PIPELINE.md](docs/PIPELINE.md) | The agent pipeline, each task agent's state, the evidence checks |
| [docs/WORKFLOWS.md](docs/WORKFLOWS.md) | Corpus query, streaming and resumable ingestion, sessions |
| [docs/PARSING.md](docs/PARSING.md) | Reading a sheet, OCR safeguards, DXF, curated ingest, exclusions |
| [docs/MODELS.md](docs/MODELS.md) | Every model, routing, the memory constraint |
| [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) | Three-tier topology, configuration points, redeploy |
| [INSTALLATION.md](INSTALLATION.md) | Installing, in order |
| [docs/RUNBOOK.md](docs/RUNBOOK.md) | Operating the installation: outages, maintenance, rollback, restore |
| [docs/EXTENDING.md](docs/EXTENDING.md) | Plug-in points, adding agents, tools, file types and checklists |
| [SECURITY.md](SECURITY.md) | Trust boundaries, credentials, verified controls and unresolved risks |
| [VALIDATION.md](VALIDATION.md) | What has been verified, on what, and the hardware and model gate records |
| [COMPATIBILITY.md](COMPATIBILITY.md) | The versions this has run on, and what hasn't been tried |
| [docs/LIMITATIONS.md](docs/LIMITATIONS.md) | Every known limitation, in detail |
| [CHANGELOG.md](CHANGELOG.md) | Product changes |
| [docs/ADD-A-BACKEND.md](docs/ADD-A-BACKEND.md), [docs/SERVICE-AUTH.md](docs/SERVICE-AUTH.md), [docs/AUTH.md](docs/AUTH.md), [docs/ADMIN.md](docs/ADMIN.md), [docs/READ-ONLY-SOURCE.md](docs/READ-ONLY-SOURCE.md), [docs/WEB-SEARCH-SECURITY.md](docs/WEB-SEARCH-SECURITY.md), [docs/WSL2-LAN-ACCESS.md](docs/WSL2-LAN-ACCESS.md) | Focused references |

## Development status and known limitations

ALIS is installed and in use on its target hardware, and active development continues. The release installed on 2026-11-14 is deployed and healthy: each package was checked against its digest before it was unpacked, every service passed its health check, and the stores were unchanged. **Owner acceptance of that release is open.** The owner's browser testing passed the numerical answers, Plan Review on a real drawing set, conversation isolation, the composer and member isolation, and found eight areas failed or incomplete ([VALIDATION.md](VALIDATION.md#owner-acceptance-2026-11-14)). Each model and path has passed its hardware gate once (G1–G5, on synthetic inputs). **Production readiness is not claimed.** This source corresponds to the installed release; [VALIDATION.md](VALIDATION.md#source-correspondence) records how they were compared and where they differ.

The limitations that matter most:

- **Outputs are unreviewed by a domain expert** on the current model tier, and every result requires a person's review.
- **Plan review doesn't check building codes**, and checklists check presence, not values.
- **DWG isn't read**, and DXF is reported, not interpreted.
- **No per-project access control** inside the curated collection, and retrieval can't tell current from superseded revisions.
- **Security hardening is incomplete:** the browser keeps its session token in `localStorage`, plain-HTTP access to the UI remains open on the office network until a deployment removes it, and external providers may be reached over plain HTTP. See [SECURITY.md](SECURITY.md#unresolved-risks).
- **Not yet validated:** the office LAN path end to end, the Windows shell on a client workstation, independent multi-user security acceptance, and the encrypted backup set.
- **An interrupted job is reported, not re-run,** and the optional background queue runner should stay off.

[docs/LIMITATIONS.md](docs/LIMITATIONS.md) has the complete list.

## Security

The compute node accepts requests only from the front-end host, over a firewall and a fail-closed bearer token; the BFF is bound to loopback; source documents are mounted read-only; and nothing leaves the network unless a deployment turns on external AI providers and a user chooses one for a request. Web search is off too; once its search backend is connected, search queries would leave the network through the search airlock. [SECURITY.md](SECURITY.md) separates what the code does, what has been verified on the installation, and what is still open. Report suspected vulnerabilities privately to the repository owner.

## License

ALIS is source-available, not open source. Milan McClean licenses it under the [PolyForm Strict License 1.0.0](LICENSE) (`PolyForm-Strict-1.0.0`).

In short, with the license text governing: anyone may use ALIS for a noncommercial purpose, such as personal study, research or a hobby project, and charitable, educational, public research, public safety or health, environmental protection and government organizations may use it. The license does not permit changing ALIS, building new works from it, distributing it, or commercial use. Other uses need a separate license from the copyright holder; these terms don't limit licenses granted that way.

Third-party software keeps its own license, and the PolyForm terms don't apply to it. [NOTICE](NOTICE) names what ALIS depends on or fetches separately. The SPDX License List doesn't include PolyForm Strict, so package metadata declares it as `LicenseRef-PolyForm-Strict-1.0.0`.
