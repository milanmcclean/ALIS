"""Health surface — the status the front-end and remote admin read.

Plain control-flow snapshot: models configured?, queue moving?, last job?, anything red? It also asks
each service this node depends on whether it's up, because the admin console runs on another machine
and can't see them for itself. Those checks are short and cached, so polling health stays cheap.
"""
from __future__ import annotations

import os
import threading
import time
from typing import Callable, Optional
from urllib.parse import urlparse

import requests

from app.orchestrator.runner_policy import runner_policy

IMAGE_FLAG = "image_refinement_enabled"  # on hold, it isn't a service this deployment uses
_PROBE_TIMEOUT_S = 2.0          # each HTTP service probe
_PROBE_TTL_S = 5.0              # HTTP service report cache
HEALTH_BUDGET_S = 2.5           # the whole /health response
_REDIS_WAIT_S = 2.0             # how long one request waits for the Redis snapshot
_SCAN_WAIT_S = 0.4              # extra wait for a fresh status scan before serving the last one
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


class _SingleFlight:
    """At most ONE background execution of a probe at a time. A caller waits for it up to a deadline; if the probe is
    still blocked (e.g. on a stalled Redis socket), later callers attach to the same execution instead of starting a
    new one, so blocked threads never accumulate. `last` keeps the last SUCCESSFUL run (value + finish time)."""

    def __init__(self, name: str):
        self.name = name
        self._lock = threading.Lock()
        self._cur: Optional[dict] = None
        self.last: Optional[dict] = None
        self.started_total = 0

    def start(self, fn: Callable[[dict], object]) -> tuple[dict, bool]:
        """Return (execution, joined): joined=True when an unfinished execution already existed."""
        with self._lock:
            cur = self._cur
            if cur is not None and not cur["done"].is_set():
                return cur, True
            cur = {"done": threading.Event(), "started": time.monotonic(), "ok": None, "value": None, "error": None,
                   "progress": {}, "stage": None, "finished": None}
            self._cur = cur
            self.started_total += 1
        threading.Thread(target=self._exec, args=(fn, cur), name=f"alis-health-{self.name}", daemon=True).start()
        return cur, False

    def _exec(self, fn, cur: dict) -> None:
        try:
            cur["value"] = fn(cur)
            cur["ok"] = True
        except Exception as exc:  # noqa: BLE001 — reported by the caller, never raised into /health
            cur["ok"] = False
            cur["error"] = type(exc).__name__
        finally:
            cur["finished"] = time.monotonic()
            cur["done"].set()
            if cur["ok"]:
                with self._lock:
                    self.last = cur

    def in_flight(self) -> bool:
        cur = self._cur
        return bool(cur is not None and not cur["done"].is_set())


_redis_flight = _SingleFlight("redis-snapshot")
_scan_flight = _SingleFlight("status-scan")
_services_flight = _SingleFlight("service-probes")


def _redis_probe(queue, where: str) -> dict:
    """Bounded liveness check via the queue's own pending() (kept for service_report() callers). Single-flight: a
    stalled check is joined, not duplicated, so repeated calls never pile up blocked threads."""
    flight = _probe_flights.setdefault(id(queue), _SingleFlight("redis-probe"))
    cur, _ = flight.start(lambda _c: queue.pending())
    if not cur["done"].wait(_PROBE_TIMEOUT_S):
        return {"state": "down", "detail": f"{where}: stalled (> {_PROBE_TIMEOUT_S:.0f}s)"}
    if cur["ok"]:
        return {"state": "active", "detail": where}
    return {"state": "down", "detail": f"{where}: {cur['error'] or 'error'}"}


_probe_flights: dict = {}


def service_report(cfg: dict, queue) -> dict:
    """The real state of each service this deployment is configured to use. A stub is left out."""
    out = _http_service_report(cfg)
    if cfg.get("queue_backend") == "redis":
        out["redis"] = _redis_probe(queue, _where(cfg.get("queue_url")))
    return out


def _http_service_report(cfg: dict) -> dict:
    """Every non-Redis dependency (HTTP probes, each bounded by _PROBE_TIMEOUT_S)."""
    out: dict = {}
    if cfg.get("model_endpoint"):
        out["model"] = _model_service(cfg.get("model_endpoint"), cfg.get("model_name"))
    if cfg.get("embedding_backend") not in (None, "hash", "stub") and cfg.get("embedding_endpoint"):
        out["embedding"] = _model_service(cfg.get("embedding_endpoint"), cfg.get("embedding_model"))
    if cfg.get("vector_store_backend") == "qdrant":
        out["qdrant"] = _qdrant_service(cfg)
    if cfg.get("vision_backend") == "nemotron_parse" and cfg.get("parse_endpoint"):
        out["ocr"] = _reachable_service(cfg["parse_endpoint"])
    if cfg.get(IMAGE_FLAG) and cfg.get("rendering_backend") in ("flux", "comfyui") and cfg.get("comfyui_endpoint"):
        out["rendering"] = _reachable_service(cfg["comfyui_endpoint"], "/system_stats")
    return out


def _cached_service_report(cfg: dict, queue) -> dict:
    """Kept for callers outside /health (blocking refresh, as before)."""
    with _probe_lock:
        now = time.monotonic()
        if _probe_cache["report"] is None or now - _probe_cache["at"] >= _PROBE_TTL_S:
            _probe_cache.update(report=service_report(cfg, queue), at=now)
        return _probe_cache["report"]


def _services_begin(cfg: dict) -> dict:
    """Start (or join) the HTTP service refresh unless the cached report is younger than _PROBE_TTL_S. Non-blocking,
    so the service probes run in parallel with the Redis snapshot."""
    now = time.monotonic()
    last = _services_flight.last
    if last is not None and now - last["finished"] < _PROBE_TTL_S:
        return {"cached": last}
    cur, joined = _services_flight.start(lambda _c: _http_service_report(cfg))
    return {"cur": cur, "joined": joined, "last": last}


def _services_end(cfg: dict, begun: dict, wait_s: float) -> tuple[dict, dict]:
    """HTTP service report for /health: fresh if cached < TTL or refreshed within wait_s; otherwise the previous report
    marked stale with its age; never a blocking refresh, never 'active' for a service never checked."""
    now = time.monotonic()
    if "cached" in begun:
        last = begun["cached"]
        return last["value"], {"age_s": round(now - last["finished"], 1), "fresh": True}
    cur, last = begun["cur"], begun["last"]
    if cur["done"].wait(max(0.0, wait_s)) and cur["ok"]:
        return cur["value"], {"age_s": 0.0, "fresh": True, "joined": begun["joined"]}
    now = time.monotonic()
    if last is not None:
        stale = {k: dict(v, stale_s=round(now - last["finished"], 1)) for k, v in last["value"].items()}
        return stale, {"age_s": round(now - last["finished"], 1), "fresh": False, "refresh_in_flight_s": round(now - cur["started"], 1)}
    pending = {k: {"state": "unknown", "detail": "first service check still running"} for k in _configured_http_services(cfg)}
    return pending, {"age_s": None, "fresh": False, "refresh_in_flight_s": round(now - cur["started"], 1)}


def _configured_http_services(cfg: dict) -> list:
    names = []
    if cfg.get("model_endpoint"):
        names.append("model")
    if cfg.get("embedding_backend") not in (None, "hash", "stub") and cfg.get("embedding_endpoint"):
        names.append("embedding")
    if cfg.get("vector_store_backend") == "qdrant":
        names.append("qdrant")
    if cfg.get("vision_backend") == "nemotron_parse" and cfg.get("parse_endpoint"):
        names.append("ocr")
    if cfg.get(IMAGE_FLAG) and cfg.get("rendering_backend") in ("flux", "comfyui") and cfg.get("comfyui_endpoint"):
        names.append("rendering")
    return names


def _redis_reads(orchestrator, q) -> Callable[[dict], dict]:
    """Every Redis-dependent read /health makes, cheapest first, recording progress so a stall names its stage."""
    def run(cur: dict) -> dict:
        got = cur["progress"]
        for stage, fn in (
            ("pending", lambda: q.pending()),
            ("lease_held", lambda: bool(getattr(q, "lease_held", lambda: False)())),
            ("processed", lambda: getattr(q, "processed", 0)),
            ("lanes", lambda: q.lanes() if hasattr(q, "lanes") else None),
            ("uploads_pending", lambda: _ingest_depth(orchestrator)),
            ("targeted_dispatch", lambda: _targeted_status(orchestrator)),
        ):
            cur["stage"] = stage
            got[stage] = fn()
        cur["stage"] = None
        return dict(got)
    return run


def _ingest_depth(orchestrator):
    depth = getattr(orchestrator, "ingest_depth", None)
    return depth() if depth is not None else 0     # no ingest lane wired: nothing can be pending in it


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
    t0 = time.monotonic()
    cfg = orchestrator.cfg
    q = orchestrator.queue
    redis_backed = cfg.get("queue_backend") == "redis"

    models = {
        "everyday": cfg.get("model_name"),
        "vision": cfg.get("vision_model_name"),
        "embedding": cfg.get("embedding_model"),
        "endpoint": cfg.get("model_endpoint"),
        "configured": bool(cfg.get("model_name") and cfg.get("model_endpoint")),
        "reachable": None,  # filled only if probe_models
    }

    # 1. Start the Redis snapshot (or join the one still running), then the service probes, then wait — bounded.
    rcur, rjoined = _redis_flight.start(_redis_reads(orchestrator, q))
    begun = _services_begin(cfg)
    rdone = rcur["done"].wait(_REDIS_WAIT_S)
    services, svc_info = _services_end(cfg, begun, max(0.0, HEALTH_BUDGET_S - _SCAN_WAIT_S - (time.monotonic() - t0)))
    services = dict(services)
    where = _where(cfg.get("queue_url"))
    got = dict(rcur["progress"])
    if rdone and rcur["ok"]:
        snap, redis_state, redis_error = rcur["value"], "active", None
    elif rdone:
        snap, redis_state, redis_error = got, "down", rcur["error"]
    else:
        snap = got
        redis_state = "degraded" if "pending" in got else "down"
        redis_error = (f"no reply within {_REDIS_WAIT_S:.1f}s" + (f" (stalled at {rcur['stage']})" if rcur["stage"] else "")
                       + (f"; this read started {time.monotonic() - rcur['started']:.0f}s ago" if rjoined else ""))
    if redis_backed:
        services["redis"] = {"state": redis_state, "detail": where if redis_state == "active" else f"{where}: {redis_error}"}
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

    complete = redis_state == "active" or not redis_backed
    reason = None if complete else f"redis {redis_state}: {redis_error}"
    runner = getattr(orchestrator, "queue_runner", None)
    lease_held = snap.get("lease_held") if ("lease_held" in snap) else None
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
        "last_error": (getattr(runner, "last_error", None) if runner else None) or (None if "lease_held" in snap else reason),
        "lease_held": lease_held,     # null = unknown (Redis not readable), never a guessed False
    }
    pending = snap.get("pending") if "pending" in snap else None
    if runner_state["enabled"] and not runner_state["running"] and (pending is None or pending > 0):
        status = "unavailable"   # enabled work cannot be processed (or its backlog cannot even be read)

    # 2. Queue counters: what this request read; the O(N) status scan only when Redis is answering.
    queue_report = {"pending": pending, "processed": snap.get("processed"), "lanes": snap.get("lanes"), "statuses": None,
                    "state": "ok" if complete else ("partial" if snap else "unavailable")}
    if not complete:
        queue_report["error"] = reason
    scan_info = None
    if complete and hasattr(q, "status_counts"):
        stale_s = float(cfg.get("queue_claim_stale_s", 900.0))
        scur, _ = _scan_flight.start(lambda _c: q.status_counts(stale_s))
        remaining = max(0.0, min(_SCAN_WAIT_S, HEALTH_BUDGET_S - (time.monotonic() - t0)))
        if scur["done"].wait(remaining) and scur["ok"]:
            queue_report["statuses"], scan_info = scur["value"], {"age_s": 0.0}
        elif _scan_flight.last is not None:
            age = round(time.monotonic() - _scan_flight.last["finished"], 1)
            queue_report["statuses"], scan_info = _scan_flight.last["value"], {"age_s": age, "stale": True}
            queue_report["statuses_age_s"] = age
        else:
            scan_info = {"age_s": None, "pending": True}
    if not complete and status == "ok":
        status = "degraded"

    targeted = snap.get("targeted_dispatch") if "targeted_dispatch" in snap else {"registered": None, "error": reason}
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
        "targeted_dispatch": targeted,
        # Whether new work is admitted right now: maintenance flag and bounded startup readiness.
        "gate": _gate_status(orchestrator),
        # Dependency outages seen by this process: which are active now, and each one's last outage.
        "alerts": _alerts_status(orchestrator),
        # Ingest-lane depth (Redis-backed); null when it could not be read in this request.
        "uploads_pending": snap.get("uploads_pending") if "uploads_pending" in snap else None,
        "last_job": {"job_id": last[0], "status": last[1]} if last else None,
        "failures": orchestrator.failures,
        "environment": cfg.get("_environment"),
        "embedding_dim": dim_report,
        "backends": _backends_surface(),
        "capability_module_errors": module_errors,
        "health_probe": {
            "budget_s": HEALTH_BUDGET_S,
            "elapsed_s": round(time.monotonic() - t0, 2),
            "redis_snapshot": {"complete": complete, "joined_running_read": rjoined, "stage": rcur["stage"],
                               "read_age_s": round(time.monotonic() - rcur["started"], 1), "reads_started": _redis_flight.started_total},
            "services": svc_info,
            "status_scan": scan_info,
        },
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
