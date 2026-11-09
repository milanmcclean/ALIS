"""Gateway — the client the BFF uses to submit Jobs to the Spark orchestrator and poll them.

Speaks the shared `Job` schema natively; the transport is a pluggable OrchestratorClient:
  * RemoteOrchestratorClient — HTTP to the orchestrator (office LAN in production).
  * InProcessOrchestratorClient — local bring-up/testing without the Spark (echo handler).
`build_default_client(cfg)` picks one from config: in-process while the Spark host is unset
(FILL_AT_DEPLOY) on the PC bench; remote once the orchestrator's address is filled at deploy.
"""
from __future__ import annotations

import os
import uuid
from datetime import datetime, timezone
from typing import Callable, Optional, Protocol

from schemas.common import ModelTier
from schemas.jobs import ApplicationType, Job, JobInput, JobStatus

# Interface-side tier HINT; the orchestrator re-applies its own authoritative policy on the Spark.
_TIER_HINT = {
    "checklist_check": ModelTier.heavy, "checklist_draft": ModelTier.heavy,
    "document_read": ModelTier.vision, "rendering_refinement": ModelTier.image,
}


def _now():
    return datetime.now(timezone.utc)


class OrchestratorClient(Protocol):
    def submit(self, job: Job) -> str: ...
    def status(self, job_id: str) -> dict: ...
    def result(self, job_id: str) -> dict: ...
    def cancel(self, job_id: str) -> dict: ...
    def health(self) -> dict: ...
    def capabilities(self) -> dict: ...
    def checklists(self) -> dict: ...


class RemoteOrchestratorClient:
    """HTTP client to the orchestrator. Lazy `requests`; not called locally."""

    def __init__(self, base_url: str, timeout: float = 30.0, connect_timeout: float = 4.0):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout                 # READ timeout — generous, for legitimately long ops
        # CONNECT timeout — short, so an UNREACHABLE orchestrator fails FAST (seconds) instead of
        # stalling for the full read timeout (F-1). Distinguishes "orchestrator is down" (connect
        # can't establish quickly) from "orchestrator is working on a long job" (read may be slow).
        self.connect_timeout = connect_timeout
        # SERVICE token for the Spark's BFF<->orchestrator boundary (app/auth/ on the Spark).
        # NOT a user credential: users' passwords live in this BFF's own SQLite. This only
        # proves to the Spark that the caller is this BFF.
        # Carried from the Spark BY HAND (INSTALLATION.md). Fail-closed: no token => refuse to build
        # the client, rather than emit unauthenticated requests that 401 one at a time.
        self.token = (os.getenv("ALIS_ORCH_TOKEN") or "").strip()
        if not self.token:
            raise RuntimeError(
                "ALIS_ORCH_TOKEN is not set. The Spark orchestrator requires a service token "
                "on every request and will 401 without it. Get the value from the Spark "
                "(orchestrator/scripts/gen_service_token.py --show), set it in this BFF's environment, and "
                "restart. See INSTALLATION.md."
            )

    def _req(self, method: str, path: str, **kw):  # pragma: no cover - exercised at deploy
        import requests
        # Every call carries the bearer token — submit, status, result AND health. The Spark
        # guards /health too (no exemption), so a token-less health check reports the
        # orchestrator as "down" and sends you hunting a phantom outage.
        headers = {**(kw.pop("headers", None) or {}), "Authorization": f"Bearer {self.token}"}
        # requests timeout = (connect, read): fast-fail on connect, patient on read.
        kw.setdefault("timeout", (self.connect_timeout, self.timeout))
        return requests.request(method, self.base_url + path, headers=headers, **kw)

    def submit(self, job: Job) -> str:  # pragma: no cover
        r = self._req("POST", "/jobs", json=job.model_dump(mode="json"))
        r.raise_for_status()
        return r.json()["job_id"]

    def status(self, job_id: str) -> dict:  # pragma: no cover
        r = self._req("GET", f"/jobs/{job_id}/status"); r.raise_for_status(); return r.json()

    def result(self, job_id: str) -> dict:  # pragma: no cover
        r = self._req("GET", f"/jobs/{job_id}/result"); r.raise_for_status(); return r.json()

    def cancel(self, job_id: str) -> dict:  # pragma: no cover
        r = self._req("POST", f"/jobs/{job_id}/cancel"); r.raise_for_status(); return r.json()

    def health(self) -> dict:  # pragma: no cover
        try:
            r = self._req("GET", "/health"); r.raise_for_status(); return r.json()
        except Exception as e:  # noqa: BLE001
            return {"status": "down", "detail": repr(e)}

    def capabilities(self) -> dict:  # pragma: no cover
        # A page load waits on this, so it gets its own short read timeout. A failure raises: the caller
        # falls back to its static modes.
        r = self._req("GET", "/capabilities", timeout=(min(self.connect_timeout, 2.0), 4.0))
        r.raise_for_status()
        return r.json()

    def checklists(self) -> dict:  # pragma: no cover
        r = self._req("GET", "/checklists"); r.raise_for_status(); return r.json()


def _echo_handler(job: Job) -> dict:
    """Bring-up handler: echoes the request. Real work runs on the Spark; this proves the round trip."""
    text = job.input.instruction or job.application
    return {"status": "completed", "requires_human_review": False,
            "provenance_summary": "in-process echo (bring-up; real work runs on the Spark)",
            "output": {"echo": text, "application": job.application,
                       "mode": job.input.parameters.get("mode")}}


class InProcessOrchestratorClient:
    """Local client — runs a handler in-process (no Spark, no network). Default: echo handler."""

    def __init__(self, handler: Optional[Callable[[Job], dict]] = None):
        self.handler = handler or _echo_handler
        self._jobs: dict[str, Job] = {}
        self._results: dict[str, dict] = {}

    def submit(self, job: Job) -> str:
        self._jobs[job.job_id] = job
        res = self.handler(job)
        review = bool(res.get("requires_human_review"))
        job.status = JobStatus.needs_review if review else JobStatus.completed
        job.requires_human_review = review
        job.provenance_summary = res.get("provenance_summary")
        job.output_ref = f"result://{job.job_id}"
        self._results[job.job_id] = {
            "job_id": job.job_id, "status": job.status.value,
            "requires_human_review": review,
            "provenance_summary": job.provenance_summary, "result": res,
        }
        return job.job_id

    def status(self, job_id: str) -> dict:
        j = self._jobs.get(job_id)
        return {"job_id": job_id, "status": j.status.value if j else "unknown",
                "requires_human_review": j.requires_human_review if j else False}

    def result(self, job_id: str) -> dict:
        return self._results.get(job_id, {"job_id": job_id, "status": "unknown", "result": None})

    def cancel(self, job_id: str) -> dict:
        result = self.result(job_id)
        return {"job_id": job_id, "state": result.get("status", "not_found")}

    def health(self) -> dict:
        return {"status": "ok", "mode": "in-process", "models": {"configured": True},
                "queue": {"pending": 0, "processed": len(self._results)}, "last_job": None}

    def capabilities(self) -> dict:
        return {"modes": []}  # the echo handler has no registry, so the caller keeps its static modes

    def checklists(self) -> dict:
        return {"checklists": [], "errors": []}  # checklists live on the orchestrator


def build_default_client(cfg: Optional[dict]) -> OrchestratorClient:
    gw = (cfg or {}).get("gateway") or {}
    host = gw.get("spark_tailscale_host", "FILL_AT_DEPLOY")
    mode = gw.get("mode", "auto")
    endpoint = gw.get("orchestrator_endpoint", "http://localhost:8200")
    if mode == "remote" or (mode == "auto" and host and host != "FILL_AT_DEPLOY"):
        return RemoteOrchestratorClient(
            endpoint, timeout=gw.get("request_timeout_s", 30),
            connect_timeout=gw.get("connect_timeout_s", 4.0))
    return InProcessOrchestratorClient()


class Gateway:
    def __init__(self, cfg: dict, client: Optional[OrchestratorClient] = None):
        self.cfg = cfg
        self.client = client or build_default_client(cfg)

    def make_job(self, application, instruction=None, files=None, parameters=None, tier=None) -> Job:
        # The Job checks the name's shape. Whether it's registered is the orchestrator's call: it refuses
        # an unknown one, so a capability added there needs no edit here. The hint defaults to everyday,
        # and the orchestrator re-applies the tier the agent declared.
        app = application.value if isinstance(application, ApplicationType) else application
        tier = tier or _TIER_HINT.get(app, ModelTier.everyday)
        return Job(job_id=f"job-{uuid.uuid4().hex[:10]}", application=app, model_tier=tier,
                   input=JobInput(files=files or [], instruction=instruction,
                                  parameters=parameters or {}),
                   created_at=_now(), updated_at=_now())

    def submit_job(self, application, instruction=None, files=None, parameters=None, tier=None) -> str:
        return self.client.submit(self.make_job(application, instruction, files, parameters, tier))

    def submit(self, job: Job) -> str:
        return self.client.submit(job)

    def status(self, job_id: str) -> dict:
        return self.client.status(job_id)

    def result(self, job_id: str) -> dict:
        return self.client.result(job_id)

    def cancel(self, job_id: str) -> dict:
        fn = getattr(self.client, "cancel", None)
        if fn is None:
            raise RuntimeError("cancel is not available")
        return fn(job_id)

    def health(self) -> dict:
        return self.client.health()

    def capabilities(self) -> dict:
        return self.client.capabilities()

    def checklists(self) -> dict:
        return self.client.checklists()

    def spark_endpoint(self) -> str:
        gw = (self.cfg or {}).get("gateway") or {}
        return gw.get("orchestrator_endpoint", "http://localhost:8200")
