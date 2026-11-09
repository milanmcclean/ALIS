"""Regression for AUD-020: duplicate terminal job IDs are HTTP 409 conflicts."""
from __future__ import annotations

import os
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("ALIS_CONFIG", "local")
os.environ.setdefault("ALIS_ORCH_TOKEN", "test-only-token-0123456789abcdef")

from fastapi import HTTPException  # noqa: E402
from app.orchestrator.queue import DuplicateJobError  # noqa: E402
from schemas.common import ModelTier  # noqa: E402
from schemas.jobs import Job, JobInput, JobStatus  # noqa: E402
from app.server import main  # noqa: E402


def make_job(job_id: str) -> Job:
    now = datetime.now(timezone.utc)
    return Job(job_id=job_id, application="general_assist", model_tier=ModelTier.everyday,
               input=JobInput(instruction="duplicate"), created_at=now, updated_at=now,
               status=JobStatus.completed)


old_submit = main._orch.submit
old_jobs = dict(main._jobs)
try:
    main._jobs.clear()
    existing = make_job("terminal-id")
    main._jobs[existing.job_id] = existing

    def reject(_job):
        raise DuplicateJobError("already exists")

    main._orch.submit = reject
    try:
        main.submit_job(existing)
    except HTTPException as error:
        assert error.status_code == 409
        assert main._jobs[existing.job_id] is existing
        print("[PASS] duplicate terminal job ID returns HTTP 409")
    else:
        raise AssertionError("duplicate job submission did not raise HTTP 409")
finally:
    main._orch.submit = old_submit
    main._jobs.clear()
    main._jobs.update(old_jobs)

print("duplicate job API checks passed")
