# Front-end component

React UI (`app-ui/`), BFF (`app-ui/server/`), native shell (`app-ui/src-tauri/`), and the gateway client to the orchestrator (`gateway/`).

```bash
uv sync
cd app-ui && npm ci && ./dev.sh     # BFF on :8250, UI on :5174
```

Tests run from the repository root with `./build.sh`. Deployment is in [INSTALLATION.md](../INSTALLATION.md).
