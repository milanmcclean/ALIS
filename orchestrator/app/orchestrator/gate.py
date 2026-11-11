"""Submission gate: bounded startup readiness and an explicit maintenance flag.

Only the routes that create work ask the gate: ``POST /jobs``, the upload routes that queue a
file, and the resumable-upload opener. Reads, status polls, results, cancels and ``/health`` are
never gated, so a user can always see what happened to work already accepted.

Two independent reasons to refuse new work, checked in this order:

1. **Maintenance.** An operator wrote the flag file (``scripts/maintenance.py on``). New work is
   refused with the operator's reason until the file is removed. Running jobs finish. A flag file
   that exists but can't be read still counts as maintenance: an unreadable operator instruction
   must not silently admit work.
2. **Starting.** Right after the service starts, the model server, the embedding server, the
   vector store and the queue may still be coming up (a reboot brings them up in parallel). Until
   every required dependency answers, new work is refused with a short Retry-After instead of
   being accepted and failing minutes later. The wait is bounded by ``startup_ready_timeout_s``:
   when it elapses the gate opens whatever is still down, and ``/health`` keeps reporting the
   degraded dependency as before. A dependency that is down for good must not hold the whole
   service closed.

Readiness is armed by the service lifespan (``app/server/main.py``). A process that never runs its
lifespan, such as an in-process test client, is gated by the maintenance flag only.
"""
from __future__ import annotations

import json
import os
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional, Sequence

from app.obs import get_logger

_log = get_logger(__name__)

PHASE_INACTIVE = "inactive"                   # lifespan has not armed readiness
PHASE_DISABLED = "disabled"                   # startup_ready_timeout_s is 0: never wait (local development)
PHASE_STARTING = "starting"                   # waiting on required dependencies
PHASE_READY = "ready"                         # every required dependency answered
PHASE_OPEN_AFTER_TIMEOUT = "open_after_timeout"  # the bound elapsed; open with dependencies still down

# Dependencies worth waiting for at startup, when the deployment configures them. OCR and
# rendering are not here: an upload without OCR is refused by its own route, and rendering is
# optional. Overridable with ``startup_required_services`` in the configuration.
DEFAULT_REQUIRED = ("redis", "qdrant", "model", "embedding")

DEFAULT_TIMEOUT_S = 120.0
DEFAULT_INTERVAL_S = 2.0
DEFAULT_FLAG_PATH = "data/maintenance.json"

_RETRY_STARTING_MIN_S, _RETRY_STARTING_MAX_S = 2, 30
_RETRY_MAINTENANCE_DEFAULT_S, _RETRY_MAINTENANCE_MAX_S = 60, 3600


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass(frozen=True)
class Refusal:
    """Why new work is refused right now. ``kind`` is ``maintenance`` or ``starting``."""
    kind: str
    detail: str
    retry_after_s: int


class StartupReadiness:
    """Waits, for a bounded time, until every required dependency answers.

    ``probe`` returns the health module's service report: ``{name: {"state": ...}}``. A dependency
    is waited on while its state is ``down``; a degraded but answering dependency (a yellow vector
    store, say) does not hold the gate, because the service can serve with it.
    """

    def __init__(self, probe: Callable[[], dict], *, required: Sequence[str] = DEFAULT_REQUIRED,
                 timeout_s: float = DEFAULT_TIMEOUT_S, interval_s: float = DEFAULT_INTERVAL_S,
                 clock: Callable[[], float] = time.monotonic, wall: Callable[[], float] = time.time):
        self._probe = probe
        self.required = tuple(required)
        self.timeout_s = max(0.0, float(timeout_s))
        self.interval_s = max(0.05, float(interval_s))
        self._clock = clock
        self._wall = wall
        self._lock = threading.Lock()
        self._phase = PHASE_INACTIVE
        self._waiting_on: list[str] = []
        self._started_at: Optional[float] = None
        self._started_wall: Optional[float] = None
        self._settled_wall: Optional[float] = None
        self._last_error: Optional[str] = None
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    # -- control --------------------------------------------------------------------------------
    def arm(self) -> None:
        """Enter the starting phase. Called once by the lifespan before ``start`` or ``check_now``.

        A bound of zero disables the wait altogether: the phase is ``disabled`` and new work is
        admitted at once. Local development sets that, so a model server that isn't running never
        holds a developer's or a test's submission; a deployment keeps the default bound.
        """
        with self._lock:
            if self._phase != PHASE_INACTIVE:
                return
            self._started_at = self._clock()
            self._started_wall = self._wall()
            if self.timeout_s <= 0:
                self._phase = PHASE_DISABLED
                self._settled_wall = self._started_wall
                return
            self._phase = PHASE_STARTING
            self._waiting_on = list(self.required)

    def start(self) -> None:
        """Arm, then probe in a background thread until ready or until the bound elapses."""
        self.arm()
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="alis-startup-readiness", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        thread = self._thread
        if thread and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=self.interval_s + 1.0)

    def _run(self) -> None:
        while not self._stop.is_set():
            if self.check_now() != PHASE_STARTING:
                return
            self._stop.wait(self.interval_s)

    # -- evaluation -----------------------------------------------------------------------------
    def check_now(self) -> str:
        """One probe, then settle the phase. Returns the phase. Safe to call from tests directly."""
        with self._lock:
            if self._phase != PHASE_STARTING:
                return self._phase
            started_at = self._started_at
        try:
            report = self._probe() or {}
            waiting = [name for name in self.required
                       if isinstance(report.get(name), dict) and report[name].get("state") == "down"]
            error = None
        except Exception as exc:  # noqa: BLE001 — a probe failure keeps the gate closed, never opens it
            waiting = list(self.required)
            error = f"{type(exc).__name__}: {exc}"
        with self._lock:
            if self._phase != PHASE_STARTING:
                return self._phase
            self._waiting_on = waiting
            self._last_error = error
            if not waiting:
                self._phase = PHASE_READY
                self._settled_wall = self._wall()
                _log.info("startup readiness: every required dependency answers")
            elif started_at is not None and self._clock() - started_at >= self.timeout_s:
                self._phase = PHASE_OPEN_AFTER_TIMEOUT
                self._settled_wall = self._wall()
                _log.warning("startup readiness: bound of %.0fs elapsed, opening with %s still down",
                             self.timeout_s, ", ".join(waiting))
            return self._phase

    # -- surface --------------------------------------------------------------------------------
    @property
    def phase(self) -> str:
        with self._lock:
            return self._phase

    @property
    def admitting(self) -> bool:
        return self.phase != PHASE_STARTING

    def remaining_s(self) -> float:
        with self._lock:
            if self._phase != PHASE_STARTING or self._started_at is None:
                return 0.0
            return max(0.0, self.timeout_s - (self._clock() - self._started_at))

    def status(self) -> dict:
        with self._lock:
            out = {
                "phase": self._phase,
                "admitting": self._phase != PHASE_STARTING,
                "required": list(self.required),
                "waiting_on": list(self._waiting_on) if self._phase != PHASE_READY else [],
                "timeout_s": self.timeout_s,
                "since": _iso(self._started_wall) if self._started_wall else None,
                "settled_at": _iso(self._settled_wall) if self._settled_wall else None,
            }
            if self._last_error:
                out["probe_error"] = self._last_error
            return out


class MaintenanceFlag:
    """An operator's instruction to accept no new work, kept as a small JSON file.

    Written and removed by ``scripts/maintenance.py``; read on every submission. The file, not a
    process flag, so it survives a restart and needs no token or HTTP to set.
    """

    def __init__(self, path: Path | str):
        self.path = Path(os.path.expanduser(str(path)))

    def status(self) -> Optional[dict]:
        """``None`` when not in maintenance, else the flag's content. Unreadable content still counts."""
        try:
            raw = self.path.read_text()
        except FileNotFoundError:
            return None
        except OSError as exc:
            return {"active": True, "reason": "maintenance flag present but unreadable",
                    "since": None, "until": None, "by": None, "error": type(exc).__name__}
        try:
            data = json.loads(raw)
            if not isinstance(data, dict):
                raise ValueError("flag is not an object")
        except ValueError as exc:
            return {"active": True, "reason": "maintenance flag present but malformed",
                    "since": None, "until": None, "by": None, "error": type(exc).__name__}
        reason = str(data.get("reason") or "").strip() or "maintenance"
        return {"active": True, "reason": reason, "since": data.get("since"), "until": data.get("until"),
                "by": data.get("by")}

    def set(self, reason: str, *, by: Optional[str] = None, until: Optional[str] = None) -> dict:
        reason = (reason or "").strip()
        if not reason:
            raise ValueError("a maintenance flag needs a reason")
        if until is not None:
            datetime.fromisoformat(until)  # validate; stored as given
        data = {"reason": reason, "since": _now_iso(), "until": until, "by": by}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_text(json.dumps(data, indent=2) + "\n")
        os.replace(tmp, self.path)
        return data

    def clear(self) -> bool:
        try:
            self.path.unlink()
            return True
        except FileNotFoundError:
            return False

    def retry_after_s(self, status: dict) -> int:
        until = status.get("until")
        if until:
            try:
                target = datetime.fromisoformat(str(until))
                if target.tzinfo is None:
                    target = target.replace(tzinfo=timezone.utc)
                remaining = (target - datetime.now(timezone.utc)).total_seconds()
                return int(min(_RETRY_MAINTENANCE_MAX_S, max(5, remaining)))
            except ValueError:
                pass
        return _RETRY_MAINTENANCE_DEFAULT_S


class SubmissionGate:
    """Combines the maintenance flag and startup readiness into one admission decision."""

    def __init__(self, readiness: Optional[StartupReadiness], maintenance: Optional[MaintenanceFlag]):
        self.readiness = readiness
        self.maintenance = maintenance

    def start(self) -> None:
        if self.readiness:
            self.readiness.start()

    def stop(self) -> None:
        if self.readiness:
            self.readiness.stop()

    def refusal(self) -> Optional[Refusal]:
        if self.maintenance:
            flag = self.maintenance.status()
            if flag:
                detail = (f"The compute node is in maintenance: {flag['reason']}. "
                          "New work isn't accepted until it finishes; work already running completes.")
                return Refusal("maintenance", detail, self.maintenance.retry_after_s(flag))
        if self.readiness and not self.readiness.admitting:
            waiting = self.readiness.status()["waiting_on"]
            names = ", ".join(waiting) if waiting else "its dependencies"
            retry = int(min(_RETRY_STARTING_MAX_S, max(_RETRY_STARTING_MIN_S, self.readiness.remaining_s())))
            return Refusal("starting", f"The compute node is starting and waiting on {names}. Try again shortly.", retry)
        return None

    def status(self) -> dict:
        flag = self.maintenance.status() if self.maintenance else None
        readiness = self.readiness.status() if self.readiness else None
        refusal = self.refusal()
        return {
            "admitting": refusal is None,
            "refusing": refusal.kind if refusal else None,
            "readiness": readiness,
            "maintenance": flag,
        }


_PROJECT_ROOT = Path(__file__).resolve().parents[2]


def maintenance_flag_for(cfg: dict) -> MaintenanceFlag:
    """The flag file `maintenance_flag_path` names. A relative path is resolved against the project
    root, like the loader resolves `paths:`, so the service and `scripts/maintenance.py` agree."""
    raw = Path(os.path.expanduser(str(cfg.get("maintenance_flag_path") or DEFAULT_FLAG_PATH)))
    return MaintenanceFlag(raw if raw.is_absolute() else _PROJECT_ROOT / raw)


def build_gate(cfg: dict, probe: Callable[[], dict]) -> SubmissionGate:
    """The gate a deployment's configuration describes. Every key has a default."""
    required = cfg.get("startup_required_services")
    if not isinstance(required, (list, tuple)) or not required:
        required = DEFAULT_REQUIRED
    readiness = StartupReadiness(
        probe,
        required=[str(name) for name in required],
        timeout_s=float(cfg.get("startup_ready_timeout_s", DEFAULT_TIMEOUT_S)),
        interval_s=float(cfg.get("startup_probe_interval_s", DEFAULT_INTERVAL_S)),
    )
    return SubmissionGate(readiness, maintenance_flag_for(cfg))
