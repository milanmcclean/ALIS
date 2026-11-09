"""Admin/dev console service primitives — SCOPED debugging, NO arbitrary execution.

The security keystone (same discipline as the web-search airlock): the console can restart a
NAMED service from a fixed allowlist and read NAMED log/state sources — it can NOT run an
arbitrary command, and there is no code path from a request to a shell. Every subprocess call
here is a FIXED argv list (never shell=True, never a user-supplied string); the only user input
is a service KEY that is validated against an allowlist dict before anything runs.

Pure-ish + unit-testable: the command RUNNER is injectable (run_fn) so tests assert the allowlist
+ refusal logic with NO real subprocess. Network: NONE (subprocess to local systemctl/journalctl
only; no sockets, no outbound).
"""
from __future__ import annotations

import shutil
import subprocess
from typing import Callable, Dict, List, Tuple

# ── the fixed allowlists (the ONLY services/logs the console can touch) ───────
# key -> systemd unit. A request naming anything not here is refused before any exec.
RESTARTABLE: Dict[str, str] = {
    "orchestrator": "alis-orchestrator",
    "bff": "alis-uiapi",
    "frontend": "alis-frontend",
}
# key -> systemd unit whose journal may be read (read-only). Same fixed set.
LOG_SOURCES: Dict[str, str] = dict(RESTARTABLE)

LOCAL_PORTS: Dict[str, str] = {"orchestrator": "8200", "bff": "8250", "frontend": "5174"}

MAX_LOG_LINES = 500


class NotAllowlisted(Exception):
    """A requested service/log key is not on the fixed allowlist — refused, no exec."""


def _systemctl_present() -> bool:
    """Is a real systemctl on PATH? On the front-end PC (Windows + WSL2) systemd may be absent,
    and even where present the Spark-owned units (alis-orchestrator) do not exist locally.
    Cross-machine: when the console runs REMOTE from the box that owns a
    unit, degrade with a LEGIBLE message instead of surfacing a raw FileNotFoundError repr from an
    attempted exec. This changes nothing on the Spark, where systemctl is present."""
    return shutil.which("systemctl") is not None


def _default_runner(argv: List[str], timeout: float = 20.0) -> Tuple[int, str, str]:
    """Run a FIXED argv list (no shell). Returns (returncode, stdout, stderr)."""
    p = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)  # noqa: S603
    return p.returncode, p.stdout, p.stderr


def restart_service(key: str, *, run_fn: Callable[..., Tuple[int, str, str]] = _default_runner) -> dict:
    """Restart a NAMED service from RESTARTABLE. `key` MUST be an allowlist key — it is never
    interpolated into a shell and never used except to look up a hard-coded unit name. Anything
    else raises NotAllowlisted (no subprocess runs)."""
    if key not in RESTARTABLE:
        raise NotAllowlisted(f"{key!r} is not a restartable service")
    unit = RESTARTABLE[key]                       # hard-coded unit name, not user input
    if not _systemctl_present():
        return {"service": key, "unit": unit, "ok": False,
                "detail": f"systemctl not available on this host — {unit} is not managed here "
                          "(the orchestrator runs on the Spark; restart it there)."}
    argv = ["sudo", "-n", "systemctl", "restart", unit]   # FIXED argv; no shell, no concatenation
    try:
        rc, out, err = run_fn(argv)
    except Exception as e:  # noqa: BLE001
        return {"service": key, "unit": unit, "ok": False, "detail": f"exec error: {e!r}"}
    return {"service": key, "unit": unit, "ok": rc == 0,
            "detail": (out or err or "").strip()[:500] or ("restarted" if rc == 0 else f"rc={rc}")}


def service_status(key: str, *, run_fn: Callable[..., Tuple[int, str, str]] = _default_runner) -> str:
    """`systemctl is-active <unit>` for an allowlisted service (no sudo needed). Returns the
    state string ('active'/'inactive'/'failed'/'unknown')."""
    unit = RESTARTABLE.get(key)
    if not unit:
        return "unknown"
    if not _systemctl_present():
        return "unmanaged-here"   # not this host's unit (e.g. orchestrator on the Spark)
    try:
        _, out, _ = run_fn(["systemctl", "is-active", unit])
        return (out or "").strip() or "unknown"
    except Exception:  # noqa: BLE001
        return "unknown"


def tail_log(key: str, lines: int = 100, *,
             run_fn: Callable[..., Tuple[int, str, str]] = _default_runner) -> dict:
    """Read-only tail of a NAMED service journal. `key` must be allowlisted; `lines` is clamped.
    No path is ever taken from the caller — the unit is looked up from LOG_SOURCES, so there is
    no path-traversal surface."""
    if key not in LOG_SOURCES:
        raise NotAllowlisted(f"{key!r} is not a readable log source")
    n = max(1, min(int(lines), MAX_LOG_LINES))
    unit = LOG_SOURCES[key]
    if not _systemctl_present():
        return {"service": key, "unit": unit, "lines": [],
                "note": f"journal unavailable on this host — {unit} is not managed here "
                        "(its journal lives on the box that runs it, e.g. the Spark)."}
    argv = ["journalctl", "-u", unit, "-n", str(n), "--no-pager", "--output", "short-iso"]
    try:
        rc, out, err = run_fn(argv)
    except Exception as e:  # noqa: BLE001
        return {"service": key, "unit": unit, "lines": [], "note": f"log read unavailable: {e!r}"}
    text = out if rc == 0 else (err or out)
    body = [ln for ln in (text or "").splitlines() if ln.strip()]
    note = "" if rc == 0 else "journal not readable for this user (deploy: add operator to systemd-journal)"
    return {"service": key, "unit": unit, "lines": body[-n:], "note": note}


def _unit_here(unit: str, run_fn: Callable[..., Tuple[int, str, str]]) -> bool:
    """Is this unit installed on this host? The orchestrator's isn't, on a separate front-end PC."""
    if not _systemctl_present():
        return False
    try:
        _, out, _ = run_fn(["systemctl", "show", unit, "-p", "LoadState", "--value"])
        return (out or "").strip() == "loaded"
    except Exception:  # noqa: BLE001
        return False


def restartable_here(*, run_fn: Callable[..., Tuple[int, str, str]] = _default_runner) -> List[str]:
    """The named services this host can actually restart."""
    return [key for key, unit in RESTARTABLE.items() if _unit_here(unit, run_fn)]


def system_state(*, run_fn: Callable[..., Tuple[int, str, str]] = _default_runner) -> dict:
    """Read-only snapshot of THIS host for the debug view: its own services and ports. What runs on the
    compute node comes from the orchestrator's health report instead, because a local check can't see it.
    No network egress (ss reads local sockets)."""
    services = {key: service_status(key, run_fn=run_fn) for key in restartable_here(run_fn=run_fn)}
    ports: dict[str, bool] = {}
    if shutil.which("ss"):
        try:
            _, out, _ = run_fn(["ss", "-ltn"])
            listening = out or ""
            for label, port in LOCAL_PORTS.items():
                if label in services:
                    ports[label] = f":{port} " in listening or f":{port}\n" in listening
        except Exception:  # noqa: BLE001
            ports = {}
    return {"services": services, "ports_listening": ports}
