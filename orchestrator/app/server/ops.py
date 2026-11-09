"""The compute node's side of the admin console: named services, fixed commands, nothing else.

Same discipline as the front end's adminsvc: a service key is looked up in a fixed table from the deployment's config
(`ops_units`, key -> systemd unit), and anything else is refused before any command exists. No caller's string ever
reaches a command line, and there's no shell. Behind the service token, like every route here.
"""
from __future__ import annotations

import logging
import subprocess
import threading
import time

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

_log = logging.getLogger("alis.ops")
MAX_LOG_LINES = 500
DEFAULT_UNITS = {"orchestrator": "alis-orchestrator"}


def _run(argv: list, timeout: float = 20.0) -> tuple:
    p = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)  # noqa: S603 - fixed argv, no shell
    return p.returncode, p.stdout, p.stderr


class RestartBody(BaseModel):
    service: str


def make_ops_router(cfg: dict, run=_run) -> APIRouter:
    router = APIRouter()
    units = dict(cfg.get("ops_units") or DEFAULT_UNITS)
    self_unit = units.get("orchestrator")

    def unit_of(key: str) -> str:
        if key not in units:
            raise HTTPException(400, "That isn't a service this node manages.")
        return units[key]

    @router.get("/ops/services")
    def services() -> dict:
        out = []
        for key, unit in units.items():
            try:
                _, state, _ = run(["systemctl", "is-active", unit])
            except Exception:  # noqa: BLE001
                state = "unknown"
            out.append({"key": key, "unit": unit, "state": (state or "").strip() or "unknown"})
        return {"services": out}

    @router.get("/ops/logs")
    def logs(service: str, lines: int = 100) -> dict:
        unit = unit_of(service)
        n = max(1, min(int(lines), MAX_LOG_LINES))
        code, out, err = run(["journalctl", "-u", unit, "-n", str(n), "--no-pager", "--output", "short-iso"], 30.0)
        return {"unit": unit, "lines": [ln for ln in (out if code == 0 else "").splitlines() if ln.strip()][-n:],
                "note": "" if code == 0 else f"journal not readable: {(err or '').strip()[:200]}"}

    @router.post("/ops/restart")
    def restart(body: RestartBody) -> dict:
        unit = unit_of(body.service)
        argv = ["sudo", "-n", "systemctl", "restart", unit]
        if unit == self_unit:
            # Restarting itself would cut this answer off, so answer first.
            def later() -> None:
                time.sleep(1.5)
                run(argv, 60.0)
            threading.Thread(target=later, daemon=True).start()
            return {"unit": unit, "ok": True, "detail": "Restarting. It'll be back in a few seconds."}
        code, out, err = run(argv, 120.0)
        return {"unit": unit, "ok": code == 0, "detail": (out or err or "").strip()[:500] or ("restarted" if code == 0 else f"exit code {code}")}

    return router
