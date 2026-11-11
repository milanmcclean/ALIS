"""Dependency outage alerts.

A dependency's availability is observed wherever the process already touches it: the process heartbeat
writes to Redis every couple of seconds, and each attempt is an observation. This module turns those
observations into transitions, and a transition into exactly one alert: a structured line on the
``alis.alerts`` logger (``ALERT redis outage began`` at ERROR, ``ALERT redis outage ended after N s`` at
WARNING), which the journal keeps. Nothing is logged per failure, so an outage of an hour is two lines, not
two thousand. The current state and the last outage are reported on ``/health`` under ``alerts``.

A single failed observation is not an outage: ``confirm_after`` consecutive failures are, and the outage is
dated from the first of them. A recovery is immediate.
"""
from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timezone
from typing import Callable, Iterable, Optional

log = logging.getLogger("alis.alerts")

STATE_UNKNOWN = "unknown"
STATE_UP = "up"
STATE_DOWN = "down"


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class OutageTracker:
    """One dependency's availability, from a stream of ok/failed observations."""

    def __init__(self, name: str, *, confirm_after: int = 2, clock: Callable[[], float] = time.time,
                 logger: logging.Logger = log) -> None:
        self.name = name
        self.confirm_after = max(1, int(confirm_after))
        self._clock, self._log = clock, logger
        self._lock = threading.Lock()
        self.state = STATE_UNKNOWN
        self.since: Optional[float] = None          # when the current state began
        self.detail: Optional[str] = None           # the last failure's detail while down
        self.consecutive_failures = 0
        self._streak_began: Optional[float] = None  # first failure of the current streak
        self.outages = 0
        self.last_outage: Optional[dict] = None

    def observe(self, ok: bool, detail: Optional[str] = None) -> Optional[dict]:
        """Record one observation. Returns the transition event when there is one, else None."""
        now = self._clock()
        with self._lock:
            if ok:
                return self._observe_ok(now)
            return self._observe_failure(now, detail)

    def _observe_ok(self, now: float) -> Optional[dict]:
        self.consecutive_failures = 0
        self._streak_began = None
        self.detail = None
        if self.state == STATE_DOWN:
            began = self.since or now
            duration = round(now - began, 1)
            self.last_outage = {"began": _iso(began), "ended": _iso(now), "duration_s": duration,
                                "detail": (self.last_outage or {}).get("detail")}
            self.state, self.since = STATE_UP, now
            event = {"event": "outage_ended", "dependency": self.name, "duration_s": duration}
            self._log.warning("ALERT %s outage ended after %s s", self.name, duration)
            return event
        if self.state == STATE_UNKNOWN:
            self.state, self.since = STATE_UP, now
            self._log.info("%s reachable", self.name)
            return {"event": "up", "dependency": self.name}
        return None

    def _observe_failure(self, now: float, detail: Optional[str]) -> Optional[dict]:
        self.consecutive_failures += 1
        self.detail = detail
        if self._streak_began is None:
            self._streak_began = now
        if self.state == STATE_DOWN or self.consecutive_failures < self.confirm_after:
            return None
        began = self._streak_began
        self.state, self.since = STATE_DOWN, began
        self.outages += 1
        self.last_outage = {"began": _iso(began), "ended": None, "duration_s": None, "detail": detail}
        self._log.error("ALERT %s outage began at %s after %d consecutive failures: %s",
                        self.name, _iso(began), self.consecutive_failures, detail or "no detail")
        return {"event": "outage_began", "dependency": self.name, "began": _iso(began), "detail": detail}

    def status(self) -> dict:
        with self._lock:
            now = self._clock()
            return {
                "state": self.state,
                "since": _iso(self.since) if self.since is not None else None,
                "down_for_s": round(now - self.since, 1) if self.state == STATE_DOWN and self.since is not None else None,
                "consecutive_failures": self.consecutive_failures,
                "detail": self.detail,
                "outages": self.outages,
                "last_outage": dict(self.last_outage) if self.last_outage else None,
            }


class AlertBoard:
    """The named trackers one process keeps, and the shape ``/health`` reports."""

    def __init__(self, names: Iterable[str] = ("redis",), **tracker_kwargs) -> None:
        self.trackers = {name: OutageTracker(name, **tracker_kwargs) for name in names}

    def observe(self, name: str, ok: bool, detail: Optional[str] = None) -> Optional[dict]:
        return self.trackers[name].observe(ok, detail)

    def observe_heartbeat(self, ok: bool, error: Optional[str]) -> None:
        """The process heartbeat is the Redis write path, so each beat is a Redis observation. A board
        without a redis tracker (an in-memory queue) has nothing to observe."""
        if "redis" in self.trackers:
            self.observe("redis", ok, error)

    def active(self) -> list[str]:
        return sorted(name for name, t in self.trackers.items() if t.state == STATE_DOWN)

    def status(self) -> dict:
        return {"active": self.active(), **{name: t.status() for name, t in self.trackers.items()}}
