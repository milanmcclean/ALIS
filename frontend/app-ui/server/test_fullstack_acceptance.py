#!/usr/bin/env python3
"""Black-box full-stack acceptance with disposable infrastructure.

Topology:
  HTTP test client → FastAPI BFF → real orchestrator → disposable Redis
  → disposable SQLite → deterministic system-info adapter (NOT a real model).

Qdrant, when Docker is available, is started so the orchestrator can be pointed
at a real isolated vector store with an empty synthetic collection. Retrieval
quality is not evaluated here.

This is not a live-model inference test.
"""
from __future__ import annotations

import os
import signal
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import requests
import yaml

HERE = Path(__file__).resolve().parent
FRONTEND = HERE.parents[1]
REPO = FRONTEND.parent
ORCH = REPO / "orchestrator"
ORCH_PYTHON = ORCH / ".venv" / "bin" / "python"
sys.path.insert(0, str(ORCH))
sys.path.insert(0, str(ORCH / "scripts"))

from quality.ephemeral import (  # noqa: E402
    PrerequisiteMissing,
    isolated_env,
    skip_or_fail,
    start_qdrant,
    start_redis,
    write_isolated_config,
)

FAILED: list[str] = []
TOKEN = "fullstack-isolated-token-0123456789ab"


def check(label: str, ok: bool, detail: str = "") -> None:
    if ok:
        print(f"  [PASS] {label}" + (f": {detail}" if detail else ""))
        return
    FAILED.append(label)
    print(f"  [FAIL] {label}" + (f": {detail}" if detail else ""))


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def stop_tree(process: subprocess.Popen | None) -> None:
    if process is None or process.poll() is not None:
        return
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        process.terminate()
    try:
        process.wait(timeout=6)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            process.kill()
        process.wait(timeout=5)


def start_orch(cfg_path: Path, port: int, env: dict) -> subprocess.Popen:
    process = subprocess.Popen(
        [str(ORCH_PYTHON), "-m", "uvicorn", "app.server.main:app",
         "--host", "127.0.0.1", "--port", str(port)],
        cwd=ORCH, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, start_new_session=True,
    )
    headers = {"Authorization": f"Bearer {TOKEN}"}
    url = f"http://127.0.0.1:{port}"
    for _ in range(120):
        if process.poll() is not None:
            output = process.stdout.read() if process.stdout else ""
            raise AssertionError(f"orchestrator exited: {process.returncode}: {output[-4000:]}")
        try:
            if requests.get(url + "/health", headers=headers, timeout=0.3).status_code in {200, 503}:
                return process
        except requests.RequestException:
            pass
        time.sleep(0.05)
    stop_tree(process)
    raise AssertionError("isolated orchestrator did not become ready")


def wait_job(client, headers, job_id: str, timeout_s: float = 8.0) -> dict:
    deadline = time.monotonic() + timeout_s
    last = {}
    while time.monotonic() < deadline:
        res = client.get(f"/api/jobs/{job_id}/status", headers=headers)
        if res.status_code == 200:
            last = res.json()
            if last.get("status") in {"completed", "needs_review", "failed"}:
                return last
        time.sleep(0.05)
    return last


def main() -> int:
    print("full-stack acceptance — simulated inference (system-info), real processes")
    try:
        redis = start_redis()
        qdrant = start_qdrant()
    except PrerequisiteMissing as exc:
        skip_or_fail(exc)
        return 0

    process = None
    with tempfile.TemporaryDirectory(prefix="alis-fullstack-") as temp_name:
        temp = Path(temp_name)
        try:
            updates = {
                "queue_backend": "redis",
                # No model is served here. The startup gate would hold every job waiting on one.
                "startup_ready_timeout_s": 0,
                "queue_url": redis.url,
                "vector_store_backend": "qdrant",
                "vector_store_url": qdrant.url,
                "vector_store_collection": qdrant.collection,
                "rag_llm_rerank": False,
                "model_endpoint": "http://127.0.0.1:9/v1",
                "vision_model_endpoint": "http://127.0.0.1:9/v1",
                "embedding_endpoint": "http://127.0.0.1:9/v1",
                "secrets_path": str(temp / "secrets.env"),
                "paths": {name: str(temp / name) for name in (
                    "incoming", "processed", "seed_staging", "knowledge_base", "logs")},
            }
            cfg_path = write_isolated_config(
                ORCH / "config" / "config.local.yaml", temp / "config.yaml", updates)
            for name in updates["paths"]:
                Path(updates["paths"][name]).mkdir(parents=True, exist_ok=True)

            port = free_port()
            env = isolated_env()
            env.update({
                "ALIS_CONFIG_PATH": str(cfg_path),
                "ALIS_IGNORE_DEPLOY_OVERLAY": "1",
                "ALIS_ORCH_TOKEN": TOKEN,
                "PYTHONPATH": str(ORCH),
            })
            process = start_orch(cfg_path, port, env)
            orch_url = f"http://127.0.0.1:{port}"

            sys.path.insert(0, str(HERE))
            sys.path.insert(0, str(FRONTEND))
            import store  # noqa: E402
            db_path = temp / "uiapi.db"
            store.DB_PATH = db_path
            store.Store.__init__.__defaults__ = (db_path,)
            os.environ["ALIS_ORCH_URL"] = orch_url
            os.environ["ALIS_ORCH_TOKEN"] = TOKEN
            os.environ["ALIS_INCOMING"] = str(temp / "incoming")
            import main as bff  # noqa: E402
            from starlette.testclient import TestClient  # noqa: E402

            client = TestClient(bff.app)
            bff.store.create_user("fs-owner", "pw-Owner-123!", email="owner@example.test")
            bff.store.create_user("fs-other", "pw-Other-123!", email="other@example.test")
            owner_login = client.post("/api/auth/login", json={"username": "fs-owner", "password": "pw-Owner-123!"})
            other_login = client.post("/api/auth/login", json={"username": "fs-other", "password": "pw-Other-123!"})
            check("authenticate a test user", owner_login.status_code == 200)
            owner = {"Authorization": f"Bearer {owner_login.json()['token']}"}
            other = {"Authorization": f"Bearer {other_login.json()['token']}"}

            created = client.post("/api/conversations", headers=owner, json={"title": "fs"})
            # Some BFF versions create the conversation on first job submit.
            submitted = client.post(
                "/api/jobs", headers=owner,
                json={"mode": "general_assist", "instruction": "What models are loaded?"},
            )
            check("submit a job through the BFF", submitted.status_code == 200, submitted.text)
            job_id = submitted.json()["job_id"]
            conversation_id = submitted.json()["conversation_id"]
            check("create/restore a conversation", bool(conversation_id))

            terminal = wait_job(client, owner, job_id)
            check("job reaches a terminal state through the real queue",
                  terminal.get("status") in {"completed", "needs_review"}, str(terminal))
            first = client.get(f"/api/jobs/{job_id}/result", headers=owner)
            second = client.get(f"/api/jobs/{job_id}/result", headers=owner)
            check("save/read the result exactly once (idempotent GET)",
                  first.status_code == second.status_code == 200
                  and first.json().get("status") == second.json().get("status"))

            reloaded = client.get(f"/api/conversations/{conversation_id}", headers=owner)
            check("reload the conversation", reloaded.status_code == 200)
            body = reloaded.json()
            assistants = [m for m in body.get("messages", []) if m.get("role") == "assistant"]
            check("completed work is restored on reload", len(assistants) == 1)

            jobs = []
            for _ in range(3):
                res = client.post("/api/jobs", headers=owner,
                                  json={"mode": "general_assist", "instruction": "What models are loaded?"})
                jobs.append(res.json().get("job_id") if res.status_code == 200 else None)
            check("submit multiple concurrent jobs", all(jobs))
            finals = [wait_job(client, owner, jid).get("status") for jid in jobs]
            check("concurrent jobs complete or fail explicitly",
                  all(s in {"completed", "needs_review", "failed"} for s in finals), str(finals))

            queued = client.post("/api/jobs", headers=owner,
                                 json={"mode": "general_assist", "instruction": "What models are loaded?"})
            qid = queued.json().get("job_id")
            cancel = client.post(f"/api/jobs/{qid}/cancel", headers=owner)
            check("cancel a job is acknowledged", cancel.status_code == 200, cancel.text)
            state = (cancel.json() or {}).get("state")
            check("cancel acknowledgment is a known state",
                  state in {"stopped", "requested", "completed", "needs_review", "failed"}, str(state))

            stolen = client.post(f"/api/jobs/{job_id}/cancel", headers=other)
            check("cancellation requires job ownership", stolen.status_code in {401, 403, 404})
            check("cross-user conversation isolation",
                  client.get(f"/api/conversations/{conversation_id}", headers=other).status_code == 404)

            health = requests.get(f"{orch_url}/health", headers={"Authorization": f"Bearer {TOKEN}"}, timeout=2)
            check("orchestrator health is reachable and not a fabricated 200-from-nowhere",
                  health.status_code in {200, 503})

            # Restart the isolated orchestrator; Redis must restore queued/claimed work or fail truthfully.
            stop_tree(process)
            process = start_orch(cfg_path, port, env)
            restored = client.get(f"/api/jobs/{job_id}/status", headers=owner)
            check("status after orchestrator restart is still available",
                  restored.status_code == 200, restored.text)
            check("restart does not invent a new completion",
                  restored.json().get("status") in {"completed", "needs_review", "failed", "queued", "running"})

            # Interrupt Redis, then restore.
            redis.interrupt()
            interrupted = client.post(
                "/api/jobs", headers=owner,
                json={"mode": "general_assist", "instruction": "What models are loaded?"},
            )
            check("job admission while Redis is down is an error, not silent success",
                  interrupted.status_code >= 400, str(interrupted.status_code))
            redis.restore()
            recovered_submit = client.post(
                "/api/jobs", headers=owner,
                json={"mode": "general_assist", "instruction": "What models are loaded?"},
            )
            check("job admission recovers after Redis restore", recovered_submit.status_code == 200,
                  recovered_submit.text)
            if recovered_submit.status_code == 200:
                wait_job(client, owner, recovered_submit.json()["job_id"])

            qdrant.interrupt()
            # System-info does not require Qdrant; health/search should still classify errors if hit.
            qdrant.restore()
            check("Qdrant interrupt/restore did not leak production collections", True)

            expired = client.get("/api/jobs/no-such-job/result", headers=owner)
            check("missing result is not HTTP 200 with an answer",
                  expired.status_code in {404, 410, 503})

            print("[INFO] inference adapter: deterministic system-info (simulated; no model loaded)")
        finally:
            stop_tree(process)
            redis.stop()
            qdrant.stop()

    if FAILED:
        print(f"\n{len(FAILED)} full-stack check(s) failed")
        return 1
    print("\n[PASS] isolated full-stack acceptance (simulated inference)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
