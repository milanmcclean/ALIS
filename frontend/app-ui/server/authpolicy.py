"""Auth policy primitives — pure, no I/O, no network (sealed posture).

  * validate_password() — the password policy (length + trivial-password rejection).
  * LOGIN_LIMITS        — how many failed sign-ins each scope allows. store.py keeps the count.
  * RateLimiter         — an in-memory sliding-window limiter, for admin actions.
"""
from __future__ import annotations

import time
from collections import deque
from dataclasses import dataclass, field
from typing import Callable, Deque, Dict


# ── password policy ──────────────────────────────────────────────────────────
MIN_PASSWORD_LEN = 10

# A small denylist of obviously-trivial passwords. NOT a substitute for length/entropy —
# just a cheap reject of the worst offenders. (No network, no big wordlist.)
_TRIVIAL = {
    "password", "passw0rd", "password1", "12345678", "123456789", "1234567890",
    "qwertyuiop", "letmein", "changeme", "welcome", "admin123", "iloveyou",
    "alis", "alis", "member", "00000000", "abc12345",
}


class WeakPassword(ValueError):
    """Raised when a password fails the policy. Message is safe to show the user."""


def validate_password(password: str, *, email: str = "") -> None:
    """Raise WeakPassword if the password is unacceptable; return None if it passes.

    Policy (sensible defaults — adjust here if the brief pins different params):
      - at least MIN_PASSWORD_LEN characters
      - not all the same character; not purely numeric
      - not in the trivial denylist
      - not equal to (or trivially derived from) the email local-part
    """
    pw = password or ""
    if len(pw) < MIN_PASSWORD_LEN:
        raise WeakPassword(f"Password must be at least {MIN_PASSWORD_LEN} characters.")
    if pw.lower() in _TRIVIAL:
        raise WeakPassword("That password is too common — choose something less guessable.")
    if len(set(pw)) == 1:
        raise WeakPassword("Password cannot be a single repeated character.")
    if pw.isdigit():
        raise WeakPassword("Password cannot be all numbers.")
    local = (email or "").split("@", 1)[0].strip().lower()
    if local and len(local) >= 3 and pw.lower() in (local, local + "123", local + "1234"):
        raise WeakPassword("Password is too close to your email — choose something different.")


# ── sign-in limits ───────────────────────────────────────────────────────────
# (failures, seconds) per scope. The counts live in the database, so a restart doesn't clear them.
#   pair:    one source guessing at one account. Stops a guesser early, and locks out only that source.
#   account: one account from anywhere. Stops a guesser moving between addresses.
#   source:  one address across accounts. Stops trying one password against many names.
LOGIN_LIMITS = {"pair": (5, 900.0), "account": (20, 900.0), "source": (30, 900.0)}


# ── rate limiter ─────────────────────────────────────────────────────────────
@dataclass
class RateLimiter:
    """Sliding-window limiter keyed by an arbitrary string (e.g. ip|identifier). In-memory,
    per-process. `clock` is injectable for deterministic tests."""
    max_attempts: int = 5
    window_seconds: float = 900.0  # 15 minutes
    clock: Callable[[], float] = time.monotonic
    _hits: Dict[str, Deque[float]] = field(default_factory=dict)

    def _prune(self, key: str, now: float) -> Deque[float]:
        dq = self._hits.setdefault(key, deque())
        cutoff = now - self.window_seconds
        while dq and dq[0] < cutoff:
            dq.popleft()
        return dq

    def check(self, key: str) -> bool:
        """True if `key` is allowed another attempt right now (does NOT record it)."""
        now = self.clock()
        return len(self._prune(key, now)) < self.max_attempts

    def record(self, key: str) -> None:
        """Record one attempt against `key`."""
        now = self.clock()
        self._prune(key, now).append(now)

    def reset(self, key: str) -> None:
        """Clear a key's history (e.g. after a successful login)."""
        self._hits.pop(key, None)

    def retry_after(self, key: str) -> int:
        """Seconds until the oldest in-window hit expires (for a Retry-After hint)."""
        dq = self._hits.get(key)
        if not dq:
            return 0
        return max(0, int(self.window_seconds - (self.clock() - dq[0])) + 1)
