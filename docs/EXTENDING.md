# Extending ALIS

What's already pluggable, what needs wiring, and how to add the next things. It's honest about the difference, because "pluggable" only means something where it's true.

## Where things plug in

| Extension | Effort | How |
|---|---|---|
| A new LLM or tier target | **Config only** | Repoint `model_tiers`. Anything OpenAI-compatible works |
| An embedder | **Config, or a small adapter** | `@register("embedding", ...)`. A new dimension means re-creating the collections |
| An OCR engine | **Small adapter** | `@register("ocr_transport", ...)`, normalizing to `{bbox, text}` elements. Tiling is reused |
| A vision backend | **Small adapter** | `@register("vision", ...)`, returning a `VisionResult` |
| A rendering backend | **Small adapter** | `@register("rendering", ...)` |
| A queue | **Small adapter** | `@register("queue", ...)` |
| A new task agent | **One file** | Declare it with `@capability`. See below |
| A tool for task agents | **One call** | `register_tool(name, fn, description)`. See below |
| A new upload file type | **Needs wiring in 4 places** | See below |
| A new UI capability | **One declaration, plus optional UI** | A `UIMode` on the agent. A text mode works from that alone. See the residual list below |

The six backend kinds are in [ADD-A-BACKEND.md](ADD-A-BACKEND.md), with each one's interface and tests. `GET /health` lists what's registered, tools included. This is deliberately not an open plugin system: there are no entry points and no loading by path, which keeps a sealed box sealed. The only code that loads is `app/agents/tasks/` and the dotted module names an operator lists in the config.

## Adding a capability

Write one file, `app/agents/tasks/<name>.py`, and restart the orchestrator:

```python
from schemas.common import ModelTier
from schemas.jobs import Job

from .base import TaskAgent, TaskResult
from .declare import UIMode, capability


@capability("summary_note", tier=ModelTier.everyday,
            mode=UIMode(label="Summary Note", blurb="Summarize what the corpus says on a topic."))
class SummaryNoteAgent(TaskAgent):
    def handle(self, job: Job) -> TaskResult:
        found = self.tool("corpus_search", query=job.input.instruction or "")
        if not found["found"]:
            return TaskResult(job.application, output={"answer": None, "sources": []}, requires_human_review=True,
                              provenance_summary=f"nothing to summarize: {found['reason']}")
        ...
```

The agent inherits the session retriever, the job lifecycle, and review handling. Keep it thin, and delegate reasoning to the core. Return `requires_human_review=True` whenever a person should look.

Check it with `GET /capabilities`, then add an offline test to `build.sh`.

**Outside `app/agents/tasks/`:** import the same names from `app.agents.tasks`, and list the module in the config, as a dotted name importable from the service's `sys.path`:

```yaml
agent_modules: ["site_agents.summary_note"]
```

Listing a module is a trust decision. It imports with the service's full privileges, so it has to get onto the box the same way the rest of the code does. A path is refused, and nothing off the list is imported.

### What's declarative now

| Was | Now |
|---|---|
| `ApplicationType` value in both schema trees | `Job.application` is any well-formed name, and the orchestrator decides whether it's registered. `ApplicationType` stays as names for the shipped applications, for code to refer to |
| `APPLICATION_MAP` and `AGENTS_BY_NAME` entries | Derived from `@capability` and, for an agent reachable only by name, `@named_agent` |
| `_TIER_POLICY` entry | The `tier` in the declaration |
| A mode in `server/modes.py` | The `UIMode` in the declaration, served by `GET /capabilities` to the BFF's `/api/modes` |
| The check that keeps `document_ingest` off `POST /jobs` | `created_by="POST /uploads"` in its declaration. The refusal is the same |

`POST /jobs` answers 422 for an unregistered application, naming `GET /capabilities`. A name that's already declared can't be taken: the declaration raises, so a module can add a capability but can't replace one.

An allowlisted module that fails to import is rolled back, and the service starts without it. Its applications are refused, `/capabilities` and `/health` report it under `module_errors` and `capability_module_errors`, and `/health` reads `degraded`. The traceback is in the service log. A broken module inside `app/agents/tasks/` stops startup instead, because that's shipped code and `build.sh` catches it.

### Residual wiring

What a new capability still doesn't get for free:

- **The static fallback, for agents in this repository.** `server/modes.py` keeps a copy of the built-in modes, so the UI loads while the orchestrator is down. A mode added inside `app/agents/tasks/` has to be added there too, and `scripts/test_registry.py` fails until it is. A mode from an allowlisted module doesn't appear while the orchestrator is down, when nothing could run it anyway.
- **UI entry views.** A new mode gets a sidebar row, its label and blurb, a plain fallback icon, a generic placeholder, and the composer. Anything richer is keyed by mode id, and is optional: `CapabilityHome.tsx` (entry view), `icons.tsx`, `Composer.tsx` (placeholder), and `capabilities.ts` (suggestion).
- **File modes.** `input="file"` is only a declaration, and there's no generic file entry view. A mode that needs one has to build it.
- **Showing the result.** The BFF shows `answer`, `text`, `summary`, or `draft` from the output, and otherwise prints it as JSON. Structured output needs its own view.
- **Routing inside an upload conversation.** The BFF sends `document_read` and plain `general_assist` questions in such a conversation to grounded Q&A, by literal mode id. Any other mode, a new one included, keeps its own application and gets the `session_id`.
- **Restarts.** Discovery runs at startup, and the BFF caches the modes for 30 seconds. The UI reads them once per page load. A mode cached from before a restart that dropped its application gets the orchestrator's 422, not a silent failure.
- **Upload-specific behaviour.** `Orchestrator._retriever_for` and `_note_session_coverage` still name `document_ingest` directly. That's behaviour, not registration.
- **The gateway's tier hint.** `_TIER_HINT` in `gateway.py` is only a hint, and a new application defaults to `everyday`. The orchestrator applies the declared tier either way, and logs the change on the job.

## Adding a tool

A tool is a plain function an agent calls from its own code. Nothing hands tools to a model, and there's no tool-calling loop.

```python
from app.plugins import register_tool

def word_count(cfg, *, retriever=None, text=""):
    return {"words": len(text.split())}

register_tool("word_count", word_count, "Counts the words in a text.")
```

Register it in a module the registry already imports, such as `app/agents/tasks/tools.py`. An agent then calls `self.tool("word_count", text=...)`, which passes the job's retriever, so the session scope holds. An unknown name raises `KeyError`, and the job fails loudly. A name that's already taken raises `ValueError`. `GET /health` lists tools under `backends.tool`, and `GET /capabilities` lists them with their descriptions.

`corpus_search` is the one that ships: read-only, through the retriever, returning passages with citations, and `found: false` with a reason when there's nothing. No shipped agent calls it yet; they use the core's retrieval.

Nothing sandboxes a tool. Read-only is a rule for whoever writes one, not something the registry can enforce, so the rules below apply to tools too.

## Adding an upload file type

1. `app/uploads/policy.py`: add the extension to `KINDS` and its first-bytes check to `sniff_ok`.
2. `frontend/app-ui/server/uploads.py`: add the extension to `EXTENSIONS` and to `_sniff_ok`, so the user gets a clean refusal.
3. `frontend/app-ui/src/lib/uploads.ts`: add it to `UPLOAD_EXTENSIONS` and the label.
4. `app/uploads/pipeline.py`: route the new kind in `run()`. Add a reader to `extract_worker.py`, which keeps a crash in its own process. Report anything it can't read as unread.

## Image refinement

**Already there:** the `rendering_refiner` agent, a `RenderingBackend` protocol with `flux`, `external`, and `stub` backends, four ComfyUI workflows, and a neutral handoff manifest for outside tools (`rendering_handoff.py`).

**What it needs:**

- Stand up ComfyUI and the FLUX.1 weights, using `compute/comfyui/setup.md`. **Buy the commercial licence first.**
- **Connect the input image, which is the real gap.** The UI's rendering flow still uses the old local `/api/upload`, so the reference image stays on the front-end PC, where the compute node can't read it. Route it through the streamed upload instead, with an `image` kind that isn't ingested for search.
- Schedule it. FLUX can't be resident with everything else, so it has to load on demand, and it needs a guard like the one on OCR. That guard is `heavy_model_resident` in `app/uploads/pipeline.py`.

**An outside renderer** (D5, Omniverse) is a handoff, not an integration: `export_handoff` writes the manifest, and the outside tool imports it. A sealed platform shouldn't drive a renderer it doesn't own.

## CAD files (DWG and DXF)

**Already there:** DWG uploads are accepted, stored, and honestly reported as unread, because no converter is installed on the compute node. This deployment's USB carries the ODA File Converter installer (the kit's staging scripts don't fetch it; it comes from opendesign.com), and it's not wired to anything.

DXF is read by `read_dxf`, through `app/uploads/dxf.py`: stated units, extents, layer and type counts, positioned text, dimensions, block inserts with attributes, closed polyline areas and perimeters, and line, arc, and circle totals by layer. It's indexed for search and reported as provenanced `Callout` and `Space` values. [PARSING.md](PARSING.md#dxf) has the exact list.

**Not read:** external references, what's inside a block definition, a paper layout's scale, and the entity types PARSING.md lists. **Not attempted:** what any of it means. Nothing identifies an outline, pairs a dimension with its object, or infers a unit.

**What it needs, in order of value:**

1. **DWG to DXF.** ODA runs on Windows, so the front-end PC is the natural place. Before forwarding, the BFF would convert, then send the DXF on. Alternatively, an ARM64 Linux build could run on the compute node as a step in `app/uploads/pipeline.py`. Check its licence and availability first. Either way, `read_dxf` takes it from there.
2. **More of the file.** Expanding block contents, reading paper-layout viewports for scale, and following external references are each separate work. An external reference needs a confined way to reach the other file, so it can't read outside the uploads area.
3. **Meaning.** Tying text to the outline around it, or a dimension to the entity it measures, would be a new inference step. It has to carry lower confidence and go to review, and it doesn't belong in `app/uploads/dxf.py`, which only reports what's in the file.
4. **Live CAD integration.** A plugin inside AutoCAD would be new work in a new language. Nothing here helps with it except the upload API.

## More checklists and document classes

**Already there:** the checklist module is an example of what can sit on top of document ingestion. The ingest pipeline saves each session's `DocumentSet` beside its manifest, without raw text, merged across its uploads, and removed with the session. `checklist_check` and `checklist_draft` take `session_id` and `checklist_id`, and the Checklist Drafting mode offers a list from `GET /checklists`. `check_compliance` is deterministic, and every `ComplianceReport` requires review, which the schema enforces.

One checklist ships, in `orchestrator/config/checklists/`, labelled as an example: "Example document package review". Domain-specific checklists are deployment data and aren't part of this repository.

**Add a checklist.** Set `checklists_dir` in `config/deploy.yaml` to a directory that isn't tracked (`config/checklists.local/` is ignored by git), and put one JSON or YAML file per checklist in it. No restart is needed. A file that doesn't validate is left out, and `GET /checklists` reports it by name. So is a second file using an id that's already taken.

```yaml
checklist_id: my_review          # lower-case letters, digits, - and _. A job names the checklist by this
title: My review                 # what the UI shows
description: Optional, one line
example: false                   # true shows an Example label
authority_name: Who it comes from
authority_id: my_authority
checklist_type: my_review
items:
  - requirement_id: R1
    description: Cover sheet present
    category: sheet_required     # sheet_required, data_required, form_required, calculation_required, other
    satisfied_by_sheet_types: [title]             # any sheet of these types...
    satisfied_by_sheet_titles: [cover]            # ...or whose extracted title contains these words
  - requirement_id: R2
    description: Project fields present
    category: data_required
    satisfied_by_fields: [project_name, document_date]  # title-block fields, each found on some sheet
    mandatory: false             # not found: needs_review instead of missing
```

An item is `satisfied` only when everything it names was found. Otherwise it's `missing`, or `needs_review` if it isn't mandatory, with the reason and any partial evidence. An item that names nothing to look for goes to `needs_review`, because extraction can't speak to it. Nothing is back-filled. Sheets that couldn't be read aren't evidence of anything, and each gap and the report's notes say they may hold what wasn't found.

**What it doesn't do:**

- **It checks presence, not correctness.** A field counts when a label pattern found a value, and a pattern can over-match: a title of "Revision Log" reads as a revision of "Log". That's why each piece of evidence shows the value that was read, and why a person reviews it.
- **Sheet types come from the sheet number's prefix,** so a document set numbered differently falls to `other`. `satisfied_by_sheet_titles` is often the better test. `config/extraction_labels.local.yaml` adds label patterns for a deployment's own documents.
- **Sessions from before this change have no saved set.** A checklist says so, and uploading the file again fixes it.

**What it needs next, in order of value:**

1. **Deepen the check.** Checking values, such as a measured field against a limit, is a rule engine over extracted callouts. Keep it deterministic and keep it flagged for review.
2. **Other consumers.** A saved `DocumentSet` isn't specific to checklists. `sessions.documents()` is what any new agent would read.

## Rules for anything new

- **Never fabricate.** Return only what was actually read or produced. Report the rest as unread.
- **Assist, not certify.** A person decides. Mark anything that needs one.
- **Stay confined.** Reads go through `resolve_source_path` or `resolve_upload_path`, and writes never reach the read-only mount or the curated collection.
- **Stay sealed.** No new outbound connection without its own airlock.
- **Prove it.** Add an offline test to `build.sh`, and a live one to `scripts/run_live_suites.sh` if it needs real services.
