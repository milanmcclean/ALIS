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
- **Plan review doesn't check building codes.** It applies rules to what the sheets say, and keeps only the vision model's findings it can locate and confirm. Notes from the organization's records are shown for comparison, not as requirements. Scanned sheets receive the same OCR-text and rendered-sheet vision pass, but any finding is marked only at sheet level, not at a precise spot.
- **Retrieval can't tell current from superseded revisions,** and dense numeric text can outrank prose. The revision-identity code is installed but nothing enforces it yet.
- **A ranking over a mixed set of pages may be refused.** The table engine joins every retrieved passage of the document, so when a ranking question retrieves pages other than the budget table, the safeguard flags the answer for review instead of computing it. It never computes a wrong figure, but the answer then needs a person.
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
- **Work queued by an earlier release stays queued.** The HTTP path never runs, reorders or removes it, so what to do with it is a decision for the deployment.
- **D-1 — long stall during upload ingest.** An upload whose run ends without a final state, as after an interruption of 15 seconds or more, is now requeued and read again; sheet writes are idempotent. This is tested by simulation and hasn't yet been re-run against a real stall.
- **D-3 — upload requeue loop.** While another generation holds an ingest job's key, the upload worker can requeue in a tight loop and emit a burst of errors for up to 15 seconds, then continue.
- **While Redis is down, `/health` may return an error instead of a structured unavailable state.** It does not report healthy.
- **Production jobs aren't part of the lifecycle evidence.** Crash, stall and concurrency behaviour comes from automated suites on disposable Redis.

## Security and access

- **No per-project access control** inside the curated collection.
- **Two-user data scoping is implemented and unit-tested on the BFF.** Independent multi-user security acceptance is not complete.
- **Security reviewed once, read-only.** The installed deployment was reviewed live on 2026-11-11 ([VALIDATION.md](../VALIDATION.md#security-review)): the firewall, loopback binds and file modes hold; TLS at the front-end and privilege reduction were open; session expiry has since been installed.
- **Session tokens are stored unhashed, the browser keeps its session token in `localStorage`, and external providers may be configured with plain `http://` URLs.** See [SECURITY.md](../SECURITY.md#unresolved-risks).

## Deployment and operations

- **Installed, hardware gates passed once.** The release runs in production, passed its health checks at installation, and gates G1–G5 have passed once each, on synthetic inputs; neither the office LAN path nor the Windows shell has been validated.
- **The Windows scripts are only partly run.** The LAN script's mirrored networking and boot task have run on the target, but the result hasn't been validated from a second PC. The install launcher, the portproxy path and the client scripts have never run.
- **Recovery rehearsed once, from unencrypted copies.** A local restore drill on 2026-11-11 brought the Redis, Qdrant and front-end data and the release source back in a disposable environment and started both services against them ([VALIDATION.md](../VALIDATION.md#restore-drill)); the encrypted backup set has not been exercised.
