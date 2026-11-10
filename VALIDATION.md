# Validation

What has been verified, on what, and from which source. This is a summary: raw logs and host details stay out of
the repository.

## Status

| Level | Compute node | Front-end host |
|---|---|---|
| Installed | Yes, release `73425a2` | Yes, the release package for `db23ad0` |
| Health verified | Yes, at installation | Yes, at installation, and again when the compute release changed |
| Automated tests | `./build.sh --qualify` passes in CI | The same run |
| Hardware and model qualified | **Partly.** G1 passed on 2026-11-10 on release `73425a2`; G2–G5 have not been run | The Windows shell is not qualified |
| Production-ready | **Not claimed.** It runs under the limits in the [README](README.md#known-limitations) until G2–G5 close | The same |
| Public-facing ready | **No** | **No** |

## Production installation

These checks come from each installation's acceptance; this repository did not re-run them.

**Compute node, release `73425a2`, installed and accepted on 2026-11-10.** It replaced `3457c5b` and adds only the G1 gate
runner and its test; no runtime file changed.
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

One job was submitted after this installation: the G1 gate's, recorded [below](#g1-2026-11-10-passed).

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

The installed releases are commits of the engineering repository: `73425a2` on the compute node, and `db23ad0` for the
front-end host's package. `73425a2` changes only orchestrator code, tests and the G1 runner relative to `db23ad0`, so both
hosts run the application code below. This repository's history starts fresh, so no commit here is either commit, and a package
built here isn't byte-identical to an installed one.

| Area | Compared with the installed releases |
|---|---|
| Application code: orchestrator, parser, agents, retrieval, BFF, UI | Byte-identical, except four files whose code is identical and whose comments or docstrings differ: `frontend/app-ui/server/main.py`, `frontend/app-ui/src/lib/connectors.ts`, `frontend/app-ui/src/lib/jobs.ts`, `orchestrator/training/rag/hybrid.py` |
| UI build output | Byte-identical to the front-end package's `dist` and `dist-admin` files |
| Compute node redeploy script | Byte-identical |
| G1 gate runner and its test | Byte-identical to the files installed with `73425a2` |
| Front-end deployment tooling | `apply-to-existing.sh` no longer names a file this tree doesn't ship. `pack.sh` records the frontend commit from `HEAD`, and its STARTUP and ROLLBACK text is corrected. `post_install_acceptance.py` waits for readiness |
| Tests, CI, documentation | Fixtures use fictional names. Two tests no longer depend on the build host. In the job lifecycle test, two checks are timed from the job's submission rather than from process start, which made them fail on slower hosts, and one comment is reworded. CI installs a browser. The documentation is corrected. Internal process documents, release-packaging tooling, and tests tied to the engineering history aren't published |

Everything changed here beyond the installed releases is in tooling, tests, CI and documentation. None of it changes
application behaviour, and none of it is installed.

## Hardware and model gates (G1–G5)

G1 has passed on the installed release; G2–G5 are open. A gate is open until an accepted record is added here.

| Gate | Checks | Status |
|---|---|---|
| G1 | Qwen3 30B answers one question from the index through the installed orchestrator (general assist in knowledge Q&A mode), with citations | Passed on 2026-11-10 on release `73425a2`. Records below |
| G2 | Qwen3-VL 32B reads one sheet image | Not yet run |
| G3 | Nemotron-Parse OCR of a synthetic PDF | Not yet run |
| G4 | Embedding a disposable evaluation corpus, never the curated collection | Not yet run |
| G5 | Nemotron 120B NVFP4 starts on vLLM at the documented memory utilization, after backups | Not yet run |

A gate's record states:
- the environment: hardware, driver and serving versions;
- the exact installed release, and this repository's commit;
- the procedure, with its inputs;
- the observed results, sanitized;
- the decision (passed, failed or deferred) and its date;
- the limitations and the remaining work.

### G1, 2026-11-10: passed

- Environment: the compute node's installed release `73425a2` (this repository's `57e9d98` carries the identical
  runner); Linux 6.17 on ARM64; Ollama serving `qwen3:30b-a3b-instruct-2507-q8_0` with every layer on the GPU;
  nothing resident before the run.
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
- Limitations: one question, one run. Memory is sampled once per poll, so the true peak may fall between samples;
  `nvidia-smi` reports nothing usable on the unified-memory node. The evidence record stays local because it names
  files in the curated index.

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

The Windows shell has its own procedure, which has not been run:
[HARDWARE_ACCEPTANCE.md](frontend/app-ui/src-tauri/HARDWARE_ACCEPTANCE.md) and
[WINDOWS_SHELL_ACCEPTANCE.md](frontend/app-ui/docs/WINDOWS_SHELL_ACCEPTANCE.md).
