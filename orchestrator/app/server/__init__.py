"""Thin FastAPI server wrapping the Spark orchestrator.

Exposes: POST /jobs, GET /jobs/{id}/status, GET /jobs/{id}/result, GET /health.
The gateway's RemoteOrchestratorClient speaks this contract.
Run: uvicorn app.server.main:app --port 8200
"""
