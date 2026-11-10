# Changelog

## Unreleased

- **Job admission is atomic.** A new job is reserved in Redis in one operation. A conflicting retry gets HTTP 409. Proven on disposable Redis, not by a production POST.
- **An HTTP job runs only in the process that accepted it.** It is registered to that process in the same atomic step that creates it, and dispatch never takes, reorders or acknowledges other queued work, including work an earlier release left on the lanes.
- **Every submitted job ends with a truthful answer, even across a crash, a restart or a Redis outage.** A job is never re-run automatically. If it can't finish, it is reported as not started, as cancelled, or as interrupted; an interrupted job's retry hint depends on whether the job changes anything outside ALIS. A saved result is never reported as a failure. A running service resolves its own unfinished jobs without waiting for a restart, and a submission while the queue is unavailable gets HTTP 503. See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md#job-lifecycle).
- **Interactive work yields to heavy work** after a short burst, so heavy jobs are not starved.
- **Cancel is persisted.** A queued job becomes a cancelled failure in one write; a running cancel is kept across worker updates. A model call already in flight is not interruptible.
- **Crashed claims can recover:** a short exclusive lease, recover on start, and a bound of three attempts before quarantine. A per-claim generation token fences stale workers on persist and ack. Independently tested: the previous live-claim stall duplicate (LEASE-1), upload-strand, and claim-strand cases pass on disposable Redis. With the queue runner on, execution is **at-least-once**: an interruption of 15 seconds or more can let stale and current generations both run side effects, and only the current generation persists. The background queue runner ships **off**.
- **Upload and cancellation limits:** a job whose record contains the text `job_cancelled` can now save its result (D-2, fixed). An upload whose run ends without a final state, for example after a stall of 15 seconds or more, is now requeued and read again instead of staying `running` (D-1; tested by simulation, not yet against a real stall). A foreign generation on an ingest key can still make the upload worker requeue in a tight loop (D-3, open).
- **A queued job is re-checked at the moment it runs,** so a withdrawn capability cannot execute.
- **Spark redeploy keeps live overlay files** (models list, spark config, ingest exclusions). Throwaway-tested.
- **Dell frontend/BFF staging pack:** hashed pack, apply, rollback, preserve excludes, owner-only SQLite modes. Disposable and apply-refusal tested. The accepted release package is installed on the production front-end host.
- **Post-install acceptance waits for the services to answer,** for up to `ALIS_ACCEPTANCE_READY_TIMEOUT` seconds (default 60), because a unit is reported active before it listens. If they don't answer, it stops with each endpoint's last status. Not in the installed package.

- **Sign-in by username or email,** matched without regard to case, with lockouts kept in the database and an admin who can clear them.
- **Per-user isolation:** settings, connectors, connected accounts, and secrets belong to one user. Secrets are encrypted per user and never returned. The admin's old ability to read any job is gone, and a user's review queue holds only their own results.
- **Admin console, in full:** create, edit, disable, delete, reset, and audit users; the event log with detail, filters, paging, export, and archive-before-clear; models; and scoped operations.
- **Choose the model that answers you:** a label under the message box, as in desktop chat apps, lists the installed models that fit, shows the load time on a switch, and names the model in each answer. The admin sets the default and the allowed set.
- **Questions about the system get real answers:** help, loaded models, the archive's size, your last upload by its real upload time, status, and privacy, with no retrieval. A date in a filename is never read as an upload date.
- **Plan review:** rules and a verified vision read flag possible problems on an uploaded plan, marked where they are on an annotated PDF, with a written list, always for review.
- **Sign-off on the answer itself:** a flagged answer has Approve and Reject, bound to the exact text reviewed.
- **Find-your-work searches your uploads and the archive** by name, where those tabs used to be empty.
- **Research results are always flagged for review.**
- **The page stays usable at any width:** the sidebar opens over a narrow window instead of squeezing it, its collapsed state is the user's own, and a view that fails to draw says so instead of going blank.
- **Web search isn't shown** while its route returns placeholder text.

- **Image refinement is on hold.** The ComfyUI/Kontext pipeline stays in the tree and is refused until `image_refinement_enabled` is on and a FLUX.1 commercial licence is in place. It is not offered in the UI. See [setup](orchestrator/compute/comfyui/setup.md).
- **Answers give everything the passages state,** not only the first thing that answers, and a large project now counts as named, so its search narrows to it.
- **Document Extraction shows what it extracted:** the saved message lists the project fields, each sheet and how it was read, spaces, and callouts, and marks unverified values.
- **Answers stay with the project a question names:** the model is told each passage's source, and to use only that project's.
- **Hybrid retrieval:** vector and lexical search, plus a vector search limited to files the question names, merged and reranked, with the model picking from the best 40. Measure against a deployment's own questions with `scripts/eval_retrieval.py`; those questions stay out of the repository. See [docs/WORKFLOWS.md](docs/WORKFLOWS.md#retrieval).
- **Research is multi-step:** it plans the question, answers each step from its own passages, and writes a summary from those findings alone, with each finding shown beneath it. A step the sources can't answer stays visible, and flags the result.
- **OCR can't index what it invented:** a page of noise or texture isn't sent to the model, and output with no real text, in the wrong script, or one token repeated leaves the page unread. See [docs/PARSING.md](docs/PARSING.md#ocr-that-invents-text).
- **Admin surface hidden:** to anyone but the admin, every admin route answers exactly as an unknown path, on any method, and the console is a separate bundle only the admin's sign-in names. There's exactly one admin, enforced by the database, made with `add_user.py --admin`. Sign-up and the roster can't grant it, and `ALIS_ADMIN_EMAIL` is gone.
- **Health reports real services:** the orchestrator's `/health` asks each configured service, and the console shows the answer with the real host and port. The open `/api/health` says up or down and no more. While Redis is down, orchestrator `/health` may return an error instead of a structured unavailable state; it does not report healthy.
- **One service token name:** `ALIS_ORCH_TOKEN` everywhere. A rotation removes a copy under any other name, the redeploy refuses a secrets file holding one, and `TOKEN_SOURCE_KEY` is gone.
- **Checklist module, end to end from the UI, as an example module:** the ingest pipeline saves a session's `DocumentSet` beside its manifest, merged across uploads and removed with the session. Checklists are JSON or YAML files, with one labelled example shipped and a `checklists_dir` config key for a deployment's own. Choose one in the Checklist Drafting mode, run it against the conversation's documents, and read satisfied, missing, and needs-review items with their evidence. A session still being read gets a plain answer instead of a report. A requested narrative comes back marked unverified. `GET /checklists` and `/api/checklists` list them.
- **Chunked, resumable upload:** files above 256 MiB send 32 MiB at a time, each chunk checksummed, and continue after a dropped connection, a reload, or an orchestrator restart. The single streamed POST stays for small files and older clients. Tested on a simulated slow, flaky link, not yet on a real network or from a real browser.
- **DXF geometry:** per layout, stated units, extents, layer and type counts, positioned text, dimensions, block inserts with attributes, closed polyline areas and perimeters, and line, arc, and circle totals. It's searchable, reported as provenanced `Callout` and `Space` values with `method=vector`, and summarized on each sheet row. Items are capped per type, and nothing interprets what the geometry means. A DXF layout with geometry and no text now indexes instead of reporting unread.
- **Declarative agent and tool registry:** an agent declares its application, tier, and UI modes in one file, `Job.application` takes any registered name, and an unknown one gets a 422. `GET /capabilities` lists it all, and the BFF's `/api/modes` uses it, falling back to its static modes. Outside modules load only from an explicit config allowlist. `register_tool`, with a read-only `corpus_search`.
- **Idle limit on upload bodies:** a request body with no bytes for 300 seconds gets a 408 at the BFF and the orchestrator, which frees its connection and file handle. A client that vanishes without closing sends nothing that would otherwise wake the read.
- **Safer bulk ingest:** both ingest scripts skip application data by path, and a real whole-root `--full` needs `--reviewed` after its dry run.
- **Live document upload:** streamed through the BFF to a per-session collection, with sheets searchable as they're read, citations that separate the upload from organization records, an automatic guard on OCR while the heavy model is resident, and a drop/retain policy.
- **Durable ingest exclusions:** a hash-only manifest keeps removed documents out of any re-ingest.
- **Staged orchestrator redeploy,** with a backup, verification, and automatic rollback.
- `/docs`, `/redoc`, and `/openapi.json` are off unless `ALIS_DEBUG=1`.
- A scoped restart rule for the front-end PC's services.
- **Front-end installer:** no longer assumes one distro, keeps an existing `.venv` and requires Python 3.12 for it, leaves the units disabled until the service token exists, and can run as root for a named account, or use installed tools and the internet in place of a full kit.
- **LAN script:** `-Distro` defaults to WSL's default distro, and `-NoStoredPassword` registers the boot task when no password can be typed.
- **A stuck upload can't hold up the others:** a read where no sheet finishes for 10 minutes is stopped, its sheets are reported as unread, and the next upload runs. Discarding an upload stops its work within seconds. A low-text sheet's slower second look has its own limit, then the sheet goes to OCR.
- **"Not found" is never presented as grounded:** when retrieved passages don't answer a question, Grounded Q&A, Research, and plain chat say retrieval found nothing, cite nothing, and flag the result for review. An answer that declines part of a question keeps its answer and is flagged too.
- **Exclusion list moved to deployment config:** the repository ships only `config/ingest_exclusions.example.txt`. `INGEST_EXCLUSIONS_FILE` names a deployment's list; the redeploy validates it first and rolls back if the deployed code can't read it. With no list configured, ingest excludes nothing and says so. A configured list that's missing, or a malformed one, still stops it.
- The external-LLM airlock is off in every shipped config, takes its one endpoint from `airlock.allowlist_endpoint`, and refuses everything while that's empty.

## 0.1.0

First release: orchestrator, parser with OCR fallback, task agents, retrieval, React UI with BFF, native desktop shell,
review and sign-off backend, service authentication, read-only source enforcement, and optional web-search airlock.
