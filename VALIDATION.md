# Validation

What has been verified, on what, and from which source. This is a summary: raw logs and host details stay out of
the repository.

## Status

| Level | Compute node | Front-end host |
|---|---|---|
| Installed | Yes: release `156b30b`, then changes from these sources applied in place on 2026-11-11 and 2026-11-12, and the release of 2026-11-14 ([below](#production-installation)) | Yes: the `156b30b` package, then the back end, Admin Console and UI from these sources, updated last on 2026-11-14 ([below](#production-installation)) |
| Health verified | Yes, at each installation, last on 2026-11-14 | Yes, at each installation, last on 2026-11-14 |
| Automated tests | `./build.sh --qualify` runs in CI on Linux, and locally on macOS. Every suite passes except two checks of the dialog suite, which fail on a defect installed since 2026-11-12 and stay failing until it is fixed ([known defects](docs/LIMITATIONS.md#known-defects)) | The same run |
| Hardware and model qualified | **G1–G5 passed** on 2026-11-10, G1 on release `73425a2` and G2–G5 on release `3923f1e`, each once, on synthetic inputs. The lower vLLM memory setting once proposed was measured on 2026-11-11 (G6) and is unsupported; 0.75 stays the only setting that serves | The Windows shell is not qualified |
| Owner acceptance | **Open** for the release of 2026-11-14: five areas passed in the owner's browser testing and eight are failed or incomplete ([owner acceptance](#owner-acceptance-2026-11-14)) | The same |
| Production-ready | **Not claimed.** The gates show each model and path works once on the node; the limits in [docs/LIMITATIONS.md](docs/LIMITATIONS.md) still apply | The same |
| Public-facing ready | **No** | **No** |

## Verification by component

| Component | Status |
|---|---|
| Orchestrator, parser, agents, retrieval | Prior hardware commissioning with real models and a real document set. Offline `./build.sh` covers parser, agents, and retrieval. Gates G1–G5 have since passed on the installed releases, each once |
| Ingestion, OCR, embedding, grounded query | Prior throwaway-copy run on the target hardware, with the curated index proven unchanged by digest. Not a current OCR-job or embedding-job pass |
| Browser to BFF to orchestrator | Prior tunnel run through the front-end host's UI and BFF: sign-in, capabilities, plan review, model switching, and the admin console. Automated BFF two-user owner-scoping exists; that is not complete multi-user security acceptance |
| Security negatives | Automated, with a real server and real HTTP where it matters |
| Compute node deployment | **Installed:** release `156b30b` with the model unload endpoint (2026-11-11), the source-isolation, evidence and answer-path changes and the maintenance and reliability changes (2026-11-12), and the release of 2026-11-14 applied in place, one orchestrator, background runner disabled. At each installation, health checks passed, the job dispatcher was serving, and the Redis queues, job records and curated collection were unchanged; G1–G5 passed on the releases before it, whose runtime it keeps ([below](#production-installation)) |
| Front-end host deployment | **Installed** on the target WSL2/Ubuntu 26.04 host, on the existing account database, which was migrated in place. At installation, the UI and the UI API answered health checks, the SQLite integrity check passed, and existing accounts and data were kept. The UI API reaches the installed compute node with its service token. Session expiry, the connector and provider back end and the corrected UI were installed on 2026-11-11, UI updates on 2026-11-12, and the back end, Admin Console and UI of the 2026-11-14 release. **Not yet validated** over the office LAN or end to end |
| Native shell | Installer builds; **not yet verified** on a client workstation |
| Windows scripts | The LAN script's mirrored networking and boot task have run on the target; the result is **not yet validated from a second PC**. The install launcher, portproxy path, and client scripts have **never yet run** |
| Web-search airlock | Pipeline tested. **Not offered in the app:** the route answers 503 unless enabled, and when enabled it still runs a placeholder provider, so the UI doesn't show it |
| Output quality | **Not yet judged by a domain reviewer** on the current model tier |
| Uploaded-document answers | **Installed and in use** (2026-11-12): an unreadable uploaded document fails closed, a document-only request gathers no organization records, list and "what isn't specified" questions see the whole document, and a missing specification gets an "examined, not specified" reply. Tested offline over the real retrievers; one real-model check per change on the compute node |
| Evidence modules | **Three enabled** in the deployment (2026-11-12): deterministic table ranking and totals, the evidence contract, and mutation-aware lexical invalidation. All are off by default in this source. Direct-document answers and project/revision authorization are installed but **not active**. Unit and integration suites; one real-model budget check on the compute node ([below](#evidence-by-feature)) |
| Model load and unload, connectors, external providers | **Mostly simulated.** Admin load/unload ran against a stub node and a simulated model server; on the compute node, the node API loaded and unloaded two real models, but not yet from the console. The MCP transport ran against disposable servers, and no deployment has one configured. Providers ran against a local mock, never a real provider account ([below](#evidence-by-feature)) |
| Job queue, cancel, crash recovery | HTTP jobs have one owner each, are reconciled, and are never re-run automatically ([job lifecycle](docs/ARCHITECTURE.md#job-lifecycle)). Tested with real processes, killed workers, Redis stalls and concurrent submissions. The queue runner's claim-generation fencing is tested separately: the previous live-claim stall duplicate (LEASE-1), upload-strand, and claim-strand cases pass. The runner remains off, as installed. All of this ran on disposable Redis; production jobs are not part of the installation evidence |
| Hardware/model gates G1–G5 | **All five passed** on 2026-11-10, each once, on synthetic inputs ([below](#hardware-and-model-gates-g1g6)): G1 a Qwen3 30B answer grounded in the index, with citations; G2 a Qwen3-VL read of a synthetic title block; G3 Nemotron-Parse OCR of a synthetic PDF through the upload path; G4 embedding a disposable corpus and searching it; G5 Nemotron 120B started on vLLM at the documented memory setting and answered once. Chat models are not implied resident; vLLM is not part of the installed application's routing, and the lower memory setting once proposed for it was measured on 2026-11-11 and refused by vLLM, so 0.75 stays the only supported setting (G6) |
| Multi-step research mode, checklist drafting through the queue | **Not recorded** here against the production models. Offline suites cover both; a queued checklist-drafting job hasn't run end to end in production |

## Evidence by feature

What each recent feature has run against. Simulated means a stub, mock or disposable stand-in, not the production
service.

| Feature | Tested against | In production |
|---|---|---|
| Session expiry, sign-out everywhere | BFF suite on disposable databases. The `last_seen` migration was rehearsed on a copy of a production-shaped database: accounts, passwords, sessions and settings were kept, and the old query still resolved | Installed on the front-end host, 2026-11-11 |
| Admin model load/unload; orchestrator `POST /models/unload` | BFF suite against a stub node; orchestrator suite against a simulated model server. On the compute node, the node API loaded and unloaded two real models (Qwen3 30B and Qwen3-VL), confirmed from the model runtime, with the weights kept | Installed on both hosts. Loading or unloading from the admin console, through the front-end host, isn't recorded |
| MCP transport and connector probe | Disposable stdio servers: environment isolation, oversized and unterminated output, process-group cleanup, cancellation | Installed with no transport configured, so the probe reports none |
| External AI providers | Simulated: a local mock provider over real HTTP, with the opt-in and the destination guard. Never a real provider account | The BFF with the opt-in and the destination guard is installed, with providers off. Since 2026-11-12 the installed UI says providers are turned off and offers no add form; since 2026-11-14 the Admin Console shows the setting read-only. The deployment hasn't turned providers on |
| Composer menu, kept dismissals, shared background, model and role labels, connectors page | UI unit tests and browser suites against the real BFF | Installed on the front-end host, 2026-11-11, under the deployment's own branding; accepted visually by the owner |
| Web search answers 503 | BFF suite | Installed on the front-end host |
| An unavailable uploaded document fails closed | Orchestrator suites over the real retrievers with a failing session store: the answer is an actionable "couldn't read the document" result flagged for review, never organization records in its place | Installed and in use, 2026-11-12 |
| Document-only requests | Orchestrator suites: an explicit "only the uploaded document" request gathers no organization records at all, and an ordinary request still gets them, attributed separately | Installed and in use, 2026-11-12. A real-model run on the compute node returned no organization passages for such a request |
| Whole-document coverage for list and "what isn't specified" questions | Orchestrator suites over the real hybrid retriever: every page reaches the model, independent of chunk order; a focused question still uses top-k | Installed and in use, 2026-11-12. A real-model run reached the quantities page that top-k had dropped |
| "Examined, not specified" answers | Orchestrator suites: the reply names the examined document, says how much of it was examined, and cites only it; a retrieval miss still gets the generic reply | Installed and in use, 2026-11-12 |
| Checklist drafting source isolation | Two conflicting synthetic projects, each with the document available, unavailable and searched empty: the deterministic check is unaffected and the narrative never substitutes other records | Installed, 2026-11-12. A queued checklist-drafting job hasn't run end to end in production |
| Deterministic table ranking and totals (`ALIS_EVIDENCE_TABLES`) | Unit suites on synthetic budgets, including two-column Low/High pages; Executor integration; safeguard suite (incomplete coverage, ambiguous columns, uncertain rows and unattributable values are refused, not computed) | **Enabled**, 2026-11-12. On the compute node, with Qwen3 30B, a fresh budget upload produced the program-computed top three with the division shown |
| Evidence contract (`ALIS_EVIDENCE_CONTRACT`) | Unit suites: claim-level checks that the model stated the computed figures; a wrong ranking is flagged for review | **Enabled**, 2026-11-12 |
| Mutation-aware lexical index (`ALIS_LEXICAL_MUTATION_AWARE`) | Unit suite: in-place replacement, delete-and-insert at the same count, and metadata changes all invalidate the index; unchanged content doesn't | **Enabled**, 2026-11-12. Measured overhead on the curated collection: about 3 ms |
| Direct-document eligibility and evidence assembly (`ALIS_EVIDENCE_DIRECT_DOCUMENT`) | Unit suites | Installed, **not active**: no answer path routes to it yet, so the flag has no effect |
| Project and revision identity (`ALIS_EVIDENCE_PROJECT_REVISION`) | Unit suites: an ambiguous revision is reported, never chosen; with no entitlement policy, access is unchanged | Installed, **not active**: nothing enforces it, and no entitlement policy exists |
| Evaluation harness | Unit suite on the synthetic question set | Installed; not a production measure |
| Checklist examples: no forced selection, start without one, per-user dismissal kept in the browser | UI unit tests | Installed on the front-end host, 2026-11-12 |
| Setup out of the way once a conversation has begun | Browser acceptance suites against the real BFF: it collapses, reopens by mouse and keyboard, and keeps the selection; UI unit tests | A collapsible panel was installed on 2026-11-12, replaced on 2026-11-14 by a setup control in the capability header |
| Dialogs fit short screens | Browser suite at 1366×768 and 1280×720 against the real BFF | Installed on the front-end host, 2026-11-11. Since 2026-11-12 the Account panel scrolls on its own, and the suite's two Account checks fail ([known defects](docs/LIMITATIONS.md#known-defects)) |
| Qdrant open-file limit (65,536) | Recreating the container and creating, writing, searching and deleting a disposable collection | Installed on the compute node, 2026-11-12 |
| Session tokens stored as digests | BFF suites on disposable databases: a stored digest presented as a token is refused, and sign-out and sign-out everywhere act on the digest | Installed on the front-end host, 2026-11-12: existing sessions ended once |
| Connector URL host check; source-access refusals without paths | BFF suites | Installed on the front-end host, 2026-11-12 |
| Bounded upload retries and quarantine | Orchestrator suites with the real worker against contended and never-released leases, across a restart | Installed on the compute node, 2026-11-12 |
| `/health` during a Redis stall | Orchestrator suite that pauses a disposable Redis | A first version was installed on 2026-11-12; the bounded version on 2026-11-14 |
| Program-computed calculations; withheld instruction text; feedback and password replies | Orchestrator suites through the real task agents, retrievers and table engine with a scripted model, and a hostile-input suite. On the compute node, from a staging copy whose code was production plus this release: 9 of 9 answer cases with Qwen3 30B | Installed on the compute node, 2026-11-14 |
| Plan Review sheet reading, coverage, discarded candidates, export | Orchestrator suites on constructed drawing sets, and 389 timed hostile-input probes. On the compute node, from the same staging copy: 4 of 4 Plan Review cases with Qwen3-VL, and a fictional scanned sheet read by Nemotron-Parse into a Plan Review that raised its seeded stair finding | Installed on the compute node, 2026-11-14 |
| Conversations keep their capability | BFF suites; browser suites against the real BFF, 68 conversation checks | Installed on both hosts, 2026-11-14 |
| Members never reach administrator data | A route-by-route matrix over every route (658 checks); redaction suites | Installed, 2026-11-14. The owner's signed-in browser check as a member confirmed it |
| Account-request archive and the database change | BFF suites; the migration proved against the store installed before it, including a rollback to that store | Installed on the front-end host, 2026-11-14: five columns added, every earlier column identical |

## Production installation

These checks come from each installation's acceptance; this repository did not re-run them.

**Both hosts, release of 2026-11-14.** Four packages, each checked against its SHA-256 on the host before it was
unpacked, in the order: the bounded `/health` (after the first version was rolled back), the BFF and Admin Console,
the orchestrator, then the UI. The orchestrator was restarted twice, once for each of its packages, and the BFF and the
UI once each; every restart passed its health check, and neither host logged an error afterwards.
- The BFF added five columns. The SQLite integrity check passed with no foreign-key violations before and after, and
  every column that existed before was identical afterwards, row for row.
- Redis held the same keys before and after apart from the orchestrator's own process marker; every job kept its
  status and no job was started. The curated Qdrant collection kept its point count, and the session collections
  were intact. The evidence flags were unchanged.
- The UI served the release build's exact bytes, through the front-end host and through HTTPS checked from the host
  itself.
- Not part of the installation: a real-model answer through the live service, and signed-in member and administrator
  checks. The real-model checks ran before installation from a staging copy whose code was production plus this
  release ([evidence by feature](#evidence-by-feature)); the owner's browser testing followed the installation.

**Both hosts, maintenance and reliability, 2026-11-12.** On the compute node, the orchestrator corrections and the
off-by-default evidence changes, then bounded upload retries and the first `/health` change; on the front-end host,
session digests (every existing session ended once), the connector host check and path-free refusals, and the UI
fixes. Each was applied only after the files on the host matched the expected baseline, with a rollback copy, and
each restart passed its health check. The curated collection, the Redis job records and the runner setting were
unchanged. The UI was replaced several times that day: two builds made on the host from source that lacked earlier UI
changes were replaced that evening by a build from the reconciled source. On the compute node, Qwen3 30B passed the agent
suites and Nemotron-Parse read a synthetic image-only title block.

**Compute node, 2026-11-12.** Four changes, each applied only after the files on the node matched the expected
baseline, each with a rollback copy, and each followed by the orchestrator's authenticated health check:
- the Qdrant container recreated with an open-file limit of 65,536 after it had refused to create collections; the
  curated collection and every session collection were kept, with the same point counts;
- the source-isolation update (unavailable documents fail closed; checklist drafting never substitutes other records);
- the evidence modules, with every flag off, then `ALIS_LEXICAL_MUTATION_AWARE`, `ALIS_EVIDENCE_TABLES` and
  `ALIS_EVIDENCE_CONTRACT` turned on one at a time in the service's environment;
- the answer-path corrections (document-wide coverage, document-only requests, "examined, not specified" replies, and
  the division shown in a computed ranking).

After the evidence modules, a real-model check with Qwen3 30B on a fresh upload of a real project budget, run in the
orchestrator process because the queue runner stays off, returned the program-computed top three with page
citations and no other project's material; the safeguard refused a total over an ambiguous multi-page parse. After
the corrections, the same kind of check reached every page for a whole-document question, gathered no organization
records for a document-only request, answered a missing specification with the examined-document reply, and
computed the ranking with its divisions. Each check used a disposable upload that was removed afterwards. The model
unload endpoint, the queues, the curated collection and the runner setting were unchanged by all four.

**Front-end host UI, 2026-11-12.** Two UI updates, each replacing only the built UI, with a rollback copy: checklist
examples (no forced selection, an explicit start without one, per-user dismissal), then the collapsible setup panel.
After each, the BFF's files and its database were byte-identical to before, sign-in still answered 401 without a
session, and the HTTPS address on the office LAN answered from the host
itself; no office client's check is recorded. The collapsible panel's behaviour in a signed-in browser
session is the owner's remaining acceptance step.

**Compute node, model unload endpoint, 2026-11-11.** Two files added `POST /models/unload` beside the existing load
endpoint; the route answered 401 without a token afterwards (404 before). The node API then loaded and unloaded
Qwen3 30B and Qwen3-VL: each load raised residency and lowered free memory, each unload cleared residency and
returned the memory, and the weights stayed installed. The queues and the curated collection were unchanged.

**Front-end host, BFF security update, 2026-11-11.** `ai_providers.py` and `main.py` from this repository replaced the
installed ones: external providers are off unless `ALIS_AI_PROVIDERS_ENABLED=1`, provider addresses are checked and
pinned, and a model policy change is audited. The deployment hasn't turned providers on.

**Front-end host, back end and UI, 2026-11-11.** The session, model, connector and provider back end was installed,
then the corrected UI later the same day. Both came from these sources (before the three corrections listed under
[source correspondence](#source-correspondence)), the UI with the deployment's own branding, and each kept a rollback copy.
- Back end: the BFF answered its health check and reached the orchestrator; the `last_seen` column was added and seeded;
  every account, conversation and earlier session present before the install was still present after it.
- UI: only the UI service was restarted. The BFF's files and its database were byte-identical before and after, and the
  served bundle matched the built one. The owner accepted the installed UI visually.
- Not part of this evidence: a model load or unload on the compute node, a real MCP server, a real provider account.

**Both hosts, release `156b30b`, installed and accepted on 2026-11-11.** It is `3923f1e` plus this repository's admission
gate, outage alerts, runner acknowledgement and G6 record; the gate runners are unchanged.
- Compute node: installed with `redeploy-orchestrator.sh`, whose verification passed, including the queue runner being off.
  Health answered with every service up; new work was admitted and readiness reported ready; the queue store reported up
  with no outages; `/ready` answered 401 without the token and 200 with it. Snapshots before and after showed only the
  expected differences: the Redis lanes, all 267 job records and every Qdrant collection, the curated one included, were
  identical.
- Front-end host: the package was applied with the deployment's UI overlay kept, and the database was unchanged. The BFF
  reached the new orchestrator. The acceptance runner passed 32 checks; 5 failed only on the stock UI's bundle names,
  which the overlay replaces by design and which the branding-aware acceptance since handles; 18 that need a member's
  sign-in were not run.
- Data backups of both hosts were taken before the install, and a rollback copy of each tree was kept.

**Compute node, release `3923f1e`, installed and accepted on 2026-11-10.** It replaced `b9d5746`, installed and accepted
earlier the same day, which had replaced `73425a2`. `b9d5746` adds the G2–G5 gate runner and its test; `3923f1e` corrects
that runner's G2 evaluator. Neither changes a runtime file. Both installations followed the procedure recorded below for
`73425a2`, with the same results:
- Installed with `redeploy-orchestrator.sh`, whose own verification passed. A backup of the previous tree was kept for
  rollback. The staged package was checked against its manifest and against a fresh archive of the commit before it was
  applied, and the dry run showed exactly the intended files.
- Exactly one orchestrator process, running the new tree. `/health` answered 200 with the service token and 401 without,
  and reported every configured service up; the dispatcher's reconciler was running with no jobs registered; the background
  runner is disabled.
- The Redis lanes, their order, every job record, the curated collection, every configuration overlay, the unit file and
  the secrets file were unchanged. Snapshots before and after each step were compared, and nothing unexpected changed.
- The front-end host was held off the orchestrator during each installation and reconnected afterwards: its BFF reached
  the new orchestrator with its service token, and the UI and the BFF's database were unchanged.
- Both gate-runner test suites pass in the installed tree.

No job was submitted to the production orchestrator by these installations or by the gates that followed: G2–G4 run
through isolated instances of the installed application against a disposable vector store, and G5 in a container of
its own. The gate records are [below](#hardware-and-model-gates-g1g6).

**Compute node, release `73425a2`, installed and accepted on 2026-11-10 and since replaced.** It replaced `3457c5b` and
adds only the G1 gate runner and its test; no runtime file changed.
- Installed with `redeploy-orchestrator.sh`, whose own verification passed. A backup of the previous release was kept
  for rollback.
- Exactly one orchestrator process, running the new tree. `/health` answered 200 with the service token and 401
  without, and reported every configured service up.
- The job dispatcher's reconciler was running, with no jobs registered. The optional background queue runner is
  disabled.
- The Redis lanes, their order, and every job record were unchanged by the installation, and so were the curated
  Qdrant collection, every configuration overlay, the unit file, and the secrets file.
- The front-end host was held off the orchestrator during the installation and reconnected afterwards: its BFF
  reached the new orchestrator with its service token, and the UI and the BFF's database were unchanged.
- The runner's unit test passes in the installed tree.

One job was submitted after this installation: the G1 gate's, recorded [below](#g1-2026-11-10-passed-direct-orchestrator-path).

**Compute node, release `3457c5b`, installed and accepted on 2026-11-09 and since replaced.** It replaced `db23ad0` and
brought in the [job lifecycle](docs/ARCHITECTURE.md#job-lifecycle).
- Installed with `redeploy-orchestrator.sh`, whose own verification passed. A backup of the previous release was kept
  for rollback.
- Exactly one orchestrator process, running the new code. `/health` answered 200 with the service token and 401
  without, and reported every configured service up.
- The job dispatcher's reconciler was running, with no jobs registered. The optional background queue runner is
  disabled.
- The Redis lanes, their order, and every job record were unchanged by the installation. Nothing was run, drained,
  acknowledged or cancelled.
- The curated Qdrant collection was unchanged, by point digest, with 768-dimension cosine vectors, and the session
  collections were intact.
- The front-end host's BFF reached the new orchestrator with its service token. The BFF's database was unchanged.

No job was submitted as part of this installation. The lifecycle's behaviour under crashes, restarts and stalls comes
from the automated suites, run on disposable Redis.

**Compute node, release `db23ad0`, installed on 2026-11-09 and since replaced:**
- Exactly one orchestrator process, healthy. The optional background queue runner is disabled.
- Redis 7.4.9 with no active claims after installation.
- The Qdrant collections are healthy, with 768-dimension cosine vectors.

**Front-end host, the release package for `db23ad0`, installed and accepted on 2026-11-09:**
- The UI and the UI API (the BFF) both answered their health checks with HTTP 200.
- The SQLite integrity check passed.
- The BFF's startup migration added `account_requests`.
- Existing users and application data were kept.

**Recovery:** the rollback baseline and the installation backups were verified.

**Found during installation:** the documented post-install acceptance could send its first request before the BFF
was listening, because systemd reports a unit active as soon as its process starts. The services then passed their
health checks, and the installation was accepted. `post_install_acceptance.py` in this repository now waits, bounded,
for both services to answer (see the [Dell staging README](frontend/deploy/dell-stage/README.md)). That change
isn't in the installed package.

**Not part of the installation evidence:**
- jobs run end to end, uploads, and model answers;
- reaching the UI from a second PC;
- the Windows shell.

## Source correspondence

On 2026-11-14, after the release was installed, every source and configuration file on both hosts was hashed and
copied, read-only, and compared with this tree. The compute node runs `156b30b`, a commit of the engineering
repository, with changes applied in place since; the front-end host runs a back end and a built UI. This repository's
history starts fresh, so no commit here is an installed commit.

| Area | Compared with what is installed |
|---|---|
| Orchestrator application code (`app/`, `training/`, `schemas/`: 118 files) | 108 are byte-identical. Seven differ only in comments and docstrings: their syntax trees match once docstrings are removed. The evaluation fixtures `app/evidence/eval/harness.py` and `synthetic.py` use a synthetic project and a neutral category name; the evaluation-harness suite covers them. `app/orchestrator/models.py` carries a correction that isn't installed: unload reports residency as unknown when it can't read the model runtime |
| BFF (17 modules) | 16 are byte-identical. `mcp_client.py` carries the bounded-read correction, which isn't installed ([SECURITY.md](SECURITY.md#unresolved-risks)) |
| UI | 59 of the 66 installed source files are byte-identical, and two differ only in a comment. The other five are the deployment's branding (its name default, logo and favicon), which aren't here. Built from this tree with that branding added, the UI is byte-identical to what the front-end host serves: the script, stylesheet, page, logo, favicon and Admin Console bundle |
| Compute configuration | The node's `config/config.*.yaml` are its own site files and stay private; the tracked ones are generic. Keys the node's files don't set take the code's defaults. The evidence flags are set in the service's environment, not in a file here |
| Tests | Not part of either runtime. The run trees hold older copies of some suites; the ones here are maintained, and they use synthetic projects, documents and figures |

Not here: the hosts' own documentation, generated serving scripts, deployment markers and rollback copies, a check of
private engineering branches, and suites that need the deployment's own checklist or check its branding.

**Installed code and repository-only corrections.** Apart from comments, docstrings, the two evaluation fixtures and
the deployment's branding, the runtime code here is the installed code, with exactly two intentional exceptions that
exist only in this repository and are not installed:

| File | Correction here | Installed behaviour |
|---|---|---|
| `frontend/app-ui/server/mcp_client.py` | An MCP server's output is read in bounded pieces, even without line breaks | Reads a whole line before checking its size. No MCP server is configured, so it never runs |
| `orchestrator/app/orchestrator/models.py` | An unload whose result can't be read back reports residency as unknown | Reports the model as not resident |

Tests, test data and documentation are not part of either runtime. Since the comparison, only tests and
documentation have changed here.

## Owner acceptance, 2026-11-14

The owner tested the installed release in a browser after the installation, on real project documents.

**Passed:**
- Numerical ranking and quantities over a real project's budget.
- Upload of a real 13-sheet drawing set: every sheet recognised, and Plan Review over it.
- Capability switching and conversation isolation.
- The multi-line composer in grounded questions.
- Account-request controls in the Admin Console, and members' isolation from administrator data.

**Failed or incomplete:**
- Checklist drafting has no message composer.
- The organization's checklist is fixed in place: it can't be selected, cleared or dismissed.
- External AI provider administration is read-only and not operational.
- Web search is not operational.
- Plan Review's report when nothing was found is a valid PDF of limited use to an architect.
- The operations view reports about 238 queued jobs, and what they are hasn't been established.
- MCP connectors haven't been qualified end to end: no tool has been called through one.
- Uploaded files can't be downloaded again (a known limitation).

## Restore drill

### 2026-11-11: local restore from the pre-G5 copies, passed

- Scope: a disposable environment on a workstation, bound to loopback only; nothing contacted production. Inputs: the
  Redis dump and append-only files, the Qdrant storage and the front-end database with its write-ahead log, all copied
  from the hosts before G5 on 2026-11-10 and verified by hash; the `3923f1e` source package; the compute node's current
  rollback archive and its unit file, fetched read-only; a placeholder service token. The real secrets file was not
  fetched or read.
- Versions: Redis 7.4.9 and Qdrant 1.13.6, the production versions; Python 3.12 from the project's lockfiles.
- Observed: Redis loaded the append-only files: 265 job records (168 completed, 97 needing review), the two historical
  lanes at 231 and 7 entries, no claims and an empty dispatch registry, as production reported before the backup. Qdrant
  served all six collections with their point counts (the curated collection at 2169 points, 768-dimensional cosine) and
  answered a search. The front-end database passed an integrity check with 18 tables at their expected row counts and no
  foreign-key violations. The source tree rebuilt from the release package plus the overlay files in the rollback archive
  hashed identically to the installed tree in every directory and file. The orchestrator started from that tree against
  the restored stores: health refused an unauthenticated request, reported the queue as production did, wrote exactly
  one key (its heartbeat) and ran no job; two restored results were readable through the API and an unknown id was
  refused. The front-end BFF started on the restored database and reached the orchestrator.
- Not covered: models and OCR were absent from the workstation, so health reported them down; the Qdrant collections
  reported a pending-optimization status after loading rather than green; the Python environments were rebuilt from the
  lockfiles, not restored; the encrypted backup set was not decrypted or tested, and this drill does not replace that.
- Decision (2026-11-11): **passed**, as a local drill from unencrypted copies.

## Security review

### 2026-11-11: live, read-only, open items recorded
- Scope: both hosts of the installed release, read-only. Listeners, firewall rules and counters, service accounts and unit
  settings, SSH policy, the modes of the token and database files, the unauthenticated API surface and seven days of access
  logs were captured. Reachability was probed from the compute node and from a workstation that is neither host, over the
  office network and over the VPN mesh. Nothing was changed on either host and no secret file was opened.
- Verified: the `:8200` firewall is live and admits only the front-end (every request in seven days came from it or from
  loopback; probes from elsewhere are dropped and logged); Redis, Qdrant, Ollama and OCR answer on loopback only; the BFF
  answers on loopback only and the UI only on the office subnet; the schema routes on `:8200` are off; the token files and
  the database are owner-only; the service token is compared in constant time and its rotation procedure is documented.
- Open: TLS is not yet terminated at the front-end, so sign-in and session tokens cross the office network in clear text
  ([SECURITY.md](SECURITY.md#unresolved-risks)); sessions don't expire; the compute node's service account still holds the broad
  sudo grant that [INSTALLATION.md](INSTALLATION.md#8-rotate-the-token-and-reduce-privilege) says to replace, and its units
  run without systemd hardening; SSH still accepts passwords on both hosts; operating-system updates are pending on both
  hosts; the web search route fails with a server error on the front-end.
- Conclusion (2026-11-11): the HTTPS terminator is the item that gates wider staff access. The rest are open hardening items.
- Since the review: session expiry and the web search route's 503 are installed on the front-end host.

## Hardware and model gates (G1–G6)

G1–G5 have passed on the installed releases, each once. A gate is open until an accepted record is added here; the
proposed lower vLLM memory setting (G6 in the engineering plan) has no record and stays unmeasured.

| Gate | Checks | Status |
|---|---|---|
| G1 | Qwen3 30B answers one question from the index through the installed orchestrator (general assist in knowledge Q&A mode), with citations | Passed on 2026-11-10 on release `73425a2`, direct orchestrator path; the front-end BFF path is unverified. Records below |
| G2 | Qwen3-VL 32B reads one synthetic sheet image through the installed application | Passed on 2026-11-10 on release `3923f1e`, after a first run on `b9d5746` failed on an evaluator defect. Records below |
| G3 | Nemotron-Parse OCR of a synthetic PDF through the installed upload path | Passed on 2026-11-10 on release `3923f1e` (and on `b9d5746`). Records below |
| G4 | Embedding a disposable evaluation corpus through the installed ingest path, never the curated collection | Passed on 2026-11-10 on release `3923f1e` (and on `b9d5746`). Records below |
| G5 | Nemotron 120B NVFP4 starts on vLLM at the documented memory utilization and answers once, after backups | Passed on 2026-11-10 on release `3923f1e`. Record below |

A gate's record states:
- the environment: hardware, driver and serving versions;
- the exact installed release, and this repository's commit;
- the procedure, with its inputs;
- the observed results, sanitized;
- the decision (passed, failed or deferred) and its date;
- the limitations and the remaining work.

### G1, 2026-11-10: passed (direct orchestrator path)

- Environment: the compute node's installed release `73425a2` (this repository's `57e9d98` carries the identical
  runner); Linux 6.17 on ARM64; Ollama serving `qwen3:30b-a3b-instruct-2507-q8_0` with every layer on the GPU;
  nothing resident before the run. The installed `3923f1e` runs the same runtime: every application directory,
  configuration file, unit file and environment of its tree hashes identically to the `73425a2` tree this run used, and
  only the gate-runner scripts differ.
- Procedure: `hardware_gate_g1.py` on the node, owner-gated, against the installed orchestrator on its loopback port.
  One question drawn from a building-code passage in the curated index, asking within what distance of a pool's or
  tub's water edge glazing counts as a hazardous location; expected token `60`, which does not occur in the question.
  The runner would have refused had the token appeared in the question, and it submitted exactly once.
- Observed: the job was accepted (HTTP 202), ran, and completed in 12.2 seconds, about seven of them the model load.
  The answer was `60 inches`, with five citations from three documents in the index, including the passage the
  question came from; the provenance names the requested model. The orchestrator's log shows one POST and one
  result read, and no error. Memory: 115.9 GiB available before, a minimum of 56.4 GiB during the run over thirteen
  samples; afterwards the chat model (59 GB with its 262144-token context) and the embedding model were resident.
- Production effect: exactly one new job record and its result. Every historical record, every lane and the curated
  collection were unchanged, and the orchestrator did not restart.
- Decision (2026-11-10): **passed**.
- Limitations: one question, one run. The question went to the orchestrator directly, with the service token, not
  through the front-end BFF as a signed-in user would send it; that path is unverified. Memory is sampled once per
  poll, so the true peak may fall between samples; `nvidia-smi` reports nothing usable on the unified-memory node. The
  evidence record stays local because it names files in the curated index.

### G1, 2026-11-09: not qualified, the criterion was invalid

- Environment: the compute node's installed release `3457c5b`; Ollama serving `qwen3:30b-a3b-instruct-2507-q8_0`
  with every layer on the GPU.
- Procedure: one `general_assist` job, submitted directly to the orchestrator, whose instruction asked the model
  to reply with a fixed token and nothing else.
- Observed: the model loaded in about five seconds and served four chat completions for the job. The application
  then refused to return an answer, as designed: plain chat answers only from retrieved passages, nothing is
  retrieved for an echo instruction, and an ungrounded answer is never invented. The job ended flagged for review
  with "0 passages retrieved". No evidence record was written by the run; the independent read-only assessment is
  kept locally.
- Decision (2026-11-10): failed on its own criterion, and the criterion was invalid. The run showed that the model
  loads and generates on the node, and nothing about retrieval or grounding. G1 stays open.
- Correction: G1 is now defined as one question the index can answer, asked in knowledge Q&A mode, passing on a
  completed answer that carries the expected token and cites a source. `orchestrator/scripts/quality/hardware_gate_g1.py`
  runs it on the node, refuses echo instructions before sending anything, submits exactly once, and writes an
  evidence record for every run.
- Limitations: no memory peak was captured, because `nvidia-smi` reports nothing usable on the unified-memory node.
  The runner samples `/proc/meminfo` and the model server's residency instead.

### G2, 2026-11-10: passed

- Environment: the compute node's installed release `3923f1e` (this repository carries the identical runner); Linux 6.17
  on ARM64; Ollama serving `qwen3-vl:32b-instruct-q8_0` with every layer on the GPU; only the embedding model resident
  before the run.
- Procedure: `hardware_gates.py g2` on the node, owner-gated. The runner starts an isolated instance of the installed
  application (in-memory queue, scratch paths, a disposable Qdrant on loopback, a throwaway token; it refuses the
  deployment's stores and port) and submits one `document_read` job on the vision tier for a rasterized single-sheet PDF
  with no text layer, whose title block says sheet A101, revision 4. Pass: both values in the structured output, with
  provenance method `vision`.
- Observed: the job was accepted, ran and ended `needs_review` in 68 seconds; a vision-read page is flagged for review by
  design. The title block came back with sheet number A101, revision 4, and the planted project name, address, date,
  designer and sheet title, every one read by vision at confidence 0.75; one sheet parsed, one via vision. Memory:
  113.3 GiB available before, a minimum of 12.9 GiB during the run over 34 samples, because the 32B model at its default
  262144-token context takes about 104 GB while resident. The instance was stopped and nothing was left listening.
- Production effect: none. No job record, lane, collection or configuration changed, and the orchestrator did not
  restart.
- Decision (2026-11-10): **passed**.
- Limitations: one sheet, one run. Memory is sampled once per poll. The vision model's residency leaves about 13 GiB
  for everything else on the node while it is loaded.

### G2, 2026-11-10, first run: failed on an evaluator defect

- Environment: the installed release `b9d5746`, otherwise as above.
- Observed: the model read the same sheet correctly, sheet A101 and revision 4 by vision in 72 seconds, but the runner
  failed the run. It looked for each value's extraction method at the top level of the value, where a serialized
  provenanced value carries it under `provenance`. The unit test's fixture had the same wrong shape, so the test passed.
- Decision (2026-11-10): failed on its own reading of a correct criterion. Corrected in `3923f1e`: the evaluator reads
  `provenance.method`, the test fixture is built from the application's schema classes so it cannot drift from the
  shape the application returns, and a flat value is a named failure. G2 was then re-run on the installed `3923f1e`,
  above.

### G3, 2026-11-10: passed

- Environment: the installed release `3923f1e`; the node's Nemotron-Parse service; the vision model from G2 still
  resident under its keep-alive, so about 13 GiB were available.
- Procedure: `hardware_gates.py g3`: an isolated instance as for G2 with `vision_backend: nemotron_parse`; one upload of
  a rasterized single-sheet PDF whose title block says sheet A201 and whose body says "ROOF AREA 6,100 SF". The OCR guard
  requires nothing to answer on the heavy endpoint, and the runner refuses to start while something does. Pass: the
  sheet row reads `ocr`, is indexed, carries the sheet number, and the planted text is in the session collection.
- Observed: the upload ended `needs_review` in 13 seconds; an OCR-read upload is flagged by design. One row: page 1,
  sheet A201, "ROOF PLAN", 309 characters, one chunk, indexed, method `ocr`. The session collection on the disposable
  store held one point whose text carries the planted line. Memory minimum 12.6 GiB during the run, with the vision
  model resident. On `b9d5746`, earlier the same day, the same procedure passed in 15 seconds.
- Production effect: none.
- Decision (2026-11-10): **passed**.
- Limitations: one page, one run; the page is a clean synthetic render, not a scanned drawing.

### G4, 2026-11-10: passed

- Environment: the installed release `3923f1e`; Ollama serving `nomic-embed-text` (768 dimensions); nothing resident
  before the run.
- Procedure: `hardware_gates.py g4`: the installed tree's embedder on the documented sentence pairs; ingestion of three
  fixture documents into a disposable collection on a loopback Qdrant through the application's ingest path; one
  search; the curated collection's point count read before and after. The runner refuses any store that holds a curated
  collection.
- Observed: 768-dimensional vectors; cosine 0.875 for the on-topic pair and 0.537 for the off-topic pair, against the
  retrieval floor of 0.55; three points upserted, and the search ranked the paraphrase first. The curated collection held
  2169 points before and after; the disposable collection was deleted. 4.7 seconds. On `b9d5746`: 2.7 seconds, the same
  cosines.
- Production effect: none.
- Decision (2026-11-10): **passed**.
- Limitations: two sentence pairs; a disposable store, not the curated index.

### G5, 2026-11-10: passed

- Environment: the installed release `3923f1e`; the node's local copy of the `vllm/vllm-openai:v0.20.0` image and of the
  Nemotron 3 Super 120B NVFP4 weights (17 shards, 74.8 GiB); Ollama empty before the run, so the 120B model shared the
  node with no other model. Taken after fresh backups of the Redis data directory, the Qdrant storage and the front-end
  host's database, all verified by hash, with the front-end host held off.
- Procedure: `hardware_gates.py g5`, owner-gated. The runner refuses to start if port 8000 is in use, if any Ollama model
  is resident, if less than 100 GiB is available, or if the image, the weights snapshot or the reasoning-parser plugin is
  missing; it never pulls anything. It then runs the documented serving recipe unchanged, at the documented GPU memory
  utilization of 0.75, with the host port bound to loopback only; waits for the model list; sends one chat completion at
  temperature 0 asking for 17 × 23 as a number; and stops and removes the container whatever the outcome. Pass: the
  served name is listed, the completion returns HTTP 200 with generated tokens, and the answer carries `391` in the
  message content, not only in the separated reasoning.
- Observed: the model list answered after 729 seconds of loading and named the served model with a 131072-token context.
  The completion returned in 26.5 seconds: 33 prompt tokens, 47 completion tokens, finish reason `stop`; the content was
  `391`, with the working ("17*23 = 391") separated into the reasoning field by the parser. Memory: 115.3 GiB available
  before, a minimum of 20.2 GiB during the run over 365 samples, 115.5 GiB after teardown. The container was stopped and
  removed, nothing was left listening on port 8000, and the node's containers were as before.
- Production effect: none. The orchestrator did not restart; no record, lane or collection changed.
- Decision (2026-11-10): **passed**.
- Limitations: one question, one run, at utilization 0.75 only; the lower setting proposed in the engineering plan was
  measured separately the next day ([G6](#g6-2026-11-11-measured-unsupported)). The model is not part of the installed
  application's routing. Loading takes about twelve minutes from the node's disk.

### G6, 2026-11-11: measured, unsupported

- Question: whether the Nemotron 120B NVFP4 model serves on vLLM at `--gpu-memory-utilization 0.55`, the setting the
  model manifest proposed as a qualification starting point, beside the node's other services; and, if it does, what
  memory, residency, latency and rollback look like. The supported 0.75 configuration was not touched.
- Environment: the installed release `3923f1e`; the same local image (`vllm/vllm-openai:v0.20.0`) and weights as G5;
  Ollama empty before the run; the orchestrator, OCR and Ollama units up with no job in flight; 115.5 GiB of the node's
  121.7 GiB available.
- Procedure: a standalone measurement runner that reuses the G5 container command with exactly one argument changed
  (`0.75` to `0.55`, confirmed by diffing the two argument lists), the host port bound to loopback, and the G5 refusals
  plus three more: a claim or execution key in the queue, an orchestrator that does not refuse an unauthenticated
  request, and a utilization equal to the supported one. It sampled memory every two seconds and, every ten, the queue
  keys, the three units' process ids and restart counts, and the resident Ollama models, and would have stopped on less
  than 6 GiB available, any queue activity, any unit restart, or a model loading that it had not loaded. Had the model
  served, it would have sent one completion and then loaded the everyday model beside it to measure coexistence. It
  always stops and removes the container. The runner was proven against fakes first, including every refusal and stop
  condition.
- Observed: vLLM loaded the weights (75.0 GiB, 571 s) and refused to start: `Available KV cache memory: -11.85 GiB`,
  then `ValueError: No available memory for the cache blocks`. The container exited after 675 s without serving a model
  list or a completion. The arithmetic agrees: 0.55 of 121.7 GiB is 66.9 GiB, less than the weights alone, where 0.75
  (91.3 GiB) left 12.9 GiB of KV cache at G5. Memory: a minimum of 27.3 GiB available during loading over 328 samples,
  115.6 GiB after teardown. No queue key appeared, no unit restarted, Ollama stayed empty, the Redis key count was
  unchanged, and the orchestrator answered 401 throughout. The container was stopped and removed and nothing was left on
  the port. The runner's own rollback summary nevertheless read `clean: false`: its container-gone check compared the
  inspect error case-sensitively ("No such" against docker's "no such object"). Its teardown record and an independent
  check of the node after the run both show the container gone; the tooling defect is recorded and does not change the
  result.
- Production effect: none. No service restarted, no record, lane or collection changed, and the node's memory returned
  to where it was.
- Decision (2026-11-11): **unsupported**. 0.55 cannot hold the model's weights, so it is withdrawn from the manifest and
  the serving generator's check; 0.75, the setting G5 passed at, stays the supported configuration. Coexistence with the
  everyday model, latency and KV-cache behaviour at 0.55 could not be measured because nothing served.
- Limitations: one run. Settings between 0.55 and 0.75 were not tried, and coexistence at 0.75 is still unmeasured.

The Windows shell has its own procedure, which has not been run:
[HARDWARE_ACCEPTANCE.md](frontend/app-ui/src-tauri/HARDWARE_ACCEPTANCE.md) and
[WINDOWS_SHELL_ACCEPTANCE.md](frontend/app-ui/docs/WINDOWS_SHELL_ACCEPTANCE.md).
