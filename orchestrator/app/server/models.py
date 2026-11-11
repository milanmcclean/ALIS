"""The node's local models, behind the same service token as every other route."""
from __future__ import annotations

import requests
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app.orchestrator import models


class LoadBody(BaseModel):
    model: str


def make_models_router(cfg: dict) -> APIRouter:
    router = APIRouter()

    @router.get("/models")
    def inventory() -> dict:
        try:
            return models.inventory(cfg)
        except requests.RequestException:
            raise HTTPException(503, "The model server isn't answering.") from None

    @router.get("/models/status")
    def status() -> dict:
        """Tier routing plus real installed/available/resident state."""
        try:
            return models.inventory(cfg)
        except requests.RequestException:
            # Keep the status contract useful even when Ollama is down: the
            # routing endpoint records configured tiers and their probe states.
            return {"models": [], "routing": models.routing_status(cfg)}

    @router.post("/models/load")
    def load(body: LoadBody) -> dict:
        try:
            return models.load(cfg, body.model)
        except models.ModelUnavailable as e:
            raise HTTPException(409, str(e)) from None

    @router.post("/models/unload")
    def unload(body: LoadBody) -> dict:
        try:
            return models.unload(cfg, body.model)
        except models.ModelUnavailable as e:
            raise HTTPException(409, str(e)) from None

    return router
