"""Disposable process-level proof of the BFF -> orchestrator job lifecycle.

AUD-022: generated configuration and SQLite live only under an isolated temporary
directory. A crash cannot leave orchestrator/config/config.e2e_test.yaml behind.

The test starts the real FastAPI orchestrator on a random loopback port and drives the
real BFF with an isolated SQLite database. Model inference is intentionally avoided by
using the deterministic system-info task. Redis and Qdrant are not contacted.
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
FORBIDDEN_ENV = (
    "ALIS_QUEUE_URL", "MCCLEAN_QUEUE_URL", "REDIS_URL", "REDIS_URI",
    "ALIS_QDRANT_URL", "MCCLEAN_QDRANT_URL", "QDRANT_URL",
    "ALIS_ORCH_URL", "MCCLEAN_ORCH_URL",
)


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def wait_ready(url: str, token: str, process: subprocess.Popen) -> None:
    headers = {"Authorization": f"Bearer {token}"}
    for _ in range(100):
        if process.poll() is not None:
            output = process.stdout.read() if process.stdout else ""
            raise AssertionError(f"orchestrator exited early: {process.returncode}: {output[-4000:]}")
        try:
            response = requests.get(url + "/capabilities", headers=headers, timeout=0.2)
            if response.status_code == 200:
                return
        except requests.RequestException:
            pass
        time.sleep(0.05)
    raise AssertionError("isolated orchestrator did not become ready")


def stop_tree(process: subprocess.Popen) -> None:
    if process.poll() is not None:
        return
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            process.kill()
        process.wait(timeout=5)


def main() -> None:
    token = "e2e-isolated-service-token-0123456789"
    port = free_port()
    leaked = ORCH / "config" / "config.e2e_test.yaml"
    if leaked.exists():
        raise AssertionError(f"stale source-tree test config present before start: {leaked}")

    with tempfile.TemporaryDirectory(prefix="alis-e2e-") as temp_name:
        temp = Path(temp_name)
        cfg_path = temp / "config.e2e_test.yaml"
        cfg = yaml.safe_load((ORCH / "config" / "config.local.yaml").read_text())
        cfg.update({
            "queue_backend": "memory",
            # No model is served here. The startup gate would hold every job waiting on one.
            "startup_ready_timeout_s": 0,
            "vector_store_backend": "stub",
            "model_endpoint": "http://127.0.0.1:9/v1",
            "vision_model_endpoint": "http://127.0.0.1:9/v1",
            "embedding_endpoint": "http://127.0.0.1:9/v1",
            "secrets_path": str(temp / "secrets.env"),
            "paths": {name: str(temp / name) for name in (
                "incoming", "processed", "seed_staging", "knowledge_base", "logs")},
        })
        cfg_path.write_text(yaml.safe_dump(cfg, sort_keys=False))
        for name in cfg["paths"]:
            Path(cfg["paths"][name]).mkdir(parents=True, exist_ok=True)

        env = os.environ.copy()
        for key in FORBIDDEN_ENV:
            env.pop(key, None)
        env.update({
            "ALIS_CONFIG_PATH": str(cfg_path),
            "ALIS_IGNORE_DEPLOY_OVERLAY": "1",
            "ALIS_ORCH_TOKEN": token,
            "PYTHONPATH": str(ORCH),
            "PYTHONDONTWRITEBYTECODE": "1",
        })
        process = subprocess.Popen(
            [str(ORCH_PYTHON), "-m", "uvicorn", "app.server.main:app",
             "--host", "127.0.0.1", "--port", str(port)],
            cwd=ORCH, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, start_new_session=True,
        )
        try:
            orch_url = f"http://127.0.0.1:{port}"
            wait_ready(orch_url, token, process)
            assert not leaked.exists(), "e2e must not write orchestrator/config/config.e2e_test.yaml"

            sys.path.insert(0, str(HERE))
            sys.path.insert(0, str(FRONTEND))
            import store  # noqa: E402

            db_path = temp / "uiapi.db"
            store.DB_PATH = db_path
            store.Store.__init__.__defaults__ = (db_path,)
            os.environ["ALIS_ORCH_URL"] = orch_url
            os.environ["ALIS_ORCH_TOKEN"] = token
            os.environ["ALIS_INCOMING"] = str(temp / "incoming")
            import main as bff  # noqa: E402
            from starlette.testclient import TestClient  # noqa: E402

            client = TestClient(bff.app)
            owner_id = bff.store.create_user("e2e-owner", "pw-Owner-123!", email="owner@example.test")
            other_id = bff.store.create_user("e2e-other", "pw-Other-123!", email="other@example.test")
            assert owner_id and other_id
            owner_login = client.post("/api/auth/login", json={"username": "e2e-owner", "password": "pw-Owner-123!"})
            other_login = client.post("/api/auth/login", json={"username": "e2e-other", "password": "pw-Other-123!"})
            assert owner_login.status_code == 200 and other_login.status_code == 200
            owner = {"Authorization": f"Bearer {owner_login.json()['token']}"}
            other = {"Authorization": f"Bearer {other_login.json()['token']}"}

            submitted = client.post("/api/jobs", headers=owner,
                                    json={"mode": "general_assist", "instruction": "What models are loaded?"})
            assert submitted.status_code == 200, submitted.text
            job_id = submitted.json()["job_id"]
            conversation_id = submitted.json()["conversation_id"]

            terminal = None
            for _ in range(100):
                status = client.get(f"/api/jobs/{job_id}/status", headers=owner)
                assert status.status_code == 200, status.text
                if status.json()["status"] in ("completed", "needs_review", "failed"):
                    terminal = status.json()["status"]
                    break
                time.sleep(0.05)
            assert terminal in ("completed", "needs_review"), terminal

            first = client.get(f"/api/jobs/{job_id}/result", headers=owner)
            second = client.get(f"/api/jobs/{job_id}/result", headers=owner)
            assert first.status_code == second.status_code == 200
            assert first.json()["status"] == second.json()["status"] == terminal
            conversation = client.get(f"/api/conversations/{conversation_id}", headers=owner)
            assert conversation.status_code == 200
            assistants = [m for m in conversation.json()["messages"] if m["role"] == "assistant"]
            assert len(assistants) == 1, assistants
            assert "models" in assistants[0]["content"].lower()

            assert client.get(f"/api/conversations/{conversation_id}", headers=other).status_code == 404
            assert client.get(f"/api/jobs/{job_id}/result", headers=other).status_code == 404
            assert client.get(f"/api/jobs/{job_id}/status", headers=other).status_code == 404
            assert client.post(f"/api/jobs/{job_id}/cancel", headers=other).status_code == 404

            cancel = client.post(f"/api/jobs/{job_id}/cancel", headers=owner)
            assert cancel.status_code == 200
            assert cancel.json()["state"] == terminal
            assert len([m for m in bff.store.list_messages(conversation_id) if m["role"] == "assistant"]) == 1
            print("[PASS] authenticated BFF -> real orchestrator -> durable conversation lifecycle")
            print("[PASS] repeated result reads are idempotent")
            print("[PASS] second-user conversation, result, status, and cancellation access is denied")
            print("[PASS] completed-job cancellation does not falsely claim interruption")
            print("[PASS] generated config stayed outside the source tree")
        finally:
            stop_tree(process)

    assert not leaked.exists(), "interrupted or finished e2e left a source-tree config file"


if __name__ == "__main__":
    main()
