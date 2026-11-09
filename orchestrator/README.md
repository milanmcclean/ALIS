# Orchestrator component

The compute-node service: job orchestration (`app/orchestrator/`), parser (`app/parser/`), agents (`app/agents/`), retrieval (`training/rag/`),
authentication (`app/auth/`), source guard (`app/security/`), and model serving config (`compute/`).

```bash
uv sync
ALIS_CONFIG=local uv run python scripts/gen_service_token.py         # refuses to overwrite an existing token
ALIS_CONFIG=local uv run uvicorn app.server.main:app --port 8200
```

The `local` config uses in-memory stubs for the queue and vector store. `spark` uses Redis, Qdrant, and the served models.
`scripts/baseline.py` is the regression guard. Add a model or backend with [docs/ADD-A-BACKEND.md](../docs/ADD-A-BACKEND.md).
