"""Shared plumbing for the plan-intelligence tests: a disposable upload session, the real ingest pipeline with a
stub store, and the real Plan Review agent with a stand-in for the vision model. Nothing here reaches a network.

The tests go through the same entry points production uses (UploadPipeline.run, PlanReviewAgent.handle), so the
same test file can be pointed at another tree with ALIS_TEST_APP_ROOT to see it fail there on its assertions.
"""
from __future__ import annotations

import os
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

SCRIPTS = Path(__file__).resolve().parents[2]
APP_ROOT = Path(os.environ.get("ALIS_TEST_APP_ROOT") or SCRIPTS.parent)
sys.path.insert(0, str(APP_ROOT))
sys.path.insert(0, str(SCRIPTS))

from app.uploads import sessions  # noqa: E402
from schemas.common import ModelTier  # noqa: E402
from schemas.jobs import Job, JobInput  # noqa: E402

UPLOAD_ID = "up-aaaaaaaaaaaaaaaa"


class Checks:
    """Every check runs; the script exits non-zero if any failed, and prints how many of each."""

    def __init__(self, name: str):
        self.name, self.passed, self.failed = name, 0, []

    def __call__(self, label: str, ok, detail: str = "") -> bool:
        if ok:
            self.passed += 1
            print(f"  ok    {label}")
        else:
            self.failed.append(label)
            print(f"  FAIL  {label}" + (f": {detail}" if detail else ""))
        return bool(ok)

    def finish(self) -> None:
        total = self.passed + len(self.failed)
        print(f"=== {self.name}: {'PASS' if not self.failed else 'FAIL'} ({self.passed}/{total} passed, {len(self.failed)} failed) ===")
        sys.exit(1 if self.failed else 0)


def config(root: Path) -> dict:
    return {"paths": {"uploads": str(root)}, "agent_modules": [], "vision_backend": "stub",
            "upload": {"vllm_guard_endpoint": None}}


def place(cfg: dict, session_id: str, pdf: Path, state: str = "queued") -> Path:
    """Put a file in a session's spool and record the upload, the way POST /uploads does."""
    d = Path(cfg["paths"]["uploads"]) / session_id / UPLOAD_ID
    d.mkdir(parents=True, exist_ok=True)
    shutil.copy(pdf, d / pdf.name)
    sessions.add_upload(cfg, SimpleNamespace(session_id=session_id, upload_id=UPLOAD_ID, filename=pdf.name, kind="pdf",
                                             size=pdf.stat().st_size, sha256="synthetic"), "doc-test")
    if state != "queued":
        sessions.update_upload(cfg, session_id, UPLOAD_ID, state=state)
    return d / pdf.name


def _job(application: str, params: dict, job_id: str, files=()) -> Job:
    now = datetime.now(timezone.utc)
    return Job(job_id=job_id, created_at=now, updated_at=now, application=application, model_tier=ModelTier.vision,
               input=JobInput(instruction="Review this conversation's plan.", parameters=params, files=list(files)))


class _Store:
    def upsert(self, points):
        return len(points)


def ingest(cfg: dict, session_id: str, pdf: Path) -> dict:
    """Run one file through the real upload pipeline. Returns the ingest result the orchestrator would store."""
    from app.uploads.pipeline import UploadPipeline
    path = place(cfg, session_id, pdf)
    job = _job("document_ingest", {"session_id": session_id, "upload_id": UPLOAD_ID, "filename": pdf.name, "kind": "pdf",
                                   "sha256": "synthetic"}, "doc-test", [str(path)])
    return UploadPipeline(cfg, job, on_progress=lambda: None, store=_Store(),
                          embed_fn=lambda texts: [[0.0] * 8 for _ in texts]).run()


def no_problems(content, max_tokens):
    """A stand-in vision model that reads every sheet and raises nothing."""
    return '{"problems": []}'


def review(cfg: dict, session_id: str, job_id: str, ask=no_problems, **params):
    """Run the real Plan Review agent over a session. Returns (TaskResult, path of the exported PDF)."""
    from app.agents.tasks.plan_review import PlanReviewAgent, review_path
    res = PlanReviewAgent(cfg).handle(_job("plan_review", {"session_id": session_id, **params}, job_id), ask=ask)
    return res, review_path(cfg, session_id, job_id)
