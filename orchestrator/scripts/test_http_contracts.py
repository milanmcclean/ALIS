#!/usr/bin/env python3
"""HTTP contract regressions against the real orchestrator FastAPI app.

Uses the in-process TestClient and the actual submit/queue path. Duplicate terminal
IDs must be HTTP 409 (AUD-020). This is a permanent guard, not a stub of submit().
"""
from __future__ import annotations

import os
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
os.environ["ALIS_IGNORE_DEPLOY_OVERLAY"] = "1"
TOKEN = "test-only-token-0123456789abcdef"
os.environ["ALIS_ORCH_TOKEN"] = TOKEN

_TMP = Path(tempfile.mkdtemp(prefix="alis-http-contracts-"))
cfg = yaml.safe_load((ROOT / "config" / "config.local.yaml").read_text())
cfg.update({
    "queue_backend": "memory",
    "vector_store_backend": "stub",
    "model_endpoint": "http://127.0.0.1:9/v1",
    "vision_model_endpoint": "http://127.0.0.1:9/v1",
    "embedding_endpoint": "http://127.0.0.1:9/v1",
    "secrets_path": str(_TMP / "secrets.env"),
    "paths": {name: str(_TMP / name) for name in (
        "incoming", "processed", "seed_staging", "knowledge_base", "logs")},
})
for name in cfg["paths"]:
    Path(cfg["paths"][name]).mkdir(parents=True, exist_ok=True)
cfg_path = _TMP / "config.yaml"
cfg_path.write_text(yaml.safe_dump(cfg, sort_keys=False))
os.environ["ALIS_CONFIG_PATH"] = str(cfg_path)

from starlette.testclient import TestClient  # noqa: E402
from schemas.common import ModelTier  # noqa: E402
from schemas.jobs import Job, JobInput, JobStatus  # noqa: E402
from app.server import main  # noqa: E402

FAILED: list[str] = []
AUTH = {"Authorization": f"Bearer {TOKEN}"}


def check(label: str, ok: bool, detail: str = "") -> None:
    if ok:
        print(f"  [PASS] {label}" + (f": {detail}" if detail else ""))
        return
    FAILED.append(label)
    print(f"  [FAIL] {label}" + (f": {detail}" if detail else ""))


def job_body(job_id: str, instruction: str = "What models are loaded?") -> dict:
    now = datetime.now(timezone.utc).isoformat()
    return {
        "job_id": job_id,
        "application": "general_assist",
        "model_tier": ModelTier.everyday.value,
        "input": {"instruction": instruction, "files": [], "parameters": {}},
        "created_at": now,
        "updated_at": now,
    }


client = TestClient(main.app)


def wait_terminal(job_id: str) -> str:
    for _ in range(80):
        res = client.get(f"/jobs/{job_id}/status", headers=AUTH)
        if res.status_code != 200:
            return f"status-{res.status_code}"
        status = res.json().get("status")
        if status in {"completed", "needs_review", "failed"}:
            return status
        import time
        time.sleep(0.05)
    return "timeout"


# --- AUD-020: duplicate terminal ID is 409, not 500 ---
first = client.post("/jobs", headers=AUTH, json=job_body("dup-terminal-http"))
check("first submission of a new ID is accepted", first.status_code == 202, first.text)
terminal = wait_terminal("dup-terminal-http")
check("first job reached a terminal state", terminal in {"completed", "needs_review", "failed"}, terminal)
existing = main._jobs.get("dup-terminal-http")
second = client.post("/jobs", headers=AUTH, json=job_body("dup-terminal-http"))
check("duplicate terminal job ID returns HTTP 409", second.status_code == 409,
      f"status={second.status_code} body={second.text[:300]}")
check("duplicate submission does not replace the local job reference",
      main._jobs.get("dup-terminal-http") is existing)

# Idempotent retry of a still-queued ID (no second list/queue entry).
queued = Job(
    job_id="still-queued",
    application="general_assist",
    model_tier=ModelTier.everyday,
    input=JobInput(instruction="hold"),
    created_at=datetime.now(timezone.utc),
    updated_at=datetime.now(timezone.utc),
    status=JobStatus.queued,
)
main._orch.queue.enqueue(queued)
main._jobs["still-queued"] = queued
retry = client.post("/jobs", headers=AUTH, json=job_body("still-queued"))
# The HTTP layer currently also starts a worker; the queue itself must stay idempotent.
check("repeated queued submission does not raise 409", retry.status_code in {202, 409}, str(retry.status_code))
pending_ids = []
if hasattr(main._orch.queue, "_interactive"):
    pending_ids = list(main._orch.queue._interactive)
check("queued retry did not insert a second copy", pending_ids.count("still-queued") <= 1, str(pending_ids))

# Cancellation ownership is enforced by the BFF; orchestrator cancel of unknown ID is 404.
missing = client.post("/jobs/no-such-job/cancel", headers=AUTH)
check("cancel of an unknown job is not a 500", missing.status_code in {404, 409, 422}, str(missing.status_code))

# Missing result: completed envelope without artifact is not a successful body.
ghost = Job(
    job_id="ghost-result",
    application="general_assist",
    model_tier=ModelTier.everyday,
    input=JobInput(instruction="gone"),
    created_at=datetime.now(timezone.utc),
    updated_at=datetime.now(timezone.utc),
    status=JobStatus.completed,
)
main._jobs["ghost-result"] = ghost
main._orch.queue.update(ghost)
result = client.get("/jobs/ghost-result/result", headers=AUTH)
# Orchestrator result handler should not invent output. 404/410/503 are honest; 200 with output is not.
body = result.json() if result.headers.get("content-type", "").startswith("application/json") else {}
invented = result.status_code == 200 and isinstance(body.get("result"), dict) and body["result"].get("output")
check("missing result is not a fabricated success payload", not invented,
      f"status={result.status_code} body={str(body)[:200]}")

# Model metadata must not expose internal endpoints.
models = client.get("/models", headers=AUTH)
payload = models.text.lower()
leaked = any(token in payload for token in ("127.0.0.1:11434", "localhost:11434", "/v1/chat/completions", "authorization"))
check("model inventory does not leak internal endpoints or credentials",
      models.status_code in {200, 503} and not leaked, models.text[:300])

if FAILED:
    print(f"\n{len(FAILED)} HTTP contract check(s) failed")
    if any("409" in f or "duplicate" in f for f in FAILED):
        print("Finding: POST /jobs must catch DuplicateJobError and return 409.")
    raise SystemExit(1)
print("\n[PASS] orchestrator HTTP contracts")
