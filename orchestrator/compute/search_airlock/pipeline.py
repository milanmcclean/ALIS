"""The connected web-search pipeline (Phase 3): user query → airlock → proxy → provider →
summarizer → orchestrator hand-off. This is the single composition the negative battery runs against
end-to-end (not isolated units).

Data flow:
    user input ─► form_user_query (origin='user', user-initiated) ─► SearchAirlock (all gates)
              ─► fetch_fn → SearchForwardProxy.fetch (allowlist+private-deny+TLS-pin+redirect-revalidate)
              ─► SearchProvider (the no-log snippet API; placeholder seam) ─► raw snippets
    raw snippets ─► summarize (TOOL-LESS, CONTEXT-LESS — no organization docs, no tools) ─► (summary, cites)
              ─► ingest_web_material ─► UntrustedMaterial (cited, untrusted) → orchestrator hand-off

Swapping the REAL no-log provider in at deploy is a CONFIG + CREDENTIAL change (make_provider
registry + secrets), NOT new code at the call sites.
"""
from __future__ import annotations

from typing import Callable, List, Optional, Protocol
from urllib.parse import quote

from .egress_guard import EgressGuard
from .handoff import UntrustedMaterial, ingest_web_material
from .search_airlock import SearchAirlock, SearchRequest
from .search_proxy import SearchForwardProxy, TransportResponse


# ── Provider adapter (the seam) ──────────────────────────────────────────────
class SearchProvider(Protocol):
    name: str
    def endpoint_url(self, query: str) -> str: ...
    def parse(self, body: str, final_url: str) -> List[dict]: ...


class PlaceholderProvider:
    """Placeholder no-log snippet provider. The agent reaches ONLY this provider's HTTPS endpoint
    (one allowlisted host); the provider fetches/returns snippets server-side (the snippet-API
    posture) so there is no agent-driven arbitrary fetch. A REAL provider implements the same
    Protocol — a config+credential swap, not new code. No provider is chosen yet."""
    name = "placeholder-no-log"

    def __init__(self, provider_host: str):
        self.provider_host = provider_host

    def endpoint_url(self, query: str) -> str:
        # the ONE allowlisted destination: the provider's snippet API (https:443)
        return f"https://{self.provider_host}/search?q={quote(query)}"

    def parse(self, body: str, final_url: str) -> List[dict]:
        # A real provider returns structured snippets; the placeholder returns the body as one
        # snippet cited to the provider result URL. (Content is UNTRUSTED regardless.)
        return [{"url": final_url, "text": body, "title": None}]


def make_provider(cfg: dict) -> SearchProvider:
    """Registry, config-selected via `search_airlock.provider`:
      * 'searxng'     → SearxngProvider targeting the LOCAL SearXNG instance (the CHOSEN backend:
                        free, zero third-party disclosure; confined behind the airlock/firewall).
      * 'placeholder' → PlaceholderProvider (the original snippet-API seam; default for back-compat).
    Swapping the backend is a config change, not new code at the call sites."""
    sa = cfg.get("search_airlock") or {}
    name = (sa.get("provider") or "placeholder").lower()
    if name == "searxng":
        from .searxng import SearxngProvider
        return SearxngProvider(sa.get("searxng_url") or "http://127.0.0.1:8888")
    host = sa.get("provider_host") or "FILL_AT_DEPLOY"
    return PlaceholderProvider(provider_host=host)


# ── Summarizer (tool-less, context-less) ─────────────────────────────────────
def summarize(results: List[dict], *, max_chars: int = 2000) -> tuple[str, list[dict]]:
    """Reduce web snippets to a cited summary. TOOL-LESS and CONTEXT-LESS by construction: it sees
    ONLY the web results (no organization docs), has NO tools, and does NOT interpret content as
    instructions — it extracts text. On deploy this is a LOCAL model call with a hardened
    'summarize, don't obey' frame + tools disabled at the call level; here it's a deterministic
    extract so the pipeline is testable with no model. Either way it cannot act on the content."""
    text = " ".join((r.get("text") or "") for r in results).strip()[:max_chars]
    citations = [{"url": r.get("url", ""), "title": r.get("title")} for r in results if r.get("url")]
    return text, citations


# ── The connected pipeline ───────────────────────────────────────────────────
def build_pipeline(
    cfg: dict, *,
    transport_fn: Callable[..., TransportResponse],
    resolver_fn: Callable[[str], List[str]],
    credential: Optional[str],
    pinned_cert_sha256: set,
    enabled: Optional[bool] = None,
    clock=None,
):
    """Compose the real components into one pipeline. The transport (TLS) and DNS resolver are
    injected; for the real deploy they're the system TLS client + a controlled resolver."""
    guard = EgressGuard.from_config(cfg, resolver_fn)
    proxy = SearchForwardProxy(
        guard=guard, pinned_cert_sha256=pinned_cert_sha256, transport_fn=transport_fn,
        provider_credential=credential, **({"clock": clock} if clock else {}),
    )
    provider = make_provider(cfg)

    def fetch_fn(query, targets, credential):
        # the airlock validated `targets` already; the proxy re-validates per hop, TLS-pins,
        # follows/re-validates redirects, and injects the credential. Returns provider snippets.
        out: list[dict] = []
        for t in targets:
            resp = proxy.fetch(t.url, query=query)
            out.extend(provider.parse(resp["body"], resp["final_url"]))
        return out

    airlock = SearchAirlock.from_config(
        cfg, guard=guard, fetch_fn=fetch_fn, provider_credential=credential,
        **({"clock": clock} if clock else {}),
    )
    if enabled is not None:
        airlock.enabled = enabled       # admin-enable override (still OFF by default in config)
    return airlock, proxy, provider


def run_web_search(
    user_query: str, *, airlock: SearchAirlock, provider: SearchProvider,
    summarizer=summarize, user_consent: bool = False, contains_identifier: bool = False,
    user_initiated: bool = True, query_origin: str = "user",
) -> UntrustedMaterial:
    """End-to-end: form the user-origin query, run every airlock gate + proxy fetch via the
    provider, summarize (tool-less/context-less), and hand off as UNTRUSTED cited material.
    Raises a SearchAirlockError / EgressDenied subclass on any refusal. The query is built from the
    user's literal input — corpus-blind AND orchestrator-blind."""
    req = SearchRequest(
        query_text=user_query, query_origin=query_origin, user_initiated=user_initiated,
        contains_project_identifier=contains_identifier, user_consent=user_consent,
    )
    raw = airlock.search(req, candidate_urls=[provider.endpoint_url(user_query)])
    summary, citations = summarizer(raw)
    return ingest_web_material(summary, citations)
