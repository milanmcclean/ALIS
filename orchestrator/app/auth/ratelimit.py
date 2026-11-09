"""In-memory sliding-window rate limiter for the service boundary.

No external store, no egress — deliberately mirrors the BFF's authpolicy.RateLimiter
(alis-frontend/app-ui/server/authpolicy.py) so both ends of the boundary throttle the same
way, and so enforcement does not depend on Redis being up.

THREAD-SAFE ON PURPOSE: FastAPI runs sync endpoints in a worker threadpool, so these are
called concurrently. Every mutation is under a lock, and check_and_record() is atomic — a
separate check() then record() would race and admit max+1 under concurrency.

Uses time.monotonic(), not wall clock, so an NTP step or a manual clock change cannot widen
a window or freeze a limiter open.
"""
from __future__ import annotations

import threading
import time
from collections import deque

# Defensive bound on distinct keys. With the nftables rule in place only the BFF reaches
# :8200, so this should never be approached; it exists so a hostile scanner cannot grow the
# dict without limit if the boundary is ever run without Layer 1.
_MAX_KEYS = 4096


class RateLimiter:
    """Sliding window: at most `max_events` events per `window_seconds`, per key."""

    def __init__(self, max_events: int, window_seconds: float):
        self.max_events = int(max_events)
        self.window = float(window_seconds)
        self._hits: dict[str, deque] = {}
        self._lock = threading.Lock()

    # --- internals (all callers already hold the lock) ------------------------
    def _prune_locked(self, key: str, now: float) -> deque:
        dq = self._hits.get(key)
        if dq is None:
            return deque()
        cutoff = now - self.window
        while dq and dq[0] <= cutoff:
            dq.popleft()
        if not dq:
            self._hits.pop(key, None)   # keep the dict from growing on idle keys
        return dq

    # --- public API (mirrors the BFF's limiter) -------------------------------
    def check(self, key: str) -> bool:
        """True if another event would be allowed right now. Does NOT record."""
        with self._lock:
            return len(self._prune_locked(key, time.monotonic())) < self.max_events

    def record(self, key: str) -> None:
        """Record an event against `key`."""
        with self._lock:
            now = time.monotonic()
            self._prune_locked(key, now)
            if key not in self._hits:
                if len(self._hits) >= _MAX_KEYS:
                    # Shed the emptiest keys rather than grow without bound.
                    for k in [k for k, v in self._hits.items() if not v][:64]:
                        self._hits.pop(k, None)
                self._hits[key] = deque()
            self._hits[key].append(now)

    def check_and_record(self, key: str) -> bool:
        """Atomically: allowed? -> record and return True; else return False.

        Use this for throttling. check() then record() is a TOCTOU race that lets concurrent
        requests slip past the cap.
        """
        with self._lock:
            now = time.monotonic()
            dq = self._prune_locked(key, now)
            if len(dq) >= self.max_events:
                return False
            if key not in self._hits:
                self._hits[key] = dq if dq else deque()
            self._hits[key].append(now)
            return True

    def retry_after(self, key: str) -> int:
        """Whole seconds until the oldest event leaves the window (>=1 when limited)."""
        with self._lock:
            now = time.monotonic()
            dq = self._prune_locked(key, now)
            if len(dq) < self.max_events:
                return 0
            return max(1, int(self.window - (now - dq[0])) + 1)

    def reset(self, key: str) -> None:
        """Clear a key's history — e.g. after a SUCCESSFUL auth."""
        with self._lock:
            self._hits.pop(key, None)
