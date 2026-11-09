"""Synthetic Job factory for isolated queue tests. Never loads client documents."""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

from schemas.common import ModelTier
from schemas.jobs import ApplicationType, Job, JobInput, JobStatus


def make_job(
    job_id: str | None = None,
    *,
    application: str = "general_assist",
    tier: ModelTier = ModelTier.everyday,
    status: JobStatus | None = None,
    instruction: str = "synthetic quality-engineering probe",
) -> Job:
    now = datetime.now(timezone.utc)
    job = Job(
        job_id=job_id or f"qe-{uuid.uuid4().hex[:12]}",
        application=ApplicationType(application),
        model_tier=tier,
        input=JobInput(files=[], instruction=instruction, parameters={"synthetic": True}),
        created_at=now,
        updated_at=now,
    )
    if status is not None:
        job.status = status
    return job
