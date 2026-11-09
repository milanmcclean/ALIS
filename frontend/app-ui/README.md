# Web UI

React, Vite, and TypeScript, talking to a FastAPI BFF (`server/`) over relative `/api`.

```bash
npm ci
./dev.sh              # BFF on :8250 and Vite on :5174, with a development admin/admin account
npm run build         # production bundle in dist/
```

The orchestrator should be running on :8200, with `ALIS_ORCH_TOKEN` set for the BFF. The `verify-*.mjs` scripts drive the running UI in a headless browser.

`src-tauri/` is the native desktop shell. See its README.
