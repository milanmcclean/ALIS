"""The archive's documents by name, for find-your-work. Behind the same service token as every other route."""
from __future__ import annotations

import requests
from fastapi import APIRouter, HTTPException, Query

from app.agents.tasks.system_info import archive_documents


def make_archive_router(cfg: dict) -> APIRouter:
    router = APIRouter()

    @router.get("/archive/documents")
    def documents(q: str = Query("", max_length=200)) -> dict:
        try:
            return {"documents": archive_documents(cfg, q)}
        except requests.RequestException:
            raise HTTPException(503, "the archive's index can't be reached") from None

    return router
