"""Forward proxy — the ONLY component the sandboxed search agent talks to.

The agent has NO direct egress, NO DNS, and NO provider credential. It hands a query + a
candidate URL to this proxy; the proxy:
  * validates EVERY destination (and every redirect hop) through EgressGuard — allowlist +
    https:443 + public-IP-only deny + resolve-then-connect pinning, fail-closed;
  * enforces TLS PINNING — the presented server cert fingerprint must match a pinned set, so a
    MITM / a compromised resolver redirecting the allowlisted domain is rejected;
  * follows redirects only after RE-VALIDATING each hop through the same guard, bounded;
  * holds the provider CREDENTIAL here and injects it into the outbound call — the agent never
    sees it;
  * caps response size; writes a local audit record (never an egress).

The TLS transport is INJECTED (transport_fn) so this is unit-testable with NO real network: the
mock returns a status, headers (incl. Location), body, and the peer cert fingerprint it "presented".
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable, List, Optional, Set

from .egress_guard import EgressDenied, EgressGuard, PinnedTarget


class TLSPinMismatch(EgressDenied):
    """Presented server cert does not match the pinned set — MITM/redirect rejected."""


class TooManyRedirects(EgressDenied):
    pass


@dataclass
class TransportResponse:
    """What the (injected) TLS transport returns. peer_cert_sha256 = the cert it presented."""
    status: int
    headers: dict
    body: str
    peer_cert_sha256: str


@dataclass
class ProxyAuditEntry:
    timestamp: str
    url: str
    allowed: bool
    detail: str


@dataclass
class SearchForwardProxy:
    guard: EgressGuard
    pinned_cert_sha256: Set[str]            # the no-log provider's pinned cert fingerprint(s)
    transport_fn: Callable[..., TransportResponse]
    provider_credential: Optional[str] = None   # held HERE; the agent never receives it
    max_redirects: int = 3
    max_bytes: int = 50_000
    clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc)
    audit: list = field(default_factory=list)  # local, append-only; never an egress

    def _record(self, url: str, allowed: bool, detail: str) -> None:
        self.audit.append(ProxyAuditEntry(self.clock().isoformat(), url[:256], allowed, detail))

    def fetch(self, url: str, *, query: str) -> dict:
        """The agent calls THIS. Returns {status, body, final_url} (text only). Raises
        EgressDenied (incl. TLSPinMismatch / TooManyRedirects) on any refusal. Fail-closed."""
        current = url
        hops = 0
        while True:
            # 1. validate + pin THIS hop (allowlist + private deny + 443 + resolve-then-connect)
            try:
                target: PinnedTarget = self.guard.validate_and_pin(current)
            except EgressDenied as e:
                self._record(current, False, f"egress denied: {e}")
                raise
            # 2. outbound via the injected transport (connect to the pinned IP, TLS for the host),
            #    credential injected HERE — never exposed to the agent
            resp = self.transport_fn(target=target, query=query, credential=self.provider_credential)
            # 3. TLS PIN — the presented cert must match the pinned set, else MITM/redirect → reject
            if resp.peer_cert_sha256 not in self.pinned_cert_sha256:
                self._record(current, False, f"tls pin mismatch: {resp.peer_cert_sha256[:16]}…")
                raise TLSPinMismatch("server certificate not pinned — MITM/redirect rejected")
            # 4. redirects: re-validate each hop through the SAME guard before following
            if resp.status in (301, 302, 303, 307, 308):
                loc = resp.headers.get("location") or resp.headers.get("Location")
                hops += 1
                if hops > self.max_redirects:
                    self._record(current, False, "too many redirects")
                    raise TooManyRedirects(f"exceeded {self.max_redirects} redirects")
                if not loc:
                    self._record(current, False, "redirect without location")
                    raise EgressDenied("redirect without a Location")
                self._record(current, True, f"redirect → re-validating hop {hops}")
                current = loc           # loop top re-validates loc through the guard
                continue
            # 5. terminal response — cap size, return text only (no binaries, no execution)
            body = resp.body[: self.max_bytes]
            truncated = len(resp.body) > self.max_bytes
            self._record(current, True, f"ok status={resp.status}{' (truncated)' if truncated else ''}")
            return {"status": resp.status, "body": body, "final_url": current, "truncated": truncated}
