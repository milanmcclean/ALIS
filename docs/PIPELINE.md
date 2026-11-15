# Agents

Two layers: a general **core** that does the thinking, and thin **task agents** that frame a job and delegate to it. The orchestrator never calls a model itself. Its control flow is deterministic: pick the agent, pick the retriever, run, record the status.

ALIS is an **LLM-assisted, deterministically orchestrated multi-agent pipeline**. Models read, plan and write; code decides what runs, in what order, against which data. No model chooses a tool, opens a connection or widens what a request may read.

## Why the control is deterministic

- **Security and data-access boundaries.** The retriever a job gets, whether it may gather organization records, and whether anything may leave the network are fixed by code before any model runs. A prompt, including text injected through an uploaded document, can't change them.
- **Mathematical correctness.** With the evidence checks on, rankings and totals over a table are computed by the program and checked against the stated total; the model only states them, and a contradiction is flagged ([below](#evidence-checks)).
- **Reproducible execution.** The same job takes the same route, and each step's kind, tier and status are recorded in the result.
- **Auditable source evidence.** Every value carries its provenance, and review decisions are bound to a hash of the bytes reviewed.

This is a deliberate trade: the pipeline gives up open-ended tool use by the model in exchange for boundaries that hold regardless of what the model generates. A capability that needs a model to act on the outside world would reopen the threat model in [WEB-SEARCH-SECURITY.md](WEB-SEARCH-SECURITY.md#architecture-why-it-stays-sealed).

## The core (`app/agents/core/`)

`solve(goal)` runs a plan through three agents. A result goes to review if any step was unverified, flagged, or ungrounded.

| Agent | Does | Never does |
|---|---|---|
| **Reasoner** | Breaks a goal into ordered steps, and classifies each by rule as `research` or `execute`, `everyday` or `heavy` | Substitute a generic plan when the model fails. It flags instead |
| **Researcher** | Retrieves passages, each with provenance | Invent a citation. No hits means no passages, and review |
| **Executor** | Produces a step's output from the passages it was given | Ship a truncated or empty answer as finished. Both are flagged |

`LLMClient` enforces two rules for all of them: reasoning models get a sufficient token floor, and leaked `<think>` monologue is stripped.

Every extracted or retrieved value is a `ProvenancedValue`: the value plus method, confidence, source, and a verification state that starts `unverified`. Only a person changes that state.

## Task agents (`app/agents/tasks/`)

Each agent declares what it serves, with its tier and any UI modes, using `@capability` from `declare.py`. `registry.py` derives the application map, the tier policy, and `GET /capabilities` from those declarations. It imports only this package and the config's `agent_modules`. See [EXTENDING.md](EXTENDING.md).

| Agent | Application | What it does | State |
|---|---|---|---|
| `general_assist` | `general_assist` | Plain chat, or dispatches on `mode` to the two below. Refuses with no grounding | Working |
| `knowledge_qa` | mode of `general_assist` | Always retrieves first, then answers with sources, or says it doesn't have that | Working |
| `researcher` | mode of `general_assist` | Multi-step research over the index: plans it, answers each step from its own passages, and synthesizes the findings. External search only through the airlock, and only when enabled | Working, corpus only |
| `document_ingest` | `document_ingest` | Runs one uploaded file through the sheet pipeline into its session collection. Created only by the upload routes | Working |
| `document_reader` | `document_read` | Reads a PDF under `source_root` into a `DocumentSet` | Working for files on the read-only mount. The app's uploads use `document_ingest` instead |
| `checklist_drafter` | `checklist_check`, `checklist_draft` | An example module. Checks a session's saved `DocumentSet` against a chosen checklist, deterministically, and always requires review. A requested narrative is drafted by the model and returned marked unverified. It isn't part of the check | Working end to end from the UI, with one labelled example checklist. Checks presence only, not values. Real checklists are deployment data. See [EXTENDING.md](EXTENDING.md#more-checklists-and-document-classes) |
| `plan_review` | `plan_review` | Reviews a session's PDF plan: rules over each sheet's notes, a vision read whose findings are kept only when located on the sheet and confirmed on a second look, the organization's records quoted for comparison, an annotated PDF, and a written list. Always requires review | Working |
| `system_info` | questions to `general_assist` | Answers questions about the system itself (help, models, the archive, uploads, status, privacy) from real state, with no model or retrieval. Picked by a narrow match before routing | Working |
| `document_markup` | `document_markup` | Returns an empty `MarkupSet`, flagged for review. Plan review is what marks up a plan | **Contract stub.** Not offered in the UI |
| `rendering_refiner` | `rendering_refinement` | Image-to-image refinement through ComfyUI | **Wired, not stood up.** ComfyUI isn't running. `rendering_handoff.py` exports a neutral manifest for outside tools |

Agents can call registered tools from their own code with `self.tool(name, ...)`, which passes the job's retriever. `corpus_search` is the one that ships, and it's read-only. No shipped agent calls it yet, and tools never reach the model layer.

## How a session changes a job

When a job carries `session_id`, the orchestrator wraps the shared retriever in a `SessionRetriever` before building the agent. Agents don't change: they call `.search()` as always. They get the session's passages first, then up to `curated_reference_k` curated ones, each marked with its scope. The Executor is told to never state an organization record as a fact about the uploaded project.

A session search that can't read the session's collection raises `SessionUnavailable` instead of returning curated passages alone, and the agent answers that the uploaded document couldn't be read, flagged for review. A request that asks for the uploaded document only ("using only the uploaded document", "don't use other projects"), and every checklist check, checklist draft and document markup, gathers no curated passages at all. A question about the whole document (list every system, what isn't specified, whether a model number is stated anywhere) gets every chunk of it in page order, up to 120, instead of the top few. When such a document doesn't state what was asked, the reply names the document, says it was examined and how much of it, and cites only it.

An answer from a partly read document, whether it's still being read or finished with sheets unread, says how many sheets were readable, and goes to review.

A checklist goes further: while any of a session's files is still being read it gives no report at all, because a partial set would report as missing whatever just hasn't been read yet. It says so and goes to review. It does the same when there's no document set, or nothing in it could be read.

## Evidence checks

`app/evidence/` holds deterministic checks the answer path can use, each behind its own flag, all off by default in this source
([DEPLOYMENT.md](DEPLOYMENT.md#configuration-points) maps each to its environment variable, such as `ALIS_EVIDENCE_TABLES`; [VALIDATION.md](../VALIDATION.md#evidence-by-feature) records which the deployment has turned on):

| Flag | Effect |
|---|---|
| `deterministic_tables` | For a ranking, top-N, total or percentage asked of an uploaded table, the program reads the whole uploaded document, parses the table (including two-column Low/High budgets, ranked by the High column, with the stated total taken from the High column by position) and computes the answer, with each division shown. The model still drafts; the draft is delivered only if it states the computed items in order, each with its own figure, and otherwise the program's own answer is delivered and says the draft wasn't used. It refuses, and the answer goes to review, when the table is incomplete or ambiguous, a row is uncertain or a value can't be attributed; a table with no stated total is computed and flagged. A calculation is made only when the user asks for one, and such a question brings in no curated passages |
| `evidence_contract` | Checks, claim by claim, that the answer states the computed figures, each item with its own figure. A contradiction marks the answer for review |
| `lexical_mutation_aware` | Invalidates the in-process BM25 index on any content change in a collection, not only on a change in its point count |
| `direct_document` | Eligibility and evidence assembly for answering from a whole small document. Nothing routes to it yet |
| `project_revision` | Project and revision identity, with ambiguity preserved. Nothing enforces it yet, and with no entitlement policy access is unchanged |

`app/evidence/eval/` is a harness for scoring answers against reviewed keys, with a synthetic question set.

Two final checks run on every Executor answer, whatever the flags: an answer that repeats the program's own instruction text is withheld and goes to review, and a money figure or percentage that appears in neither the passages nor the request is called out and goes to review.

## Rules agents can't opt out of

- **Never fabricate.** Values come only from real extraction or retrieval, each wrapped in `ProvenancedValue`.
- **Assist, not certify.** Everything starts `unverified`, and only a person moves it. Compliance reports always require review.
- **Confined reads.** `document_reader` goes through `resolve_source_path`, and `document_ingest` through `resolve_upload_path`.

Sign-off happens on the flagged answer itself: Approve or Reject, with an optional note. The BFF binds the decision to a hash of the exact bytes reviewed, so a result that changes afterwards shows as needing review again.
