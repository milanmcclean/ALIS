"""Health surface — the status the front-end and remote admin read.

Plain control-flow snapshot: models configured?, queue moving?, last job?, anything red? It also asks
each service this node depends on whether it's up, because the admin console runs on another machine
and can't see them for itself. Those checks are short and cached, so polling health stays cheap.
"""
from __future__ import annotations

import os
import threading
import time
from typing import Optional
from urllib.parse import urlparse

import requests

from app.orchestrator.runner_policy import runner_policy

IMAGE_FLAG = "image_refinement_enabled"  # on hold, it isn't a service this deployment uses
_PROBE_TIMEOUT_S = 2.0
_PROBE_TTL_S = 5.0
_probe_cache: dict = {"at": 0.0, "report": None}
_probe_lock = threading.Lock()


def _where(url: Optional[str]) -> str:
    parts = urlparse(url or "")
    return f"{parts.hostname}:{parts.port}" if parts.port else (parts.hostname or "")


def _get_json(url: str) -> dict:
    res = requests.get(url, timeout=_PROBE_TIMEOUT_S)
    res.raise_for_status()
    return res.json()


def _model_service(endpoint: Optional[str], model: Optional[str]) -> dict:
    """Up means the server answers AND it has this model, not merely that the port is open."""
    where = _where(endpoint)
    try:
        served = {m.get("id") for m in _get_json(f"{str(endpoint).rstrip('/')}/models").get("data", [])}
    except Exception as e:  # noqa: BLE001
        return {"state": "down", "detail": f"{where}: {type(e).__name__}"}
    if model not in served:
        return {"state": "down", "detail": f"{where} is up, but doesn't serve {model}"}
    return {"state": "active", "detail": f"{where}, {model}"}


def _qdrant_service(cfg: dict) -> dict:
    url = str(cfg.get("vector_store_url") or "").rstrip("/")
    name = cfg.get("vector_store_collection")
    try:
        info = _get_json(f"{url}/collections/{name}").get("result", {})
    except Exception as e:  # noqa: BLE001
        return {"state": "down", "detail": f"{_where(url)}: {type(e).__name__}"}
    state = "active" if info.get("status") == "green" else str(info.get("status"))
    return {"state": state, "detail": f"{_where(url)}, {name}: {info.get('points_count')} points"}


def _reachable_service(url: str, path: str = "/") -> dict:
    """For a service with no status route: any answer below a server error means it's up."""
    try:
        res = requests.get(f"{url.rstrip('/')}{path}", timeout=_PROBE_TIMEOUT_S)
    except Exception as e:  # noqa: BLE001
        return {"state": "down", "detail": f"{_where(url)}: {type(e).__name__}"}
    return {"state": "active" if res.status_code < 500 else "down", "detail": _where(url)}


def _redis_probe(queue, where: str) -> dict:
    """Bounded liveness check via the queue's own pending(), so a Redis *stall* (socket accepted, no reply)
    reports 'down' within _PROBE_TIMEOUT_S instead of blocking the health response. It runs in a throwaway
    thread because the shared queue client carries no command timeout (long ops); the abandoned thread
    unblocks on the client's own default. Going through queue.pending() keeps the queue abstraction intact
    (a stub/mock queue answers instantly), unlike a side-channel client bound to the URL."""
    box: dict = {}
    done = threading.Event()

    def _run() -> None:
        try:
            queue.pending()
            box["ok"] = True
        except Exception as e:  # noqa: BLE001
            box["err"] = type(e).__name__
        finally:
            done.set()

    threading.Thread(target=_run, name="alis-health-redis-probe", daemon=True).start()
    if not done.wait(_PROBE_TIMEOUT_S):
        return {"state": "down", "detail": f"{where}: stalled (> {_PROBE_TIMEOUT_S:.0f}s)"}
    if box.get("ok"):
        return {"state": "active", "detail": where}
    return {"state": "down", "detail": f"{where}: {box.get('err', 'error')}"}


def service_report(cfg: dict, queue) -> dict:
    """The real state of each service this deployment is configured to use. A stub is left out."""
    out: dict = {}
    if cfg.get("model_endpoint"):
        out["model"] = _model_service(cfg.get("model_endpoint"), cfg.get("model_name"))
    if cfg.get("embedding_backend") not in (None, "hash", "stub") and cfg.get("embedding_endpoint"):
        out["embedding"] = _model_service(cfg.get("embedding_endpoint"), cfg.get("embedding_model"))
    if cfg.get("vector_store_backend") == "qdrant":
        out["qdrant"] = _qdrant_service(cfg)
    if cfg.get("queue_backend") == "redis":
        out["redis"] = _redis_probe(queue, _where(cfg.get("queue_url")))
    if cfg.get("vision_backend") == "nemotron_parse" and cfg.get("parse_endpoint"):
        out["ocr"] = _reachable_service(cfg["parse_endpoint"])
    if cfg.get(IMAGE_FLAG) and cfg.get("rendering_backend") in ("flux", "comfyui") and cfg.get("comfyui_endpoint"):
        out["rendering"] = _reachable_service(cfg["comfyui_endpoint"], "/system_stats")
    return out


def _cached_service_report(cfg: dict, queue) -> dict:
    with _probe_lock:
        now = time.monotonic()
        if _probe_cache["report"] is None or now - _probe_cache["at"] >= _PROBE_TTL_S:
            _probe_cache.update(report=service_report(cfg, queue), at=now)
        return _probe_cache["report"]


def _gate_status(orchestrator):
    """Maintenance flag and startup readiness, when the server wired a gate (app/orchestrator/gate.py)."""
    status = getattr(orchestrator, "gate_status", None)
    if status is None:
        return None
    try:
        return status()
    except Exception as exc:  # noqa: BLE001 — health must remain available whatever the gate hits
        return {"error": type(exc).__name__}


def _targeted_status(orchestrator):
    status = getattr(orchestrator, "targeted_status", None)
    if status is None:
        return None
    try:
        return status()
    except Exception as exc:  # noqa: BLE001 — health must remain available during Redis loss
        return {"error": type(exc).__name__}


def _alerts_status(orchestrator):
    """Dependency outage alerts, when the server wired an alert board (app/orchestrator/alerts.py)."""
    status = getattr(orchestrator, "alerts_status", None)
    if status is None:
        return None
    try:
        return status()
    except Exception as exc:  # noqa: BLE001 — health must remain available whatever the board hits
        return {"error": type(exc).__name__}


def health(orchestrator, *, probe_models: bool = False) -> dict:
    cfg = orchestrator.cfg
    q = orchestrator.queue

    models = {
        "everyday": cfg.get("model_name"),
        "vision": cfg.get("vision_model_name"),
        "embedding": cfg.get("embedding_model"),
        "endpoint": cfg.get("model_endpoint"),
        "configured": bool(cfg.get("model_name") and cfg.get("model_endpoint")),
        "reachable": None,  # filled only if probe_models
    }
    services = _cached_service_report(cfg, q)
    # Redis is the critical dependency and the one that can STALL; probe it fresh and bounded every time
    # (a cheap ping when healthy) so a stall is never masked by the 5s service-report cache saying 'active'.
    if cfg.get("queue_backend") == "redis":
        services = {**services, "redis": _redis_probe(q, _where(cfg.get("queue_url")))}
    if "model" in services:
        models["reachable"] = services["model"]["state"] == "active"
    if probe_models:  # pragma: no cover - optional live probe
        models["reachable"] = _probe(cfg)

    last = orchestrator.last_job
    status = "ok"
    if orchestrator.failures > 0:
        status = "degraded"
    module_errors = _capability_module_errors()
    if module_errors:
        status = "degraded"  # an allowlisted agent module didn't load, so its applications are refused
    # An optional service being down costs only its own capability, and that shows on its own card.
    if any(s["state"] != "active" for name, s in services.items() if name != "rendering"):
        status = "degraded"
    if not models["configured"]:
        status = "down"

    runner = getattr(orchestrator, "queue_runner", None)
    # The bounded probe above already told us if Redis is reachable. The queue's own calls below use the
    # shared client, which has no command timeout, so a *stall* would block them indefinitely — skip them
    # when Redis is down so a stall can neither hang nor 500 the health response.
    redis_ok = services.get("redis", {}).get("state") == "active" if "redis" in services else True
    lease_error = None
    lease_held = False
    if redis_ok:
        try:
            lease_held = bool(getattr(q, "lease_held", lambda: False)())
        except Exception as exc:  # noqa: BLE001 — health must remain available during Redis loss
            lease_held = False
            lease_error = f"{type(exc).__name__}: {exc}"
    else:
        lease_error = "redis unavailable"
    policy = runner_policy(cfg, os.environ)
    runner_state = {
        # A request without the acknowledgement is refused: enabled stays false and `enforced` says why.
        "enabled": policy["enabled"],
        "requested": policy["requested"],
        "acknowledged": policy["acknowledged"],
        "enforced": policy["enforced"],
        "running": bool(runner and runner.running),
        "degraded": bool(runner and runner.degraded),
        "consecutive_failures": int(getattr(runner, "consecutive_failures", 0) if runner else 0),
        "last_error": (getattr(runner, "last_error", None) if runner else None) or lease_error,
        "lease_held": lease_held,
    }
    if runner_state["enabled"] and not runner_state["running"]:
        try:
            pending = q.pending()
        except Exception:
            pending = 1  # Redis is unavailable; enabled work cannot be processed.
        if pending > 0:
            status = "unavailable"

    # Live queue counters touch Redis. During a Redis outage/stall they must degrade to a structured
    # snapshot, never bubble a 500 out of /health (health has to stay up to say which dependency is down).
    if redis_ok:
        try:
            queue_report = {
                "pending": q.pending(),
                "processed": getattr(q, "processed", 0),
                "lanes": q.lanes() if hasattr(q, "lanes") else None,
                "statuses": q.status_counts(float(cfg.get("queue_claim_stale_s", 900.0)))
                    if hasattr(q, "status_counts") else None,
            }
        except Exception as exc:  # noqa: BLE001 — Redis faltered mid-report: degrade, do not 500
            # 'processed' is itself a Redis-backed property, so the degraded snapshot must NOT read it.
            queue_report = {"pending": None, "processed": None,
                            "lanes": None, "statuses": None, "error": type(exc).__name__}
            if status == "ok":
                status = "degraded"
    else:
        queue_report = {"pending": None, "processed": None,
                        "lanes": None, "statuses": None, "error": "redis unavailable"}

    # Embedding-dim guard report (computed once at orchestrator startup; see Orchestrator.__init__).
    dim_report = getattr(orchestrator, "_embedding_dim_report", None)

    return {
        "status": status,
        "services": services,
        "models": models,
        "queue": queue_report,
        "queue_runner": runner_state,
        # Targeted HTTP dispatch: jobs this process is running, jobs registered by phase, and
        # whether the reconciler that resolves unowned targeted jobs is alive and current.
        "targeted_dispatch": _targeted_status(orchestrator),
        # Whether new work is admitted right now: maintenance flag and bounded startup readiness.
        "gate": _gate_status(orchestrator),
        # Dependency outages seen by this process: which are active now, and each one's last outage.
        "alerts": _alerts_status(orchestrator),
        "uploads_pending": getattr(orchestrator, "ingest_depth", lambda: 0)(),
        "last_job": {"job_id": last[0], "status": last[1]} if last else None,
        "failures": orchestrator.failures,
        "environment": cfg.get("_environment"),
        "embedding_dim": dim_report,
        "backends": _backends_surface(),
        "capability_module_errors": module_errors,
    }


def _backends_surface() -> dict:
    """Which backends are registered per pluggable kind (the register/make convention). Defensive:
    never lets a surfacing hiccup break the health response."""
    try:
        from app.plugins import available
        return {k: available(k) for k in
                ("llm_transport", "embedding", "vision", "ocr_transport", "rendering", "queue", "tool")}
    except Exception:  # noqa: BLE001
        return {}


def _capability_module_errors() -> list:
    """Allowlisted agent modules that didn't load. Defensive, like _backends_surface."""
    try:
        from app.agents.tasks import module_errors
        return module_errors()
    except Exception:  # noqa: BLE001
        return []


def _probe(cfg: dict) -> Optional[bool]:  # pragma: no cover
    try:
        from openai import OpenAI
        c = OpenAI(base_url=cfg["model_endpoint"], api_key="alis", timeout=8.0, max_retries=0)
        c.models.list()
        return True
    except Exception:
        return False
