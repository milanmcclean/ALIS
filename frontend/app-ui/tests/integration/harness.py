"""Disposable BFF for browser-to-BFF tests. Real FastAPI + SQLite; orchestrator transport stubbed.

Start: PYTHONPATH=frontend ALIS_ORCH_TOKEN=test-only-token uv run --project frontend python app-ui/tests/integration/harness.py
Prints READY <port> then serves until SIGTERM.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

os.environ.setdefault("ALIS_ORCH_TOKEN", "test-only-token")
os.environ.setdefault("ALIS_ORCH_URL", "http://127.0.0.1:9")

HERE = Path(__file__).resolve()
SERVER = HERE.parents[2] / "server"
FRONTEND = HERE.parents[3]
WORKFLOW_PROGRESS = json.loads(
    (HERE.parents[1] / "fixtures" / "research-workflow-progress.json").read_text(encoding="utf-8")
)
WORKFLOW_PROGRESS.pop("comment", None)
sys.path.insert(0, str(SERVER))
sys.path.insert(0, str(FRONTEND))

import store  # noqa: E402

store.DB_PATH = Path(tempfile.mkdtemp(prefix="alis-bff-int-")) / "uiapi.db"
store.Store.__init__.__defaults__ = (store.DB_PATH,)

import main  # noqa: E402
import uploads  # noqa: E402
import uvicorn  # noqa: E402

JOBS: dict[str, dict] = {}
RESUMABLE: dict[str, dict] = {}
N = {"n": 0}
U = {"n": 0}
PW = "correct-horse-battery"
CHUNK = 32 * 1024 * 1024


def _submit(application, instruction=None, files=None, parameters=None, tier=None) -> str:
    N["n"] += 1
    job_id = f"job-{N['n']:04d}"
    text = instruction or ""
    if "FAIL_BUSY" in text:
        JOBS[job_id] = {
            "job_id": job_id,
            "status": "failed",
            "requires_human_review": False,
            "provenance_summary": "",
            "failure": {
                "category": "temporary_resource_contention",
                "code": "model_capacity_busy",
                "message": "The shared model capacity is busy. Try again shortly.",
                "retryable": True,
            },
            "result": {"output": None, "detail": None, "log": []},
        }
    elif "FAIL_EXPIRED" in text:
        JOBS[job_id] = {
            "job_id": job_id,
            "status": "completed",
            "requires_human_review": False,
            "provenance_summary": "",
            "failure": None,
            "result": None,
        }
    elif "CITE_SOURCES" in text:
        JOBS[job_id] = {
            "job_id": job_id,
            "status": "completed",
            "requires_human_review": False,
            "provenance_summary": "uploaded document and organization records",
            "failure": None,
            "result": {"output": {
                "answer": "Sheet A1 shows a 25-foot riser run.",
                "citations": [
                    {"scope": "session", "filename": "set.pdf", "page": 1, "sheet": "A1",
                     "note": "uploaded-document: set.pdf p.1 sheet A1"},
                    {"scope": "curated", "filename": "office-notes.md", "relpath": "notes/office-notes.md",
                     "note": "firm record"},
                ],
            }, "detail": None, "log": []},
        }
    elif "PLAN_REVIEW" in text:
        JOBS[job_id] = {
            "job_id": job_id,
            "status": "needs_review",
            "requires_human_review": True,
            "provenance_summary": "rules and vision; for a person to check",
            "failure": None,
            "result": {"output": {
                "files": ["set.pdf"],
                "sheets_submitted": 45,
                "sheets_reviewed": 40,
                "sheets_skipped": 5,
                "completion_state": "partial",
                "coverage_limitations": ["Only the first 40 sheets were reviewed; 5 more weren't."],
                "precise_location_findings": 1,
                "sheet_level_findings": 1,
                "findings": [
                    {"finding_id": "F1", "file": "set.pdf", "page": 1, "sheet": "A1", "placed": True, "issue": "Riser count may not add up."},
                    {"finding_id": "F2", "file": "set.pdf", "page": 3, "sheet": "A3", "placed": False, "issue": "Scanned stair note should be checked."},
                ],
                "limits": ["Only the first 40 sheets were reviewed; 5 more weren't.", "Nothing here was checked against building codes."],
                "summary": "2 possible issue(s) on 40 sheet(s).",
            }, "detail": None, "log": []},
        }
    elif "RACE_FINISH" in text:
        JOBS[job_id] = {
            "job_id": job_id,
            "status": "running",
            "requires_human_review": False,
            "provenance_summary": "",
            "failure": None,
            "result": {"output": None, "detail": None, "log": []},
            "race": True,
            "progress": {"stage": "running", "note": "Calling the model", "goal": "Answer the question"},
        }
    elif "FAIL_ORCH" in text:
        raise RuntimeError("orchestrator unavailable")
    elif "HOLD_OCR" in text:
        JOBS[job_id] = {
            "job_id": job_id,
            "status": "running",
            "requires_human_review": False,
            "provenance_summary": "",
            "failure": None,
            "result": {"output": None, "detail": None, "log": []},
            "progress": {
                "stage": "ocr",
                "note": "Reading scanned sheets",
                "goal": "Make the scans searchable",
                "planning": "Extract text from scans, then index",
                "documents": ["scan.pdf"],
                "steps": [{"label": "Extract", "state": "done"}, {"label": "OCR", "state": "running"}],
                "tools": ["ocr"],
                "human_input": None,
            },
        }
    elif "HOLD_LIFECYCLE" in text:
        JOBS[job_id] = {
            "job_id": job_id,
            "status": "running",
            "requires_human_review": False,
            "provenance_summary": "",
            "failure": None,
            "result": {"output": None, "detail": None, "log": []},
            "progress": {
                "stage": "executing",
                "note": "Running knowledge_qa.",
                "events": [
                    {"stage": "routing", "note": "Selecting the task and model."},
                    {"stage": "executing", "note": "Running knowledge_qa."},
                ],
                "steps": [{"label": "job", "state": "executing"}],
            },
        }
    elif "HOLD_WORKFLOW" in text:
        JOBS[job_id] = {
            "job_id": job_id,
            "status": "running",
            "requires_human_review": False,
            "provenance_summary": "",
            "failure": None,
            "result": {"output": None, "detail": None, "log": []},
            "progress": dict(WORKFLOW_PROGRESS),
        }
    elif "HOLD_LIMITED" in text:
        JOBS[job_id] = {
            "job_id": job_id,
            "status": "running",
            "requires_human_review": False,
            "provenance_summary": "",
            "failure": None,
            "result": {"output": None, "detail": None, "log": []},
            "progress": {"stage": "running", "note": "Calling the model"},
        }
    elif "HOLD" in text:
        JOBS[job_id] = {
            "job_id": job_id,
            "status": "running",
            "requires_human_review": False,
            "provenance_summary": "",
            "failure": None,
            "result": {"output": None, "detail": None, "log": []},
            "progress": {
                "stage": "admission",
                "note": "Waiting for model capacity",
                "goal": "Answer from the uploaded set",
                "documents": ["set.pdf"],
                "steps": [{"label": "Queued", "state": "done"}, {"label": "Waiting for capacity", "state": "running"}],
                "waiting": "Shared model capacity",
            },
        }
    else:
        JOBS[job_id] = {
            "job_id": job_id,
            "status": "completed",
            "requires_human_review": False,
            "provenance_summary": "harness echo",
            "failure": None,
            "result": {"output": f"Heard: {text}", "detail": None, "log": []},
        }
    return job_id


def _status(job_id: str) -> dict:
    job = JOBS.get(job_id) or {"status": "unknown"}
    body = {
        "job_id": job_id,
        "status": job.get("status", "unknown"),
        "requires_human_review": bool(job.get("requires_human_review")),
        "cancel_requested": bool(job.get("cancel_requested")),
    }
    if job.get("progress") is not None:
        body["progress"] = job["progress"]
    return body


def _result(job_id: str) -> dict:
    return JOBS[job_id]


def _cancel(job_id: str) -> dict:
    job = JOBS.get(job_id)
    if not job:
        raise RuntimeError("cancel is not available")
    if job["status"] in ("completed", "needs_review", "failed"):
        return {"job_id": job_id, "state": job["status"], "failure": job.get("failure")}
    if job.get("race"):
        job["cancel_requested"] = True
        job["status"] = "completed"
        job["result"] = {"output": "Finished despite cancellation.", "detail": None, "log": []}
        return {
            "job_id": job_id,
            "state": "requested",
            "interruptible": False,
            "message": "Cancellation was requested. The current step may still finish.",
        }
    job["status"] = "failed"
    job["failure"] = {
        "category": "job_cancelled",
        "code": "job_cancelled",
        "message": "The job was cancelled before it finished.",
        "retryable": False,
    }
    job["result"] = {"output": None, "detail": None, "log": []}
    return {"job_id": job_id, "state": "stopped", "failure": job["failure"]}


async def _begin(_url, *, session_id, filename, total, sha256=None):
    U["n"] += 1
    uid = f"up-{U['n']:04d}"
    RESUMABLE[uid] = {"total": total, "received": 0, "filename": filename, "session_id": session_id,
                      "chunk_size": CHUNK, "sha256": sha256 or ("a" * 64)}
    return {"upload_id": uid, "total": total, "received": 0, "chunk_size": CHUNK, "filename": filename}


async def _chunk(_url, upload_id, offset, stream, *, content_length=None, chunk_sha256=None):
    rec = RESUMABLE[upload_id]
    n = 0
    async for part in stream:
        n += len(part)
    if offset != rec["received"]:
        raise uploads.Refused(409, "offset does not match bytes received")
    rec["received"] = offset + n
    return {"upload_id": upload_id, "received": rec["received"], "total": rec["total"], "chunk_size": rec["chunk_size"]}


async def _resumable_status(_url, upload_id):
    rec = RESUMABLE[upload_id]
    return {"upload_id": upload_id, "received": rec["received"], "total": rec["total"], "chunk_size": rec["chunk_size"]}


async def _complete(_url, upload_id):
    rec = RESUMABLE[upload_id]
    job_id = _submit("document_read", instruction=f"Uploaded {rec['filename']}")
    return {"job_id": job_id, "upload_id": upload_id, "filename": rec["filename"],
            "size": rec["total"], "sha256": rec["sha256"]}


async def _discard(_url, upload_id):
    RESUMABLE.pop(upload_id, None)
    return {"ok": True}


main.gateway.submit_job = _submit
main.gateway.status = _status
main.gateway.result = _result
main.gateway.cancel = _cancel
main.gateway.health = lambda: {
    "status": "ok",
    "mode": "harness",
    "queue": {"pending": 0, "processed": N["n"], "statuses": {"queued": 0, "running": 0, "completed": 0, "failed": 0}},
}
main.gateway.capabilities = lambda: {"modes": []}
main.gateway.checklists = lambda: {"checklists": [], "errors": []}
uploads.node_models = lambda _url: {
    "models": [
        {"name": "qwen3:30b-a3b-instruct-2507-q8_0", "parameters": "30B", "size_gb": 32.0, "loaded": False,
         "fits_now": True, "fits_ever": True, "vision": False, "last_load_seconds": None},
        {"name": "qwen3-vl:32b-instruct-q8_0", "parameters": "32B", "size_gb": 35.0, "loaded": False,
         "fits_now": True, "fits_ever": True, "vision": True, "last_load_seconds": None},
    ],
    "default": "qwen3:30b-a3b-instruct-2507-q8_0",
    "memory_total_gb": 121.7,
    "memory_available_gb": 40.0,
    "routing": {
        "everyday": {"tier": "everyday", "model": "qwen3:30b-a3b-instruct-2507-q8_0", "service": "ollama",
                     "installed": True, "available": True, "resident": False, "state": "available"},
        "heavy": {"tier": "heavy", "model": "nemotron-120b", "service": "vllm",
                  "installed": None, "available": False, "resident": False, "state": "not_running"},
        "vision": {"tier": "vision", "model": "qwen3-vl:32b-instruct-q8_0", "service": "ollama",
                   "installed": True, "available": True, "resident": False, "state": "available"},
    },
}
# A browser suite can ask for one model to appear loaded, to exercise the "Loaded now" UI state.
# Integration runs never set this env var, so their idle-state assertions are unaffected.
if os.environ.get("ALIS_HARNESS_LOADED_MODEL"):
    _loaded_base = uploads.node_models
    _loaded_name = os.environ["ALIS_HARNESS_LOADED_MODEL"]

    def _loaded_models(_url, _base=_loaded_base, _name=_loaded_name):
        d = _base(_url)
        for m in d["models"]:
            if m["name"] == _name:
                m["loaded"] = True
                m["last_load_seconds"] = 7
        d["routing"]["everyday"]["resident"] = True
        d["routing"]["everyday"]["state"] = "resident"
        return d

    uploads.node_models = _loaded_models

uploads.node_load_model = lambda _url, name: {"seconds": 0.1, "already_loaded": True, "model": name}
uploads.resumable_begin = _begin
uploads.resumable_chunk = _chunk
uploads.resumable_status = _resumable_status
uploads.resumable_complete = _complete
uploads.resumable_discard = _discard

S = main.store
S.create_user("ann", PW, email="ann@example.com", display_name="Ann")
S.create_user("ben", PW, email="ben@example.com", display_name="Ben")
S.create_user("admin", PW, email="admin@example.com", display_name="Admin", role="admin")

PORT = int(os.environ.get("ALIS_HARNESS_PORT", "18250"))
config = uvicorn.Config(main.app, host="127.0.0.1", port=PORT, log_level="warning")
server = uvicorn.Server(config)
thread = threading.Thread(target=server.run, daemon=True)
thread.start()
deadline = time.time() + 20
while not getattr(server, "started", False):
    if time.time() > deadline:
        raise SystemExit("harness did not bind")
    time.sleep(0.05)
print(f"READY {PORT}", flush=True)
thread.join()
