"""Process-level isolated ALIS stack: Redis, Qdrant, stub model, orchestrator, BFF.

Disposable only. Never inherits Spark/Dell URLs.
"""
from __future__ import annotations

import os
import signal
import socket
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import requests

from quality.ephemeral import isolated_env, start_qdrant, start_redis, write_isolated_config
from quality.stub_inference import start_stub

REPO = Path(__file__).resolve().parents[3]
ORCH = REPO / "orchestrator"
BFF = REPO / "frontend" / "app-ui" / "server"
ORCH_PYTHON = ORCH / ".venv" / "bin" / "python"
FRONT_PYTHON = REPO / "frontend" / ".venv" / "bin" / "python"
TOKEN = "qe-dist-token-0123456789abcdef01"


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


@dataclass
class IsolatedApp:
    root: Path
    redis: object
    qdrant: object
    stub_url: str
    stub: object
    orch: subprocess.Popen
    bff: subprocess.Popen
    orch_url: str
    bff_url: str
    token: str = TOKEN
    sqlite: Optional[Path] = None

    def close(self) -> None:
        stop_tree(self.bff)
        stop_tree(self.orch)
        try:
            self.stub.shutdown()
        except Exception:
            pass
        self.redis.stop()
        self.qdrant.stop()

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.close()
        return False


def _wait_http(url: str, headers: dict | None = None, timeout_s: float = 12.0) -> None:
    deadline = time.monotonic() + timeout_s
    last = None
    while time.monotonic() < deadline:
        try:
            status = requests.get(url, headers=headers, timeout=0.4).status_code
            if status in {200, 401, 503}:
                return
            last = status
        except requests.RequestException as exc:
            last = exc
        time.sleep(0.05)
    raise RuntimeError(f"{url} did not become ready ({last})")


def start_app(*, delay_ms: int = 80) -> IsolatedApp:
    redis = start_redis()
    qdrant = None
    stub = None
    orch = None
    bff = None
    try:
        qdrant = start_qdrant()
        stub_url, stub = start_stub(delay_ms=delay_ms)
        root = Path(tempfile.mkdtemp(prefix="alis-app-"))
        sqlite = root / "uiapi.db"
        vault = root / "vault.key"
        updates = {
            "queue_backend": "redis",
            "queue_url": redis.url,
            "vector_store_backend": "qdrant",
            "vector_store_url": qdrant.url,
            "vector_store_collection": qdrant.collection,
            "rag_llm_rerank": False,
            "model_endpoint": stub_url,
            "vision_model_endpoint": stub_url,
            "embedding_endpoint": stub_url,
            "secrets_path": str(root / "secrets.env"),
            "paths": {name: str(root / name) for name in (
                "incoming", "processed", "seed_staging", "knowledge_base", "logs", "uploads")},
            "agent_modules": [],
            "service_auth": {
                "auth_fail_max": 20, "auth_fail_window_s": 60,
                "job_submit_max": 200, "job_submit_window_s": 60,
                "read_max": 2000, "read_window_s": 60,
                "health_max": 200, "health_window_s": 60,
            },
        }
        cfg_path = write_isolated_config(ORCH / "config" / "config.local.yaml", root / "config.yaml", updates)
        for name in updates["paths"]:
            Path(updates["paths"][name]).mkdir(parents=True, exist_ok=True)

        orch_port, bff_port = free_port(), free_port()
        env = isolated_env()
        env.update({
            "ALIS_CONFIG_PATH": str(cfg_path),
            "ALIS_IGNORE_DEPLOY_OVERLAY": "1",
            "ALIS_ORCH_TOKEN": TOKEN,
            "PYTHONPATH": str(ORCH),
            "ALIS_QE": "1",
        })
        orch_log = open(root / "orch.log", "w")
        orch = subprocess.Popen(
            [str(ORCH_PYTHON), "-m", "uvicorn", "app.server.main:app",
             "--host", "127.0.0.1", "--port", str(orch_port)],
            cwd=ORCH, env=env, stdout=orch_log, stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        orch_url = f"http://127.0.0.1:{orch_port}"
        _wait_http(orch_url + "/health", {"Authorization": f"Bearer {TOKEN}"})

        bff_env = isolated_env()
        bff_env.update({
            "ALIS_ORCH_URL": orch_url,
            "ALIS_ORCH_TOKEN": TOKEN,
            "ALIS_UI_DB": str(sqlite),
            "ALIS_VAULT_KEY_FILE": str(vault),
            "ALIS_INCOMING": str(root / "incoming"),
            "PYTHONPATH": f"{BFF}:{BFF.parents[1]}",
        })
        py = str(FRONT_PYTHON) if FRONT_PYTHON.exists() else str(ORCH_PYTHON)
        bff_log = open(root / "bff.log", "w")
        bff = subprocess.Popen(
            [py, "-m", "uvicorn", "main:app", "--host", "127.0.0.1", "--port", str(bff_port)],
            cwd=BFF, env=bff_env, stdout=bff_log, stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        bff_url = f"http://127.0.0.1:{bff_port}"
        _wait_http(bff_url + "/api/health")
        return IsolatedApp(
            root=root, redis=redis, qdrant=qdrant, stub_url=stub_url, stub=stub,
            orch=orch, bff=bff, orch_url=orch_url, bff_url=bff_url, sqlite=sqlite,
        )
    except Exception:
        try:
            if "root" in locals():
                for name in ("orch.log", "bff.log"):
                    path = root / name
                    if path.exists():
                        print(f"[harness] {name} tail:\n{path.read_text()[-2000:]}")
        except Exception:
            pass
        stop_tree(bff)
        stop_tree(orch)
        try:
            if stub is not None:
                stub.shutdown()
        except Exception:
            pass
        try:
            if qdrant is not None:
                qdrant.stop()
        except Exception:
            pass
        redis.stop()
        raise


def restart_orchestrator(app: IsolatedApp) -> IsolatedApp:
    stop_tree(app.orch)
    env = isolated_env()
    env.update({
        "ALIS_CONFIG_PATH": str(app.root / "config.yaml"),
        "ALIS_IGNORE_DEPLOY_OVERLAY": "1",
        "ALIS_ORCH_TOKEN": TOKEN,
        "PYTHONPATH": str(ORCH),
        "ALIS_QE": "1",
    })
    port = int(app.orch_url.rsplit(":", 1)[-1])
    app.orch = subprocess.Popen(
        [str(ORCH_PYTHON), "-m", "uvicorn", "app.server.main:app",
         "--host", "127.0.0.1", "--port", str(port)],
        cwd=ORCH, env=env, stdout=open(app.root / "orch.log", "a"), stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    _wait_http(app.orch_url + "/health", {"Authorization": f"Bearer {TOKEN}"})
    return app


def restart_bff(app: IsolatedApp) -> IsolatedApp:
    stop_tree(app.bff)
    port = int(app.bff_url.rsplit(":", 1)[-1])
    bff_env = isolated_env()
    bff_env.update({
        "ALIS_ORCH_URL": app.orch_url,
        "ALIS_ORCH_TOKEN": TOKEN,
        "ALIS_UI_DB": str(app.sqlite),
        "ALIS_VAULT_KEY_FILE": str(app.root / "vault.key"),
        "ALIS_INCOMING": str(app.root / "incoming"),
        "PYTHONPATH": f"{BFF}:{BFF.parents[1]}",
    })
    py = str(FRONT_PYTHON) if FRONT_PYTHON.exists() else str(ORCH_PYTHON)
    app.bff = subprocess.Popen(
        [py, "-m", "uvicorn", "main:app", "--host", "127.0.0.1", "--port", str(port)],
        cwd=BFF, env=bff_env, stdout=open(app.root / "bff.log", "a"), stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    _wait_http(app.bff_url + "/api/health")
    return app
