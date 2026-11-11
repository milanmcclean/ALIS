"""Upload routes. Included into the app, so the app-wide service-token check covers every one."""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect

from schemas.common import ModelTier
from schemas.jobs import ApplicationType, Job, JobInput

from app.auth.dependency import limit_job_submit, limit_read
from app.obs import get_logger
from app.uploads import sessions
from app.uploads.policy import UploadRejected, session_collection, settings
from app.uploads.spool import (Spooled, abandon_resumable, begin_resumable, finish_resumable, idle_limited, mark_resumable_complete,
                               reopen_resumable, resumable_ack, resumable_lock, resumable_status, spool_stream,
                               write_chunk)


log = get_logger(__name__)


class RetainBody(BaseModel):
    retain: bool


class ResumableBody(BaseModel):
    session_id: str
    filename: str
    total: int
    sha256: Optional[str] = None


def make_upload_router(cfg: dict, orch, lane, jobs: dict, admit=None) -> APIRouter:
    """`admit` is the submission gate (maintenance, startup readiness). It guards the three routes
    that queue work: a whole-file upload, opening a chunked upload, and completing one. Chunks,
    status reads and discards are never gated, so an upload in flight can finish sending."""
    router = APIRouter()
    submit_deps = [Depends(limit_job_submit)] + ([Depends(admit)] if admit else [])
    complete_deps = [Depends(limit_read)] + ([Depends(admit)] if admit else [])

    def _refused(e: UploadRejected) -> HTTPException:
        # Closing the connection stops a client still sending the rest of a refused file.
        return HTTPException(status_code=e.status, detail=e.detail, headers={"Connection": "close"})

    def _queue(spooled: Spooled, keep_spool: bool = False) -> dict:
        """Put a fully spooled file on the ingest lane and build the acknowledgement. keep_spool leaves
        the file in place if the queue is down, for a caller that can retry without resending it."""
        now = datetime.now(timezone.utc)
        job = Job(
            job_id=f"doc-{uuid.uuid4().hex[:12]}", application=ApplicationType.document_ingest,
            model_tier=ModelTier.vision, created_at=now, updated_at=now,
            input=JobInput(files=[str(spooled.path)], parameters={
                "session_id": spooled.session_id, "upload_id": spooled.upload_id, "filename": spooled.filename,
                "kind": spooled.kind, "sha256": spooled.sha256, "size": spooled.size}),
            progress={"stage": "queued", "session_id": spooled.session_id, "upload_id": spooled.upload_id,
                      "filename": spooled.filename, "sheets_total": None, "sheets_done": 0, "sheets_indexed": 0,
                      "chunks": 0, "first_sheet_seconds": None, "sheets": []})
        jobs[job.job_id] = job
        sessions.add_upload(cfg, spooled, job.job_id)
        try:
            lane.enqueue(job)
        except Exception as e:  # e.g. Redis down: leave nothing behind that looks like it's still coming
            jobs.pop(job.job_id, None)
            log.error("upload %s not queued: %r", spooled.upload_id, e)
            if keep_spool:
                sessions.forget_upload(cfg, spooled.session_id, spooled.upload_id)
                raise HTTPException(status_code=503, detail="the job queue is unavailable. The file is kept, so try again") from None
            sessions.drop_upload(cfg, spooled.session_id, spooled.upload_id)
            raise HTTPException(status_code=503, detail="the job queue is unavailable, so the upload was discarded") from None
        return {"job_id": job.job_id, "upload_id": spooled.upload_id, "session_id": spooled.session_id,
                "filename": spooled.filename, "kind": spooled.kind, "size": spooled.size, "sha256": spooled.sha256,
                "collection": session_collection(cfg, spooled.session_id), "status": job.status.value}

    def _body(request: Request):
        return idle_limited(request.stream(), float(settings(cfg)["stream_idle_timeout_s"]))

    @router.post("/uploads", status_code=202, dependencies=submit_deps)
    async def upload(request: Request, session_id: str = Query(...), filename: str = Query(...),
                     content_length: Optional[int] = Header(default=None),
                     x_upload_sha256: Optional[str] = Header(default=None)) -> dict:
        """Stream the raw request body to disk and queue it. Returns as soon as the last byte is
        safely spooled: the job id comes back without waiting for any processing."""
        try:
            spooled = await spool_stream(cfg, _body(request), session_id=session_id, filename=filename,
                                         content_length=content_length, expected_sha256=x_upload_sha256)
        except UploadRejected as e:
            raise _refused(e) from None
        except ClientDisconnect:
            raise HTTPException(status_code=400, detail="client disconnected during upload") from None

        return _queue(spooled)

    @router.post("/uploads/resumable", status_code=201, dependencies=submit_deps)
    def begin(body: ResumableBody) -> dict:
        """Open a chunked upload. The file then arrives by PUT, one chunk at a time."""
        try:
            return begin_resumable(cfg, session_id=body.session_id, filename=body.filename, total=body.total,
                                   expected_sha256=body.sha256)
        except UploadRejected as e:
            raise _refused(e) from None

    # The chunk routes use the read limiter: a large file is many PUTs, and the job-submit cap would stop it.
    @router.put("/uploads/resumable/{upload_id}", dependencies=[Depends(limit_read)])
    async def chunk(request: Request, upload_id: str, offset: int = Query(..., ge=0),
                    content_length: Optional[int] = Header(default=None),
                    x_chunk_sha256: Optional[str] = Header(default=None)) -> dict:
        """Stream one chunk to disk. See write_chunk for what is accepted at which offset."""
        try:
            return await write_chunk(cfg, upload_id, offset, _body(request), chunk_sha256=x_chunk_sha256,
                                     content_length=content_length)
        except UploadRejected as e:
            raise _refused(e) from None
        except ClientDisconnect:
            raise HTTPException(status_code=400, detail="client disconnected during the chunk") from None

    # async, as the manifest routes must be: on the event loop they can't land mid-completion.
    @router.get("/uploads/resumable/{upload_id}", dependencies=[Depends(limit_read)])
    async def resumable(upload_id: str) -> dict:
        try:
            return resumable_status(cfg, upload_id)
        except UploadRejected as e:
            raise _refused(e) from None

    @router.post("/uploads/resumable/{upload_id}/complete", status_code=202, dependencies=complete_deps)
    async def complete(upload_id: str) -> dict:
        """Verify the whole file and queue it, returning what POST /uploads returns. A retry after a
        lost answer gets the same acknowledgement, not a second job."""
        try:
            async with resumable_lock(cfg, upload_id):
                ack = resumable_ack(cfg, upload_id)
                if ack:
                    return ack
                spooled = await finish_resumable(cfg, upload_id)
                try:
                    ack = _queue(spooled, keep_spool=True)
                except HTTPException:
                    reopen_resumable(cfg, upload_id)
                    raise
                # A crash right here means a retry queues it again. That's harmless: point ids are
                # deterministic, so a re-run replaces. Not queuing what was promised would be worse.
                mark_resumable_complete(cfg, upload_id, ack)
                return ack
        except UploadRejected as e:
            raise _refused(e) from None

    @router.delete("/uploads/resumable/{upload_id}", dependencies=[Depends(limit_read)])
    async def abandon(upload_id: str) -> dict:
        try:  # the lock waits out a complete that's still checksumming the file
            async with resumable_lock(cfg, upload_id):
                m = abandon_resumable(cfg, upload_id)
        except UploadRejected:  # nothing by that id
            m = None
        if m and m["state"] == "complete":  # already queued: the same as discarding any upload
            return {"discarded": await run_in_threadpool(sessions.drop_upload, cfg, m["session_id"], upload_id)}
        return {"discarded": m is not None}

    @router.get("/uploads/limits", dependencies=[Depends(limit_read)])
    def limits() -> dict:
        s = settings(cfg)
        return {"max_bytes": s["max_bytes"], "max_pages": s["max_pages"], "retain_days": s["retain_days"]}

    def _guarded(session_id: str) -> str:
        try:
            session_collection(cfg, session_id)
        except UploadRejected as e:
            raise _refused(e) from None
        return session_id

    @router.delete("/uploads/{upload_id}", dependencies=[Depends(limit_read)])
    def discard_upload(upload_id: str, session_id: str = Query(...)) -> dict:
        return {"discarded": sessions.drop_upload(cfg, _guarded(session_id), upload_id)}

    @router.get("/sessions/{session_id}", dependencies=[Depends(limit_read)])
    def session(session_id: str) -> dict:
        rec = sessions.read(cfg, _guarded(session_id))
        if rec is None:
            raise HTTPException(status_code=404, detail="no such session")
        return rec

    @router.post("/sessions/{session_id}/retain", dependencies=[Depends(limit_read)])
    def retain(session_id: str, body: RetainBody) -> dict:
        rec = sessions.set_retain(cfg, _guarded(session_id), body.retain)
        if rec is None:
            raise HTTPException(status_code=404, detail="no such session")
        return rec

    @router.delete("/sessions/{session_id}", dependencies=[Depends(limit_read)])
    def drop(session_id: str) -> dict:
        return {"dropped": sessions.drop(cfg, _guarded(session_id))}

    return router
