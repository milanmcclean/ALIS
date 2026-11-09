"""Image refinement's files, behind the same service token as every other route."""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse

from app.uploads import renders


def make_render_router(cfg: dict) -> APIRouter:
    router = APIRouter()

    @router.post("/renders/sources", status_code=201)
    async def add_source(request: Request) -> dict:
        if not cfg.get(renders.FEATURE_FLAG):
            raise HTTPException(404, "Not Found")
        data = await request.body()
        if len(data) > renders.MAX_SOURCE_BYTES:
            raise HTTPException(413, "That image is too large.")
        try:
            return {"ref": renders.save_source(cfg, data)}
        except renders.NotAnImage as e:
            raise HTTPException(415, str(e)) from None

    @router.get("/renders/{job_id}/image")
    def get_image(job_id: str) -> FileResponse:
        try:
            path = renders.output_path(cfg, job_id)
        except FileNotFoundError:
            raise HTTPException(404, "no such image") from None
        if not path.is_file():
            raise HTTPException(404, "no such image")
        return FileResponse(path, media_type="image/png")

    @router.delete("/renders/{job_id}")
    def delete(job_id: str) -> dict:
        try:
            renders.delete_job(cfg, job_id)
        except FileNotFoundError:
            raise HTTPException(404, "no such image") from None
        return {"deleted": job_id}

    return router
