# Agents

Two layers: a general **core** that does the thinking, and thin **task agents** that frame a job and delegate to it. The orchestrator never calls a model itself. Its control flow is deterministic: pick the agent, pick the retriever, run, record the status.

## The core (`app/agents/core/`)

`solve(goal)` runs a plan through three agents. A result goes to review if any step was unverified, flagged, or ungrounded.

| Agent | Does | Never does |
|---|---|---|
| **Reasoner** | Breaks a goal into ordered steps, and classifies each by rule as `research` or `execute`, `everyday` or `heavy` | Substitute a generic plan when the model fails. It flags instead |
| **Researcher** | Retrieves passages, each with provenance | Invent a citation. No hits means no passages, and review |
| **Executor** | Produces a step's output from the passages it was given | Ship a truncated or empty answer as finished. Both are flagged |

`LLMClient` enforces two rules for all of them: reasoning models get a sufficient token floor, and leaked `<think>` monologue is stripped.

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

An answer from a partly read document, whether it's still being read or finished with sheets unread, says how many sheets were readable, and goes to review.

A checklist goes further: while any of a session's files is still being read it gives no report at all, because a partial set would report as missing whatever just hasn't been read yet. It says so and goes to review. It does the same when there's no document set, or nothing in it could be read.

## Rules agents can't opt out of

- **Never fabricate.** Values come only from real extraction or retrieval, each wrapped in `ProvenancedValue`.
- **Assist, not certify.** Everything starts `unverified`, and only a person moves it. Compliance reports always require review.
- **Confined reads.** `document_reader` goes through `resolve_source_path`, and `document_ingest` through `resolve_upload_path`.

Sign-off happens on the flagged answer itself: Approve or Reject, with an optional note. The BFF binds the decision to a hash of the exact bytes reviewed, so a result that changes afterwards shows as needing review again.
