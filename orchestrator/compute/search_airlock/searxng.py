"""SearXNG self-hosted backend — the chosen free, ZERO-third-party-disclosure search provider.

Adapts the web-search airlock's provider seam to a LOCAL SearXNG metasearch instance on the
Spark, confined behind the SAME airlock + EgressGuard + nftables firewall already built. The
organization's queries never leave infrastructure the operator controls until SearXNG fetches results — no
remote search API, no third-party query log.

Two DISTINCT egress contexts (the crux of the self-hosted posture):

  1. AGENT → local SearXNG.  The agent reaches EXACTLY one local endpoint — the SearXNG instance —
     and NOTHING else (not the orchestrator :8200, not Qdrant :6333, not the corpus, not the
     tailnet). Enforced by `LocalEndpointGuard` (exact host:port match; everything else denied).
     The agent never touches the open web; SearXNG does the fetching.

  2. SearXNG → public web.  SearXNG fetches results; that outbound is confined to PUBLIC addresses
     only — it CANNOT reach loopback/RFC1918/link-local/IPv6-ULA/tailnet 100.64-10/internal ports.
     Enforced live by nftables (searxng-egress-firewall.nft, deployment) and modeled/proven at the
     code layer by `PublicEgressGuard` (reuses the proven `_ip_is_public` + the proxy's per-hop
     redirect re-validation + IPv6-edge handling + fail-closed).

Every airlock guarantee is preserved (read-only agent, user-initiated only, single-shot, OFF by
default, corpus/orchestrator-blind query-former, tool-less summarizer, orchestrator hand-off, scrubber,
caps, citation/untrusted). Live SearXNG stand-up + the OS firewall are deployment; the adapter +
confinement wiring + negatives are proven now against the harness.
"""
from __future__ import annotations

import json
from typing import Callable, List, Optional
from urllib.parse import quote, urlsplit

from .egress_guard import EgressDenied, INTERNAL_PORTS, PinnedTarget, _ip_is_public
from .handoff import UntrustedMaterial, ingest_web_material
from .search_airlock import SearchAirlock, SearchRequest
from .search_proxy import SearchForwardProxy


# ── The SearXNG provider (behind the existing SearchProvider Protocol) ────────
class SearxngProvider:
    """Targets the LOCAL SearXNG instance (`searxng_url`, deploy-time config). `endpoint_url`
    builds the JSON-API query; `parse` extracts SearXNG's `results[]` into the cited-untrusted
    snippet shape. parse is PURE — it reads JSON fields and NEVER fetches embedded sub-resources
    (no <img>/iframe/remote-css auto-load → no SSRF/exfil channel)."""
    name = "searxng-selfhosted"

    def __init__(self, searxng_url: str):
        self.searxng_url = (searxng_url or "").rstrip("/")

    def endpoint_url(self, query: str) -> str:
        # SearXNG JSON API on the LOCAL instance. The agent reaches ONLY this (LocalEndpointGuard).
        return f"{self.searxng_url}/search?q={quote(query)}&format=json"

    def parse(self, body: str, final_url: str) -> List[dict]:
        """Parse SearXNG JSON → [{url, text, title}]. NO network calls: only the result's own
        text fields are read; embedded media/links inside result HTML are NOT fetched."""
        try:
            data = json.loads(body)
        except Exception:  # noqa: BLE001 — a non-JSON body yields no results (fail-safe)
            return []
        out: list[dict] = []
        for r in (data.get("results") or []):
            if not isinstance(r, dict):
                continue
            url = (r.get("url") or "").strip()
            text = (r.get("content") or r.get("title") or "").strip()
            if url or text:
                out.append({"url": url, "text": text, "title": r.get("title")})
        return out


# ── Context 1: agent → local SearXNG (exact-endpoint allow; everything else denied) ──
class LocalEndpointGuard:
    """The agent may reach EXACTLY the configured local SearXNG endpoint — and nothing else.
    Even other LOCAL/internal services (orchestrator :8200, Qdrant :6333, Redis, vLLM, BFF :8250)
    are denied: this is an exact host:port match, not a private-range allow. So the agent cannot
    pivot from 'reach local SearXNG' to 'reach the corpus'. Drop-in for the airlock's `guard`."""

    def __init__(self, searxng_url: str):
        p = urlsplit(searxng_url)
        self.scheme = p.scheme or "http"
        self.host = (p.hostname or "").lower()
        self.port = p.port or (443 if self.scheme == "https" else 80)
        if not self.host:
            raise ValueError("searxng_url must include a host")

    def validate_and_pin(self, url: str) -> PinnedTarget:
        try:
            p = urlsplit(url)
        except Exception as e:  # noqa: BLE001
            raise EgressDenied(f"unparseable url: {e!r}")
        host = (p.hostname or "").lower()
        port = p.port or (443 if p.scheme == "https" else 80)
        if p.scheme != self.scheme or host != self.host or port != self.port:
            raise EgressDenied(
                f"agent may reach ONLY the local SearXNG endpoint "
                f"({self.scheme}://{self.host}:{self.port}); refused {url}"
            )
        # exact match → pin to the local host (loopback/local; no DNS, no rebinding surface)
        return PinnedTarget(host=self.host, ip=self.host, port=self.port, url=url)


# ── Context 2: SearXNG → public web (public-only; the self-hosted punch-list) ──
class PublicEgressGuard:
    """SearXNG's OWN web egress policy: reach ARBITRARY PUBLIC hosts (many search engines) but
    DENY every private/internal/tailnet destination. No host allowlist (SearXNG legitimately hits
    many engines), but https:443-only + public-IP-only (reusing the proven `_ip_is_public`, which
    handles IPv4-mapped/NAT64 IPv6 + link-local + 100.64/10) + resolve-then-connect + fail-closed.
    Used with SearchForwardProxy → per-hop redirect re-validation comes for free. This models, at
    the code layer, exactly what searxng-egress-firewall.nft enforces on the host (deployment)."""

    def __init__(self, resolver_fn: Callable[[str], List[str]]):
        self._resolve = resolver_fn

    def validate_and_pin(self, url: str) -> PinnedTarget:
        try:
            parts = urlsplit(url)
        except Exception as e:  # noqa: BLE001
            raise EgressDenied(f"unparseable url: {e!r}")
        if parts.scheme != "https":
            raise EgressDenied(f"scheme not https: {parts.scheme!r}")
        host = parts.hostname or ""
        if not host:
            raise EgressDenied("no host in url")
        port = parts.port or 443
        if port != 443:
            raise EgressDenied(f"port not 443: {port}")
        if port in INTERNAL_PORTS:
            raise EgressDenied(f"internal port denied: {port}")
        # resolve (literal IP allowed) then require EVERY answer be public
        import ipaddress
        try:
            ipaddress.ip_address(host)
            ips = [host]
        except ValueError:
            try:
                ips = list(self._resolve(host))
            except Exception as e:  # noqa: BLE001 — fail-closed
                raise EgressDenied(f"resolve failed (fail-closed): {e!r}")
        if not ips:
            raise EgressDenied("no addresses resolved (fail-closed)")
        for ip in ips:
            if not _ip_is_public(ip):
                raise EgressDenied(f"SearXNG egress to non-public address blocked: {ip}")
        return PinnedTarget(host=host, ip=ips[0], port=port, url=url)


def make_searxng_egress_proxy(resolver_fn, transport_fn, pinned_cert_sha256, clock=None):
    """The proxy that enforces SearXNG's web-egress policy (PublicEgressGuard + per-hop redirect
    re-validation + TLS-pin + fail-closed). On the Spark this is the network path; here it's the
    code-layer proof of the policy SearXNG's fetch must satisfy."""
    return SearchForwardProxy(
        guard=PublicEgressGuard(resolver_fn), pinned_cert_sha256=pinned_cert_sha256,
        transport_fn=transport_fn, provider_credential=None,
        **({"clock": clock} if clock else {}),
    )


# ── The connected SearXNG pipeline (agent → local SearXNG → summarize → orchestrator hand-off) ──
def build_searxng_pipeline(cfg: dict, *, searxng_fetch_fn: Callable[[str], str],
                           enabled: Optional[bool] = None, clock=None):
    """Compose the airlock around the SearXNG backend. `searxng_fetch_fn(url)->json_body` is the
    LOCAL GET to SearXNG (injected for tests; a real local HTTP GET on the Spark). The agent is
    confined to the SearXNG endpoint by LocalEndpointGuard; every airlock gate still applies."""
    sa = cfg.get("search_airlock") or {}
    searxng_url = sa.get("searxng_url") or "http://127.0.0.1:8888"
    guard = LocalEndpointGuard(searxng_url)
    provider = SearxngProvider(searxng_url)

    def fetch_fn(query, targets, credential):
        out: list[dict] = []
        for t in targets:                       # already validated by LocalEndpointGuard
            body = searxng_fetch_fn(t.url)      # local fetch to SearXNG (no web access for the agent)
            out.extend(provider.parse(body, t.url))
        return out

    airlock = SearchAirlock.from_config(
        cfg, guard=guard, fetch_fn=fetch_fn, provider_credential=None,
        **({"clock": clock} if clock else {}),
    )
    if enabled is not None:
        airlock.enabled = enabled
    return airlock, provider


def run_searxng_search(user_query: str, *, airlock: SearchAirlock, provider: SearxngProvider,
                       summarizer, user_consent: bool = False, contains_identifier: bool = False,
                       user_initiated: bool = True, query_origin: str = "user") -> UntrustedMaterial:
    """End-to-end via SearXNG: all airlock gates → local SearXNG → tool-less summarize → orchestrator hand-off
    UNTRUSTED cited hand-off. The query is the user's literal input (corpus- AND orchestrator-blind)."""
    req = SearchRequest(
        query_text=user_query, query_origin=query_origin, user_initiated=user_initiated,
        contains_project_identifier=contains_identifier, user_consent=user_consent,
    )
    raw = airlock.search(req, candidate_urls=[provider.endpoint_url(user_query)])
    summary, citations = summarizer(raw)
    return ingest_web_material(summary, citations)
