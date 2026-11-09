"""Egress address guard — the deterministic, code-enforced core of the SECOND airlock.

This is the chokepoint: every outbound
destination for web search is validated HERE, in code, before any socket is opened —
NEVER by URL parsing alone, NEVER by trusting a model. It mirrors the external-LLM
airlock's "enforce in code, inject the network call, unit-test with no real traffic"
shape (compute/airlock/airlock.py).

What it guarantees (all fail-closed — any error/ambiguity → DENY):
  * ALLOWLIST host — the destination host must be an allowlisted provider domain.
  * HTTPS:443 only — scheme must be https and port 443 (no other ports/schemes).
  * PRIVATE-RANGE DENY — every RESOLVED IP must be public. Blocks loopback, RFC1918,
    link-local, IPv6 ULA/link-local, multicast/reserved, and explicitly the Tailscale
    CGNAT range 100.64.0.0/10 (the path to the Spark) — plus IPv4-mapped / NAT64 IPv6
    forms (the classic way to smuggle an RFC1918 address past an IPv4-only check).
  * RESOLVE-THEN-CONNECT PINNING — the caller connects to the exact IP validated here,
    not a re-resolved name, so DNS rebinding (public name → private IP) cannot win.
  * REDIRECTS — the proxy re-validates every redirect hop through this same guard.

The DNS resolver is INJECTED (resolver_fn) so tests simulate rebinding / private answers
with no real network. Nothing here opens a socket.
"""
from __future__ import annotations

import ipaddress
from dataclasses import dataclass
from typing import Callable, List, Optional
from urllib.parse import urlsplit

# Explicit denied networks. Belt-and-suspenders ON TOP OF the ipaddress library flags —
# in particular 100.64.0.0/10 (CGNAT/Tailscale) is NOT flagged is_private on older
# Pythons, and the design demands it be named.
_DENY_V4 = [ipaddress.ip_network(n) for n in (
    "0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8", "169.254.0.0/16",
    "172.16.0.0/12", "192.0.0.0/24", "192.0.2.0/24", "192.168.0.0/16",
    "198.18.0.0/15", "198.51.100.0/24", "203.0.113.0/24",
    "224.0.0.0/4", "240.0.0.0/4", "255.255.255.255/32",
)]
_DENY_V6 = [ipaddress.ip_network(n) for n in (
    "::1/128", "::/128", "fc00::/7", "fe80::/10", "ff00::/8", "2001:db8::/32",
)]

# Internal service ports the search egress must never reach. Egress is
# https:443-only anyway, so this is a second, explicit assertion for the audit trail.
INTERNAL_PORTS = {8200, 6333, 6379, 8000, 8001, 8002, 8003, 8250, 8188, 11434}


class EgressDenied(Exception):
    """Raised on ANY refusal. The message is safe to log (no secrets)."""


@dataclass(frozen=True)
class PinnedTarget:
    """The validated destination. Connect to `ip` with TLS SNI/Host = `host`."""
    host: str
    ip: str
    port: int
    url: str


def _ip_is_public(ip_str: str) -> bool:
    """True only if ip_str is a routable public address. IPv4-mapped / NAT64 IPv6 are
    unwrapped and the embedded IPv4 re-checked. Fail-closed: unparseable → not public."""
    try:
        ip = ipaddress.ip_address(ip_str)
    except ValueError:
        return False
    # Unwrap IPv4-mapped (::ffff:a.b.c.d) and NAT64 (64:ff9b::a.b.c.d) → re-check the v4.
    if isinstance(ip, ipaddress.IPv6Address):
        mapped = getattr(ip, "ipv4_mapped", None)
        if mapped is not None:
            return _ip_is_public(str(mapped))
        if ip in ipaddress.ip_network("64:ff9b::/96"):
            embedded = ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
            return _ip_is_public(str(embedded))
    # Library flags (covers loopback/private/link-local/reserved/multicast/unspecified).
    if (ip.is_loopback or ip.is_private or ip.is_link_local or ip.is_reserved
            or ip.is_multicast or ip.is_unspecified):
        return False
    # Explicit deny-nets (catches 100.64/10 etc. regardless of library version).
    nets = _DENY_V4 if ip.version == 4 else _DENY_V6
    return not any(ip in n for n in nets)


class EgressGuard:
    """Validates a URL against the allowlist + private-range deny + https:443, resolving
    the host via the injected resolver and pinning the IP. Construct from config."""

    def __init__(self, allow_hosts: List[str], resolver_fn: Callable[[str], List[str]]):
        # Allowlisted provider hosts (exact or dot-suffix match). The agent reaches ONLY
        # these (the proxy/provider); see search_airlock.SearchAirlock for the wrapper.
        self.allow_hosts = [h.lower().lstrip(".") for h in allow_hosts]
        self._resolve = resolver_fn

    @classmethod
    def from_config(cls, cfg: dict, resolver_fn: Callable[[str], List[str]]) -> "EgressGuard":
        sa = (cfg.get("search_airlock") or {})
        hosts = sa.get("allow_hosts") or ([sa["provider_host"]] if sa.get("provider_host") else [])
        return cls(allow_hosts=list(hosts), resolver_fn=resolver_fn)

    def _host_allowed(self, host: str) -> bool:
        host = (host or "").lower().rstrip(".")
        return any(host == a or host.endswith("." + a) for a in self.allow_hosts)

    def validate_and_pin(self, url: str) -> PinnedTarget:
        """Validate one URL (initial or a redirect hop). Returns a PinnedTarget to connect
        to, or raises EgressDenied. Fail-closed throughout."""
        try:
            parts = urlsplit(url)
        except Exception as e:  # noqa: BLE001 — any parse failure is a denial
            raise EgressDenied(f"unparseable url: {e!r}")

        if parts.scheme != "https":
            raise EgressDenied(f"scheme not https: {parts.scheme!r}")
        host = parts.hostname or ""
        if not host:
            raise EgressDenied("no host in url")
        port = parts.port or 443
        if port != 443:
            raise EgressDenied(f"port not 443: {port}")
        if port in INTERNAL_PORTS:  # unreachable given the 443 check, kept as an explicit assert
            raise EgressDenied(f"internal port denied: {port}")
        if not self._host_allowed(host):
            raise EgressDenied(f"host not allowlisted: {host}")

        # If the host is given as a literal IP, validate it directly.
        try:
            ipaddress.ip_address(host)
            ips = [host]
        except ValueError:
            try:
                ips = list(self._resolve(host))
            except Exception as e:  # noqa: BLE001 — resolver failure is fail-closed DENY
                raise EgressDenied(f"resolve failed (fail-closed): {e!r}")
        if not ips:
            raise EgressDenied("no addresses resolved (fail-closed)")

        # EVERY resolved IP must be public. If any is private, refuse the whole target —
        # a single private answer (DNS-rebinding / split-horizon) poisons it.
        for ip in ips:
            if not _ip_is_public(ip):
                raise EgressDenied(f"resolved to non-public address (blocked): {ip}")

        # Pin the first (now-validated) IP. The caller connects to THIS ip, TLS for `host`.
        return PinnedTarget(host=host, ip=ips[0], port=port, url=url)
