# Workflows

## Corpus query

A user asks a question, and the answer comes from the curated corpus.

1. The UI posts to `/api/jobs` with a mode, such as Grounded Q&A or Research.
2. The BFF checks the session, saves the message, and submits a job with the service token.
3. The orchestrator routes to the agent, which retrieves from the curated collection, as [Retrieval](#retrieval) describes. A passage below `rag_min_score` counts as no match, unless it holds most of the question's terms or the model picked it.
4. **No passages:** a refusal, flagged for review. **Passages:** the model answers from them alone, with sources.
5. The UI polls status, then fetches the result, and the BFF saves it to the conversation.

**Research** adds steps around this. It plans the question into smaller ones, up to six, and searches and answers each from its own passages. A summary is written from those findings alone, because given raw passages from two projects the model copied one's numbers under the other's name. Each finding appears word for word beneath the summary, with its sources. A step the corpus can't answer is listed, and the result goes to review. With no plan, it gives the direct answer, flagged.

## Retrieval

A vector search finds what a question means, but it's weak on what a question names: a project, a sheet, a code section, a number. So each search has three candidate lists, up to 50 passages each:

1. The vector search.
2. A lexical search (BM25) over passage text and file path. The index is built in memory from the collection's payloads, and changes nothing in Qdrant.
3. The vector search again, limited to the project the question names, or else to files sharing a rare term with it.

Reciprocal rank fusion merges them, and a rerank prefers passages that hold the question's rarer terms, or whose file the question names. The model is shown the part of each of the best 40 that holds the question's terms, picks up to three that answer it, and those go first. Set `rag_llm_rerank: false` to skip that step, which takes about 4 seconds. If the model can't answer, the merged order stands.

When the question names a project, passages that don't mention it in their text or file path are dropped. A term counts as a project's name when under a fifth of the passages' files hold it in their path, and most passages using it are in those files.

Every candidate is re-read from Qdrant before it's returned, so a removed document can't come back through the in-memory index.

`scripts/eval_retrieval.py` measures this against a deployment's own known-answer questions. Add `--dense` for the vector search alone, as a baseline. Those questions stay out of the repository; this tree does not publish recall percentages.

## Streaming ingestion

Drop a file, get sheets as they're read, and ask questions right away.

```mermaid
sequenceDiagram
    autonumber
    actor A as User
    participant UI as UI (XHR)
    participant B as BFF :8250
    participant O as Orchestrator :8200
    participant W as Ingest worker
    participant Q as Session collection
    participant K as Curated collection

    A->>UI: Drop report.pdf
    UI->>B: POST /api/uploads (file as the raw body)
    B->>B: Check user, type, first bytes, size
    B->>O: POST /uploads, stream, service token
    O->>O: Spool to disk with a running SHA-256
    O-->>B: 202 job id, checksum
    B->>B: Compare with its own checksum
    B-->>UI: Job id, conversation id
    O->>W: Ingest lane
    loop Each sheet, text layers first
        W->>W: Extract in a worker process, or OCR
        W->>Q: Embed and write
        UI->>B: GET /api/jobs/id/status
        B->>O: Status
        O-->>UI: Sheets read so far
    end
    A->>UI: Ask a question
    UI->>B: POST /api/jobs in the same conversation
    B->>O: Job with session_id
    O->>Q: Search
    O->>K: Search, read only, as reference
    O-->>UI: Answer, citations by scope, partial note if still reading
```

**What makes it fast.** The job id returns as soon as the last byte is on disk, with no waiting on processing. Text sheets are read in parallel by separate processes, because PyMuPDF doesn't support threads, and become searchable one at a time. OCR follows, one sheet at a time by default, because Nemotron-Parse serves one model on one GPU.

**Measured on the compute node** with the 5-sheet sample document set (4 text, 1 scanned), the OCR model already loaded: first sheet searchable in 2.5 seconds, whole set in 6.8. Through a real browser and a tunnel, the first sheet was on screen in 2 to 3.5 seconds. Answer time depends on the model being loaded. A real set of hundreds of sheets hasn't been timed yet, and OCR ran at about 18 seconds per page on large sheets during corpus ingest.

**Rules at the edge.** A 5 GiB cap, enforced mid-stream, with the BFF refusing early when `Content-Length` shows it. PDF, DWG, DXF, PNG, JPEG, and TIFF only, checked by first bytes as well as name. At least 20 GiB must stay free. Both ends compute SHA-256 and compare. A refused upload leaves nothing behind. Nothing is buffered in between: the BFF and the proxy stayed flat in memory across a 1.1 GB file.

**How the pieces move.**

- **Transport.** The browser streams the `File` by XHR, Vite's proxy and the BFF's `httpx` pass chunks through, and the orchestrator writes them to `<spool>/<session>/<upload>/<name>.part`. A 1.1 GB file ran over 7 minutes with the BFF flat at 52 MB. Node's 300-second `requestTimeout` is turned off in `vite.config.ts`, because it would otherwise cut long transfers.
- **Job.** A dedicated Redis lane (`alis:jobs:ingest`) has one consumer thread, so one file at a time competes for the GPU. A claimed job moves to an active list and survives a restart. Point ids are deterministic, so a re-run is idempotent. Progress reuses the job-status route.
- **Per sheet.** Text extraction runs in a spawned process pool (one worker per CPU, leaving two free, at most 8), which also contains a crash from a malformed file. Text sheets index first. Scanned sheets follow through OCR, one at a time by default. One bad page is reported unread and doesn't fail the set.

**Partial answers say so.** A question asked while sheets are still being read, or after a set finished with sheets unread, gets an answer that states how many sheets were readable, and it goes to review. A question sent along with an upload waits for the first readable sheet.

**Small files stream, large files go in chunks.** Up to 256 MiB, a single POST carries the whole file, and a dropped connection means sending it again. An older client can keep using that route. Above 256 MiB, the UI sends 32 MiB at a time and can pick up where it stopped.

| Step | Orchestrator route, proxied by the BFF under `/api` | What it does |
|---|---|---|
| Open | `POST /uploads/resumable` | Applies the same type, size, session, and disk rules. Returns an upload id and chunk size |
| Send | `PUT /uploads/resumable/{id}?offset=N` | Streams one chunk to its offset, checked against `X-Chunk-SHA256`. Uses the read limiter, so a large file can't trip the job-submit cap |
| Ask | `GET /uploads/resumable/{id}` | Bytes received, which is where a client resumes |
| Finish | `POST /uploads/resumable/{id}/complete` | Checks the total, computes the whole-file SHA-256 from disk, checks the type by first bytes, and queues the file through the same code as `POST /uploads`, with the same acknowledgement |
| Abandon | `DELETE /uploads/resumable/{id}` | Removes it |

- **What counts as received.** A chunk counts once it has passed its checksum, reached the disk, and been recorded in a manifest beside the `.part` file. That manifest is why a restart loses nothing. A chunk cut off partway costs only that chunk.
- **Offsets.** Only the next offset is written. A gap or an overlap gets a 409. Re-sending a chunk already received gets a 200 once it's compared with the disk, and different bytes there get a 409. A retry takes over from an older attempt that has stalled.
- **The wrong type stops early.** It's refused as soon as the first bytes arrive, so a renamed file doesn't get to send the rest.
- **Completing twice.** A complete retried after a lost answer gets the same acknowledgement, not a second job. If the queue is down, the answer is a 503, the file stays, and complete can be retried.
- **In the browser.** One slice is read at a time. A failed chunk backs off and retries, up to about 3 minutes in a row, showing "Reconnecting", and asks the server for bytes received before it continues. The upload id is kept in `localStorage`, keyed by name, size, and modified time, so selecting the same file after a reload or a dropped connection continues it. The checksum falls back to a script implementation, because `crypto.subtle` doesn't exist on plain http.
- **Ownership.** The BFF records who opened each upload and answers 404 to anyone else. The conversation is created on completion, so an abandoned upload leaves nothing in Recents.
- **Abandoned uploads.** A partial untouched for `resumable_idle_days` (3) is removed by the hourly sweep, even in a retained session. A session isn't dropped from under an upload still arriving.

**A client that goes silent.** A machine that loses power or its cable sends no close, so nothing would wake a read of its request body, and a retry can't either: the old writer only checks whether it's been replaced when its next block arrives. So both the BFF and the orchestrator give up on a body with no bytes for 300 seconds (`stream_idle_timeout_s`, `ALIS_UPLOAD_IDLE_S`) and answer 408. That's longer than the UI's own 120-second stall limit, so a live client always acts first, and the bytes it sent are discarded as with any dropped chunk.

**What's been tested, and what hasn't.** `orchestrator/scripts/test_resumable_upload.py` runs the real server and the UI's own upload logic under Node. It sends a 220 MB file through a local proxy that throttles to 6 MB/s and cuts the connection several times. Partway through, the client is killed and restarted, and another test kills the server mid-upload. The checksum matches, and the server's memory stays flat. That's a simulated link on one machine. It hasn't run on a production network, the BFF's suite uses a stand-in orchestrator, and the 5 GiB limit hasn't been reached. A browser sends each chunk's checksum but not one for the whole file, so nothing compares the server's whole-file checksum with the original on that path. Selecting a different file with the same name, size, and modified time would only be caught for chunks still to send. `frontend/app-ui/verify-flows.mjs` drives the same path in real Chrome through a tunnel to a throwaway orchestrator: a 300 MiB file, a dropped connection, a reload, and chunks hashed in script as on plain http, then a checklist run on what was uploaded.

### Sessions

A conversation with uploads is a session of the same id. Each session gets its own collection, `alis_session_<id>`.

**Isolation.** Upload code has no way to name the curated collection: the name is built from a prefix, and a collision is refused. An automated test digests every curated point before and after, including vectors. Answers search the session first, then take up to `curated_reference_k` (3) curated passages as reference, unless the request is limited to the uploaded document.

**Citations.** Session citations read `uploaded-document: report.pdf p.2 sheet A1.1`, marked `(OCR)` when that's how it was read. Curated ones read `retrieved-from-kb: ...`. The UI lists them under separate headings, and the model is told an organization record isn't a fact about the uploaded project.

**Drop and retain policy:**

| Event | What happens |
|---|---|
| Conversation deleted, or Recents cleared | Session dropped: collection, spool, manifest |
| Idle for `retain_days` (14) | Dropped by an hourly sweep, unless retained or still processing |
| `POST /sessions/{id}/retain` | Exempt from the sweep. An API call only, with no button yet |
| Any question in the session | Restarts the idle clock |

**Promoting to curated: deliberate, never automatic, and no code does it.** There's no endpoint, and that's on purpose. To add a document to the curated corpus, an administrator reviews it, places the source on the read-only drive, checks it against the exclusion manifest, and runs `ingest_corpus.py` or `ingest_blind.py` for that folder. A future promote feature should require a named reviewer and go through that same gate.

### While the heavy model is up

OCR holds while vLLM answers, and text sheets carry on. See [MODELS.md](MODELS.md).

## The shells

| Shell | What it is | Where |
|---|---|---|
| **Native app** | `src-tauri/`, a Tauri window that loads the UI from the front-end PC. It bundles no UI, so updating that PC updates everyone. It grants no filesystem, shell, or HTTP capability | Each client workstation |
| **Browser** | The same UI at `http://<front-end PC>:5174` | Any office PC |

The app's only setting is its target, resolved in order: `ALIS_TARGET`, then `target_url` in `alis-shell.conf.json` beside the app, then `http://127.0.0.1:5174`. `SET-OFFICE-ADDRESS.bat` installs that file. Changing it needs no rebuild.

## Serve scripts

| Script | Runs | Used by |
|---|---|---|
| `app-ui/serve.sh` | `vite build`, then `vite preview` on :5174, proxying `/api` to the BFF | `alis-frontend.service` |
| `app-ui/server/run.sh` | The BFF on 127.0.0.1:8250 | `alis-uiapi.service` |
| `app-ui/dev.sh` | The BFF plus the Vite dev server, with a development `admin/admin` | Local development only |
| `compute/serving/nemotron_parse/serve.py` | OCR on :8100 | `alis-parse.service`, whose unit file is on the compute node, not in this repository |
| `compute/systemd/alis-orchestrator.service` | Uvicorn on :8200 | The orchestrator |

Node's HTTP server drops any request still arriving after 300 seconds, which would cut off a large upload on a slow link, so `vite.config.ts` turns that limit off. The size cap is enforced behind it.
