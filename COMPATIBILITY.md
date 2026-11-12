# Compatibility

These are the versions ALIS has actually run on. Anything not listed here is untested, not unsupported.

## Front-end host

| Component | Version |
|---|---|
| Windows | 11 Pro 25H2, build 26200, x64 |
| WSL | 2.7.11, mirrored networking |
| Distro | Ubuntu 26.04 LTS, with systemd |
| Python | 3.12 in the BFF's `.venv`. The distro's own Python 3.14 isn't used |
| Node | 22.23 |
| uv | 0.11.32 |

**Status:** the `156b30b` package is installed on this stack, with the back end and UI from these sources installed on 2026-11-11 and the UI updated on 2026-11-12, running on the existing account database, which was migrated in place. At installation, the UI and the BFF answered health checks and the database passed its integrity check ([VALIDATION.md](VALIDATION.md)). The BFF reaches the installed compute node with its service token. **Not yet validated:** reaching the UI from a second PC on the office LAN, and a client workstation.

Ubuntu 24.04 is what the kit was first written for. The scripts handle both, but this stack is the only front-end host they've run on. The kit's Node is 26.

## Compute node

| Component | Version |
|---|---|
| Hardware | NVIDIA DGX Spark, ARM64 |
| OS | Ubuntu 24.04.4 |
| Driver | 580.159.03, CUDA 13.0 |
| Serving | Ollama 0.32 |
| Redis | 7.4.9 |

**Status:** release `156b30b` is installed here with `redeploy-orchestrator.sh`, with one orchestrator and the background runner disabled, and with the model unload endpoint (2026-11-11), the source-isolation, evidence and answer-path changes from these sources and the Qdrant open-file limit (2026-11-12) applied in place. It passed its health checks at installation, and the Redis queues and the curated collection were unchanged by it ([VALIDATION.md](VALIDATION.md)). The orchestrator, parser, agents, and retrieval ran here with real models at hardware commissioning. Hardware/model gates G1–G5 have each passed once on the installed releases ([VALIDATION.md](VALIDATION.md)). Installed chat models are not implied resident.

## Build and CI

`./build.sh` passes on GitHub's `ubuntu-latest` with Python 3.12 and Node 26. Node 22.18 or newer is required.

## Not yet run

- The native shell on a client workstation. The installer builds on Windows.
- `INSTALL-frontend.bat`, the portproxy path of the LAN script, and the client install scripts.
- Windows versions older than 11 22H2, which would use the portproxy path.
- Loading or unloading a model through the admin console against this compute node. The node API has loaded and unloaded real models.
- A queued checklist-drafting job end to end in production, and the collapsible setup panel in a signed-in browser session.
- Direct-document answers and project or revision authorization: the code is installed, but nothing routes to it or enforces it.
- A real MCP connector server, and a real external AI provider account.
