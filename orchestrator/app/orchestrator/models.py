"""The local models this node has, what's loaded, and whether another can load without running out of memory.

This is one machine with finite memory, shared by everyone. So a model is only offered, loaded, or run when it fits:
what's free now, plus what's held by loaded models the server will evict, must cover the model and a reserve. The
OCR model and everything else on the box stay out of that sum, so they're protected by it.

Ollama loads a model on first use and drops one that's been idle, so a job running on a model nobody has used lately
waits for the load. That's why the load is timed and shown.
"""
from __future__ import annotations

import threading
import time
import os
from typing import Optional

import requests
from urllib.parse import urlparse

from app.agents.core.base import resolve_tier

RESERVE_GB = 8.0
LOAD_FACTOR = 1.25          # a loaded model takes more than its file: context and caches
LOAD_TIMEOUT_S = 300.0
_NOT_CHAT = ("bert",)       # embedding families can't answer a question
_VISION = ("vl", "vision", "llava")
_load_lock = threading.Lock()
_last_load: dict = {}


class ModelUnavailable(Exception):
    """Why a model can't be used right now. Safe to show the user."""


def _base(cfg: dict) -> str:
    return str(cfg.get("model_endpoint") or "").rstrip("/").removesuffix("/v1")


def memory_gb() -> tuple:
    """(total, available), from the kernel."""
    info = {}
    try:
        with open("/proc/meminfo", encoding="utf-8") as f:
            for line in f:
                key, _, rest = line.partition(":")
                info[key] = int(rest.split()[0]) / (1024 * 1024)
        return info["MemTotal"], info["MemAvailable"]
    except (FileNotFoundError, KeyError):
        # macOS/BSD test and developer hosts do not expose Linux procfs.  sysconf is
        # read-only and keeps the admission check real on those hosts too.
        page = int(os.sysconf("SC_PAGE_SIZE"))
        total = int(os.sysconf("SC_PHYS_PAGES")) * page / (1024 ** 3)
        try:
            available = int(os.sysconf("SC_AVPHYS_PAGES")) * page / (1024 ** 3)
        except (ValueError, OSError):
            # Some BSDs expose physical size but not an available-pages counter.
            available = total
        return total, available


def inventory(cfg: dict, memory=memory_gb) -> dict:
    """Every chat-capable model installed, whether it fits, and what's loaded."""
    base = _base(cfg)
    def asked(path: str) -> list:
        res = requests.get(f"{base}{path}", timeout=10)
        res.raise_for_status()  # a server in trouble isn't a server with no models
        return res.json().get("models", [])

    tags = asked("/api/tags")
    loaded = {m["name"]: m for m in asked("/api/ps")}
    total, available = memory()
    evictable = sum(m.get("size", 0) for m in loaded.values()) / 1e9
    models = []
    for m in tags:
        details = m.get("details") or {}
        family = str(details.get("family") or "")
        if any(k in family for k in _NOT_CHAT):
            continue
        size = m.get("size", 0) / 1e9
        need = size * LOAD_FACTOR
        is_loaded = m["name"] in loaded
        models.append({
            "name": m["name"], "family": family, "parameters": details.get("parameter_size"),
            "quantization": details.get("quantization_level"), "size_gb": round(size, 1), "needs_gb": round(need, 1),
            "vision": any(k in family for k in _VISION), "loaded": is_loaded,
            "fits_ever": need + RESERVE_GB <= total,
            "fits_now": is_loaded or need + RESERVE_GB <= available + evictable,
            "last_load_seconds": _last_load.get(m["name"]),
        })
    report = {"models": models, "memory_total_gb": round(total, 1), "memory_available_gb": round(available, 1), "default": cfg.get("model_name")}
    try:
        report["routing"] = routing_status(cfg, models)
    except Exception as error:  # noqa: BLE001 — status enrichment must not hide installed models
        report["routing"] = {}
        report["routing_error"] = type(error).__name__
    return report


def _service_kind(endpoint: str, cfg: dict) -> str:
    """Classify a configured endpoint without treating its port as a model identity.

    Ollama is identified by the endpoint that owns its native /api/tags route. A
    conventional vLLM :8000 endpoint is reported as vLLM for status purposes only;
    the served model name is still taken from configuration or the /models response.
    """
    port = urlparse(endpoint).port
    if port == 8000:
        return "vllm"
    normalized = endpoint.rstrip("/").removesuffix("/v1")
    return "ollama" if normalized == _base(cfg).rstrip("/") else "openai_compatible"


def routing_status(cfg: dict, ollama_models: Optional[list[dict]] = None) -> dict:
    """Report configured, installed, available, and resident state per model tier.

    Presence in a manifest is not enough to claim availability. Ollama tags prove
    installed and /api/ps proves residency; vLLM /models proves an active served
    model. Probe failures remain explicit and never become ``available``.
    """
    ollama_known = ollama_models is not None
    rows = {row.get("name"): row for row in (ollama_models or [])}
    loaded_names: set[str] = set()
    base = _base(cfg)
    if rows:
        try:
            loaded_names = {row.get("name") for row in requests.get(f"{base}/api/ps", timeout=10).json().get("models", [])}
        except requests.RequestException:
            loaded_names = set()
    result = {}
    for tier in ("everyday", "heavy", "vision"):
        endpoint, model = resolve_tier(cfg, tier)
        endpoint = str(endpoint or "").rstrip("/")
        item = {"tier": tier, "endpoint": endpoint, "model": model,
                "service": _service_kind(endpoint, cfg), "installed": None,
                "available": False, "resident": False, "state": "unreachable"}
        if not endpoint or not model:
            item["state"] = "unconfigured"
            result[tier] = item
            continue
        if item["service"] == "ollama" and endpoint.removesuffix("/v1") == base:
            row = rows.get(model)
            if row is not None:
                item.update(installed=True, available=True, resident=model in loaded_names,
                            state="resident" if model in loaded_names else "available")
            elif ollama_known:
                item.update(installed=False, state="unavailable")
            result[tier] = item
            continue
        try:
            response = requests.get(f"{endpoint}/models", timeout=2)
            response.raise_for_status()
            served = {entry.get("id") for entry in response.json().get("data", [])}
            item["available"] = model in served
            item["resident"] = model in served
            item["state"] = "resident" if model in served else "unavailable"
        except requests.Timeout:
            item["state"] = "timeout"
        except requests.ConnectionError:
            item["state"] = "unreachable"
        except requests.HTTPError as error:
            item["state"] = "not_running" if error.response is not None and error.response.status_code == 404 else "faulted"
        except (ValueError, TypeError, AttributeError):
            item["state"] = "faulted"
        result[tier] = item
    return result


def require_fits(cfg: dict, name: str, memory=memory_gb) -> dict:
    """The model's row if it's installed and fits right now, or ModelUnavailable saying why not."""
    try:
        rows = inventory(cfg, memory=memory)["models"]
    except requests.RequestException as e:
        raise ModelUnavailable("The model server isn't answering.") from e
    row = next((m for m in rows if m["name"] == name), None)
    if row is None:
        raise ModelUnavailable(f"{name} isn't a model this node has.")
    if not row["fits_now"]:
        raise ModelUnavailable(f"{name} needs about {row['needs_gb']} GB, and this node doesn't have that free right now.")
    return row


def load(cfg: dict, name: str, memory=memory_gb) -> dict:
    """Load a model now, one at a time, and say how long it took. Nothing loads unless it fits."""
    with _load_lock:
        row = require_fits(cfg, name, memory=memory)
        started = time.monotonic()
        try:
            res = requests.post(f"{_base(cfg)}/api/generate", json={"model": name, "prompt": "", "stream": False}, timeout=LOAD_TIMEOUT_S)
            res.raise_for_status()
        except requests.RequestException as e:
            raise ModelUnavailable(f"{name} didn't load: {type(e).__name__}") from e
        seconds = round(time.monotonic() - started, 1)
        reported = (res.json() or {}).get("load_duration")
        was_loaded = row["loaded"]
        if not was_loaded:
            _last_load[name] = seconds
        return {"model": name, "seconds": seconds, "already_loaded": was_loaded,
                "load_seconds": round(reported / 1e9, 1) if reported else None}


def unload(cfg: dict, name: str, memory=memory_gb) -> dict:
    """Unload a resident model now (Ollama keep_alive=0). One at a time. Never deletes weights; the
    model stays installed and can be loaded again. Residency is confirmed from /api/ps, not assumed."""
    with _load_lock:
        try:
            rows = inventory(cfg, memory=memory)["models"]
        except requests.RequestException as e:
            raise ModelUnavailable("The model server isn't answering.") from e
        row = next((m for m in rows if m["name"] == name), None)
        if row is None:
            raise ModelUnavailable(f"{name} isn't a model this node has.")
        if not row["loaded"]:
            return {"model": name, "already_unloaded": True, "resident": False}
        try:
            res = requests.post(f"{_base(cfg)}/api/generate",
                                json={"model": name, "prompt": "", "keep_alive": 0, "stream": False},
                                timeout=LOAD_TIMEOUT_S)
            res.raise_for_status()
        except requests.RequestException as e:
            raise ModelUnavailable(f"{name} didn't unload: {type(e).__name__}") from e
        # Residency is read back, not assumed. If it can't be read, say so (None) rather than report the
        # model gone: the caller then treats the unload as requested, not confirmed.
        try:
            ps = requests.get(f"{_base(cfg)}/api/ps", timeout=10)
            ps.raise_for_status()
            loaded = {m.get("name") for m in ps.json().get("models", [])}
        except (requests.RequestException, ValueError, AttributeError):
            return {"model": name, "already_unloaded": False, "resident": None}
        return {"model": name, "already_unloaded": False, "resident": name in loaded}


def choice_for(cfg: dict, name: Optional[str]) -> Optional[str]:
    """The model a job may run on. Refuses rather than risk a job running the box out of memory."""
    if not name:
        return None
    require_fits(cfg, name)
    return name
