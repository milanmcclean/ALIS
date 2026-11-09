"""A plan review's annotated PDF, behind the same service token as every other route."""
from __future__ import annotations

import re

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse

from app.agents.tasks.plan_review import review_path
from app.uploads.policy import UploadRejected

_JOB_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")


def make_review_router(cfg: dict) -> APIRouter:
    router = APIRouter()

    @router.get("/reviews/{job_id}")
    def annotated(job_id: str, session_id: str = Query(...)) -> FileResponse:
        if not _JOB_ID.fullmatch(job_id):
            raise HTTPException(404, "no such review")
        try:
            path = review_path(cfg, session_id, job_id)
        except UploadRejected:
            raise HTTPException(404, "no such review") from None
        if not path.is_file():
            raise HTTPException(404, "no such review")
        return FileResponse(path, media_type="application/pdf")

    return router
