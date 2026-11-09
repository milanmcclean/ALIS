#!/usr/bin/env python3
"""Disposable proof of post_install_acceptance.py against a packed tree.

Starts a stub orchestrator, the packed BFF, and office_http. Not production.
"""
from __future__ import annotations

import hashlib
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

HERE = Path(__file__).resolve().parent
FRONTEND_ROOT = HERE.parents[1]
REPO = FRONTEND_ROOT.parent

JOBS: dict[str, dict] = {}


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def wait_port(port: int, timeout: float = 20.0) -> None:
    until = time.time() + timeout
    while time.time() < until:
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            return
        except OSError:
            time.sleep(0.05)
    raise SystemExit(f"FAIL: port {port} did not open")


def make_job(job_id: str, instruction: str, application: str) -> dict:
    progress = {
        "stage": "research",
        "note": "Comparing past work.",
        "events": [{"stage": "routing", "note": "Selecting the task and model."},
                   {"stage": "research", "note": "Comparing past work."}],
        "steps": [{"label": "plan", "state": "done"}, {"label": "search", "state": "running"}],
    }
    if "HOLD" in instruction:
        status, output, review = "running", None, False
        body_progress = progress
    elif "PLAN_REVIEW" in instruction:
        status, review = "needs_review", True
        output = {"summary": "2 possible issue(s) on 40 sheet(s).", "findings": []}
        body_progress = progress
    else:
        status, review = "completed", False
        output = {"answer": "Sheet A1 shows a 25-foot riser run.", "echo": instruction, "application": application}
        body_progress = progress
    return {
        "status_body": {
            "job_id": job_id,
            "status": status,
            "requires_human_review": review,
            "progress": body_progress,
        },
        "result_body": {
            "job_id": job_id,
            "status": status,
            "requires_human_review": review,
            "result": {"output": output, "detail": None, "log": []},
        },
    }


class StubOrch(BaseHTTPRequestHandler):
    def log_message(self, *_args) -> None:
        return

    def _json(self, code: int, payload: object) -> None:
        raw = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _read(self) -> bytes:
        length = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(length) if length else b""

    def do_GET(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        if path == "/health":
            return self._json(200, {"status": "ok", "queue": {"pending": 0, "statuses": {
                "queued": 0, "running": 1, "completed": 0, "failed": 0, "needs_review": 0}}})
        if path == "/capabilities":
            return self._json(200, {"modes": []})
        if path == "/checklists":
            return self._json(200, {"checklists": [], "errors": []})
        if path == "/models":
            return self._json(200, {
                "default": "stub-7b",
                "models": [{
                    "name": "stub-7b", "parameters": "7B", "size_gb": 4, "loaded": True,
                    "fits_now": True, "fits_ever": True, "vision": False,
                }],
                "routing": {"everyday": {
                    "model": "stub-7b", "state": "ready", "resident": True,
                    "available": True, "installed": True, "service": "ollama",
                }},
            })
        parts = path.strip("/").split("/")
        if len(parts) == 3 and parts[0] == "jobs":
            job = JOBS.get(parts[1])
            if not job:
                return self._json(404, {"detail": "not found"})
            if parts[2] == "status":
                return self._json(200, job["status_body"])
            if parts[2] == "result":
                return self._json(200, job["result_body"])
        self._json(404, {"detail": "not found"})

    def do_POST(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path
        raw = self._read()
        if path == "/jobs":
            body = json.loads(raw.decode() or "{}")
            job_id = body.get("job_id") or f"job-{uuid.uuid4().hex[:10]}"
            instruction = ((body.get("input") or {}).get("instruction") or "")
            application = body.get("application") or ""
            JOBS[job_id] = make_job(job_id, instruction, application)
            return self._json(200, {"job_id": job_id})
        if path == "/uploads":
            qs = parse_qs(parsed.query)
            filename = (qs.get("filename") or ["upload.bin"])[0]
            job_id = f"job-{uuid.uuid4().hex[:10]}"
            upload_id = f"up-{uuid.uuid4().hex[:10]}"
            JOBS[job_id] = make_job(job_id, filename, "document_read")
            JOBS[job_id]["status_body"]["status"] = "completed"
            JOBS[job_id]["result_body"]["status"] = "completed"
            return self._json(202, {
                "job_id": job_id, "upload_id": upload_id, "filename": filename,
                "size": len(raw), "sha256": hashlib.sha256(raw).hexdigest(),
                "session_id": (qs.get("session_id") or [""])[0],
            })
        parts = path.strip("/").split("/")
        if len(parts) == 3 and parts[0] == "jobs" and parts[2] == "cancel":
            job = JOBS.get(parts[1])
            if not job:
                return self._json(404, {"detail": "not found"})
            job["status_body"]["status"] = "failed"
            job["result_body"]["status"] = "failed"
            return self._json(200, {"job_id": parts[1], "state": "stopped"})
        self._json(404, {"detail": "not found"})


def start_stub() -> tuple[ThreadingHTTPServer, int]:
    port = free_port()
    server = ThreadingHTTPServer(("127.0.0.1", port), StubOrch)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, port


def seed_users(frontend: Path, db: Path, vault: Path) -> None:
    sys.path.insert(0, str(frontend / "app-ui/server"))
    sys.path.insert(0, str(frontend))
    os.environ["ALIS_UI_DB"] = str(db)
    os.environ["ALIS_VAULT_KEY_FILE"] = str(vault)
    os.environ["ALIS_ORCH_TOKEN"] = os.environ.get("ALIS_ORCH_TOKEN") or "test-only-token"
    import store  # noqa: E402

    store.DB_PATH = db
    store.Store.__init__.__defaults__ = (db,)
    seeded = store.Store(db)
    pw = "correct-horse-battery"
    vault.parent.mkdir(parents=True, exist_ok=True)
    if not vault.exists():
        vault.write_bytes(os.urandom(32))
        vault.chmod(0o600)
    seeded.create_user("ann", pw, email="ann@example.com", display_name="Ann")
    seeded.create_user("ben", pw, email="ben@example.com", display_name="Ben")
    seeded.create_user("admin", pw, email="admin@example.com", display_name="Admin", role="admin")
    try:
        seeded.db._conn.close()
    except Exception:
        pass


def main() -> int:
    scratch = Path(tempfile.mkdtemp(prefix="alis-postinstall-"))
    packed_env = os.environ.get("ALIS_ACCEPTANCE_PACK")
    if packed_env and Path(packed_env).is_dir():
        packed = Path(packed_env)
    else:
        env = {**os.environ, "OUT": str(scratch / "out"),
               "SKIP_BUILD": "1" if (FRONTEND_ROOT / "app-ui/dist/index.html").is_file() else "0"}
        pack = subprocess.run(["bash", str(HERE / "pack.sh")], cwd=str(REPO), env=env, capture_output=True, text=True)
        if pack.returncode != 0:
            sys.stderr.write(pack.stdout + pack.stderr)
            return pack.returncode
        packed = next((scratch / "out").iterdir())

    frontend = packed / "frontend"
    db = scratch / "uiapi.db"
    vault = scratch / "vault.key"
    seed_users(frontend, db, vault)

    stub, orch_port = start_stub()
    api_port = free_port()
    ui_port = free_port()
    env = {
        **os.environ,
        "PYTHONPATH": str(frontend),
        "ALIS_UI_DB": str(db),
        "ALIS_VAULT_KEY_FILE": str(vault),
        "ALIS_ORCH_TOKEN": "test-only-token",
        "ALIS_ORCH_URL": f"http://127.0.0.1:{orch_port}",
        "ALIS_CONFIG": "local",
    }
    err_path = scratch / "bff.err"
    bff = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "main:app", "--app-dir", str(frontend / "app-ui/server"),
         "--host", "127.0.0.1", "--port", str(api_port)],
        cwd=str(frontend), env=env, stdout=subprocess.DEVNULL, stderr=err_path.open("w"),
    )
    ui = subprocess.Popen(
        [sys.executable, str(HERE / "office_http.py"),
         "--dist", str(frontend / "app-ui/dist"),
         "--api", f"http://127.0.0.1:{api_port}",
         "--host", "127.0.0.1", "--port", str(ui_port)],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        wait_port(api_port)
        wait_port(ui_port)
        common = {
            **os.environ,
            "ALIS_ACCEPTANCE_ORIGIN": f"http://127.0.0.1:{ui_port}",
            "ALIS_ACCEPTANCE_API": f"http://127.0.0.1:{api_port}",
            "ALIS_ACCEPTANCE_DEST": str(frontend),
            "ALIS_ACCEPTANCE_PACK": str(packed),
            "ALIS_ACCEPTANCE_DB": str(db),
            "ALIS_ACCEPTANCE_USER": "ann",
            "ALIS_ACCEPTANCE_PASSWORD": "correct-horse-battery",
            "ALIS_ACCEPTANCE_ADMIN_USER": "admin",
            "ALIS_ACCEPTANCE_ADMIN_PASSWORD": "correct-horse-battery",
            "ALIS_ACCEPTANCE_OTHER_USER": "ben",
            "ALIS_ACCEPTANCE_OTHER_PASSWORD": "correct-horse-battery",
            "ALIS_VAULT_KEY_FILE": str(vault),
        }
        readonly = subprocess.run(
            [sys.executable, str(HERE / "post_install_acceptance.py")],
            env={**common, "ALIS_ACCEPTANCE_MODE": "readonly"},
            text=True,
        )
        if readonly.returncode != 0:
            if err_path.is_file():
                sys.stderr.write(err_path.read_text(encoding="utf-8", errors="replace")[-4000:])
            return readonly.returncode
        jobs = subprocess.run(
            [sys.executable, str(HERE / "post_install_acceptance.py")],
            env={
                **common,
                "ALIS_ACCEPTANCE_MODE": "jobs",
                "ALIS_ACCEPTANCE_WRITE": "owner-confirmed",
                "ALIS_ACCEPTANCE_ALLOW_JOBS": "1",
            },
            text=True,
        )
        if jobs.returncode != 0 and err_path.is_file():
            sys.stderr.write(err_path.read_text(encoding="utf-8", errors="replace")[-4000:])
        return jobs.returncode
    finally:
        ui.terminate()
        bff.terminate()
        stub.shutdown()
        try:
            ui.wait(timeout=5)
            bff.wait(timeout=5)
        except subprocess.TimeoutExpired:
            ui.kill()
            bff.kill()


if __name__ == "__main__":
    raise SystemExit(main())

