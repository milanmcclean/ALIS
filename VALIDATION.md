# Validation

What has been verified, on what, and from which source. This is a summary: raw logs and host details stay out of
the repository.

## Status

| Level | Compute node | Front-end host |
|---|---|---|
| Installed | Yes, release `db23ad0` | Yes, the accepted release package |
| Health verified | Yes, at installation | Yes, at installation |
| Automated tests | `./build.sh --qualify` passes in CI | The same run |
| Hardware and model qualified | **No.** G1–G5 have not been run | The Windows shell is not qualified |
| Production-ready | **Not claimed.** It runs under the limits in the [README](README.md#known-limitations) until G1–G5 close | The same |
| Public-facing ready | **No** | **No** |

## Production installation

Installed and accepted on 2026-11-09. These checks come from that installation's acceptance; this repository did
not re-run them.

**Compute node, release `db23ad0`:**
- Exactly one orchestrator process, healthy. The optional background queue runner is disabled.
- Redis 7.4.9 with no active claims after installation.
- The Qdrant collections are healthy, with 768-dimension cosine vectors.

**Front-end host, the accepted release package:**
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

The installed release is commit `db23ad0` of the engineering repository. This repository's history starts fresh,
so no commit here is that commit, and a package built here isn't byte-identical to the installed one. The
application code is the same:

| Area | Compared with `db23ad0` |
|---|---|
| Application code: orchestrator, parser, agents, retrieval, BFF, UI | Byte-identical, except four files whose code is identical and whose comments or docstrings differ: `frontend/app-ui/server/main.py`, `frontend/app-ui/src/lib/connectors.ts`, `frontend/app-ui/src/lib/jobs.ts`, `orchestrator/training/rag/hybrid.py` |
| UI build output | Byte-identical to the release package's `dist` and `dist-admin` files |
| Compute node redeploy script | Byte-identical |
| Front-end deployment tooling | `apply-to-existing.sh` no longer names a file this tree doesn't ship. `pack.sh` records the frontend commit from `HEAD`, and its STARTUP and ROLLBACK text is corrected. `post_install_acceptance.py` waits for readiness |
| Tests, CI, documentation | Fixtures use fictional names. Two tests no longer depend on the build host. CI installs a browser. The documentation is corrected. Internal process documents and tests tied to the engineering history aren't published |

Everything changed here after the installed release is in tooling, tests, CI and documentation. None of it changes
application behaviour, and none of it is installed.

## Hardware and model gates (G1–G5)

None has been run on the installed release. A gate is open until an accepted record is added here.

| Gate | Checks | Status |
|---|---|---|
| G1 | Qwen3 30B answers a general question through Ollama | Not yet run |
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

The Windows shell has its own procedure, which has not been run:
[HARDWARE_ACCEPTANCE.md](frontend/app-ui/src-tauri/HARDWARE_ACCEPTANCE.md) and
[WINDOWS_SHELL_ACCEPTANCE.md](frontend/app-ui/docs/WINDOWS_SHELL_ACCEPTANCE.md).
