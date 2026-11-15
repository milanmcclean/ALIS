# Known limitations

Every known limitation of the current source and the installed deployment. The [README](../README.md#development-status-and-known-limitations) lists the ones that matter most; [VALIDATION.md](../VALIDATION.md) records the evidence behind each status, and [SECURITY.md](../SECURITY.md#unresolved-risks) the open security items.

## Reading documents

- **DWG is stored, not read,** because the compute node has no converter. DXF reading reports entities and computes measures, but doesn't interpret what they mean, and doesn't follow external references or expand blocks. A DXF over 1 GiB is refused, because the reader loads the whole file.
- **Field extraction targets one example document class,** sheets with title blocks. Other classes add label patterns through `config/extraction_labels.local.yaml`. A pattern can over-match, which is why each extracted value shows what was read.
- **Chunked upload has run in a real browser through a dropped connection and a reload, with a 300 MiB file over a tunnel,** not on a production network, and nothing near the 5 GiB limit has been tried. Uploads at or below 256 MiB still restart if the connection drops.
- **A set of hundreds of sheets hasn't been timed.** The measured figures are for a five-sheet sample ([WORKFLOWS.md](WORKFLOWS.md#streaming-ingestion)).
- **A bulk ingest is only as good as the review behind it.** The exclusion manifest and the application-data filter stop what they name, not what nobody has looked at, so a real `--full` over the whole source root refuses to run without `--reviewed`, set after reading its `--dry-run`.

## Answers and reviews

- **Output quality hasn't been judged by a domain reviewer** on the current model tier. Everything starts `unverified`.
- **The checklist module is an example, and checks presence only.** It finds sheets and extracted fields, not whether their values are right. One labelled example checklist ships, and real checklists are deployment data. See [EXTENDING.md](EXTENDING.md#more-checklists-and-document-classes).
- **Plan review doesn't check building codes.** It applies rules to what the sheets say, and keeps only the vision model's findings it can locate and confirm. Notes from the organization's records are shown for comparison, not as requirements. Scanned sheets receive the same OCR-text and rendered-sheet vision pass, but any finding is marked only at sheet level, not at a precise spot, and a scanned sheet's number and title aren't read, so cross-sheet references don't apply to it. It is a notes checker: on constructed test drawings it found six kinds of seeded inconsistency without flagging clean sheets, and missed three other kinds.
- **Retrieval can't tell current from superseded revisions,** and dense numeric text can outrank prose. The revision-identity code is installed but nothing enforces it yet.
- **A calculation over an incomplete or ambiguous table is refused.** The program computes over the whole uploaded document, so a ranking no longer depends on which pages were retrieved, but a table it can't read completely and unambiguously is refused for review instead of computed, and a table with no stated total is computed and flagged. When the model's draft doesn't state the computed figures, the program's answer replaces it, and the non-numeric part of a mixed question is lost from that answer.
- **An answer that repeats six consecutive words of the program's internal instructions is withheld** and sent to review, even when those words also appear in the document. This fails closed, so it can withhold a correct answer.
- **Research mode reads calculation intent from the planner's step,** not from the user's question, so a research step that drifts into ranking is judged by its own wording.
- **Whole-document coverage stops at 120 chunks.** Beyond that, a larger document falls back to the most relevant passages, and an "examined, not specified" reply says how much of it was examined.
- **Direct-document answers and project/revision authorization are installed but not active.** No answer path routes to the first, and nothing enforces the second.

## Capabilities not yet offered

- **Web Search isn't offered in the app.** The search airlock and the SearXNG adapter are implemented and tested, but the BFF route answers 503 unless `ALIS_WEBSEARCH_ENABLED=1`, and even then still runs a placeholder provider that returns canned text. The UI's search components are not mounted. See [WEB-SEARCH-SECURITY.md](WEB-SEARCH-SECURITY.md).
- **MCP connectors only probe.** The transport starts a deployment-listed server, initializes it and lists its tools; no workflow calls a tool yet, and no deployment has a server configured. An MCP server that detaches into its own session escapes the process-group cleanup; containing that needs OS-level isolation.
- **External AI providers are reachable only through the API.** The conversation UI doesn't offer one yet, and they have run only against a local mock, never a real provider account.
- **Document markup is a contract stub.** The `document_markup` application returns an empty markup set flagged for review. Plan review is what marks up a plan today.
- **Model load and unload from the admin console are simulator-tested only.** The node API has loaded and unloaded real models on the compute node; the console path through the front-end host hasn't run against it.
- **The heavy tier runs on the same model as the everyday tier** until vLLM is stood up. Nemotron 120B has served once on the hardware (G5) and isn't part of the installed routing.
- **Image refinement is on hold.** FLUX.1 Kontext [dev] is non-commercial by default, so the capability stays out of the UI until a Black Forest Labs licence is in place. The code and workflows are all here, and [compute/comfyui/setup.md](../orchestrator/compute/comfyui/setup.md) says how to bring it back.

## Jobs and recovery

- **The background queue runner is off by default; keep it off.** With it on, jobs leave the owned HTTP lifecycle for the runner's at-least-once recovery, and the runner would also run work an earlier release left on the lanes. Stranded-claim recovery on restart isn't closed for the runner.
- **An interrupted HTTP job needs a person to retry it.** Automatic execution is at most once: a job that may have started is reported as interrupted, about 15 seconds after a crash, and not run again. Retrying one that changes something outside ALIS can repeat that change. With the runner on, recovery is at least once instead: a stall of 15 seconds or more can let a stale and a current generation both run side effects, and only the current generation's result and state persist.
- **Work queued by an earlier release stays queued.** The HTTP path never runs, reorders or removes it, so what to do with it is a decision for the deployment. On the installed deployment the operations view reports about 238 queued jobs; what they are hasn't been established.
- **D-1 — long stall during upload ingest.** An upload whose run ends without a final state, as after an interruption of 15 seconds or more, is now requeued and read again; sheet writes are idempotent. This is tested by simulation and hasn't yet been re-run against a real stall.
- **An upload that keeps ending unfinished is quarantined** after a capped number of attempts and reported as failed; it isn't tried again automatically.
- **A failed job leaves `/health` degraded after its dependencies recover,** until a policy for that is decided. While a dependency stalls, `/health` answers within about 2.5 seconds and names the stage that stalled.
- **Production jobs aren't part of the lifecycle evidence.** Crash, stall and concurrency behaviour comes from automated suites on disposable Redis.

## Security and access

- **No per-project access control** inside the curated collection.
- **Two-user data scoping is implemented and unit-tested on the BFF.** Independent multi-user security acceptance is not complete.
- **Security reviewed once, read-only.** The installed deployment was reviewed live on 2026-11-11 ([VALIDATION.md](../VALIDATION.md#security-review)): the firewall, loopback binds and file modes hold; TLS at the front-end and privilege reduction were open; session expiry has since been installed, and session tokens are stored as digests since 2026-11-12.
- **The browser keeps its session token in `localStorage`, and external providers may be configured with plain `http://` URLs.** The installed front end also lacks this source's bounded MCP read. See [SECURITY.md](../SECURITY.md#unresolved-risks).

## Deployment and operations

- **Installed, hardware gates passed once, owner acceptance open.** The release of 2026-11-14 runs in production and passed its health checks at installation, and gates G1–G5 have passed once each, on synthetic inputs. The owner's browser testing of that release found product issues still to be resolved. Neither the office LAN path nor the Windows shell has been validated.
- **No answer runs a real model through the live service as part of an installation.** Real-model checks run before installation, from a staging copy of the code being installed.
- **The Windows scripts are only partly run.** The LAN script's mirrored networking and boot task have run on the target, but the result hasn't been validated from a second PC. The install launcher, the portproxy path and the client scripts have never run.
- **Recovery rehearsed once, from unencrypted copies.** A local restore drill on 2026-11-11 brought the Redis, Qdrant and front-end data and the release source back in a disposable environment and started both services against them ([VALIDATION.md](../VALIDATION.md#restore-drill)); the encrypted backup set has not been exercised.

## Known defects

- **The Account dialog's last controls need a second scroll at laptop heights.** Since 2026-11-12 the Account panel scrolls on its own inside the dialog, so at 1366×768 and 1280×720 scrolling the dialog doesn't reach the password controls; scrolling inside the panel does. The dialog browser suite fails its two `bottomControlReachable` checks on this.
- **Plan Review's stair-limit check compares notes pairwise on each sheet.** At the cap of 8,000 notes a worst-case sheet takes about half a second, so a hostile upload of many such sheets can hold a Plan Review job for minutes.
- **Two OCR-quality patterns are quadratic on runs of whitespace** (`app/parser/ocr_quality.py`). Their input is OCR output, bounded by the OCR model's token budget.

## Since the 2026-11-14 release

- **Checklist drafting has no message composer,** and a deployment's own checklist is fixed in place: it can't be selected, cleared or dismissed.
- **Plan Review's report when nothing was found** is a valid PDF, but of limited use to an architect.
- **No route returns an uploaded file.** The attachment line shows what was read; the original document isn't downloadable.
- **A capability doesn't carry material to another.** Choosing another capability opens a fresh workspace, so its documents are uploaded again there.
- **Conversations started before the release have no capability recorded,** and a browser tab still showing the previous UI can get a 409 when it posts another capability into a conversation the new UI started. Reloading fixes it.
- **An upload started from the neutral home page shows the neutral header** until the page is reloaded.
- **The AI-provider setting is shown read-only.** Changing it is a deployment change and a restart.
- **Stored secrets aren't read by any feature yet.** The Connectors page keeps them, labelled, for connectors that will use them.
- **Completed account requests are archived one at a time.**
- **Extreme pages are bounded.** A height label behind more than eight qualifying words isn't read; a title-block or measure value over 400 characters isn't taken; at most 400 measures, callouts and room areas are kept per page and 4,000 per file; Plan Review reads at most 8,000 notes per page and 4,000 characters per note. Each bound reached is recorded as a limitation on that sheet.
