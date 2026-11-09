"""BFF web-search route logic — runs the CONNECTED search-airlock pipeline (single source of
truth in alis-orchestrator/compute/search_airlock) against the PLACEHOLDER no-log provider.

OFF by default (admin-enable via ALIS_WEBSEARCH_ENABLED=1). The model never calls
this — it is reached only by an authenticated user's explicit action (current_user dep + UI
trigger). Swapping the REAL no-log provider at deploy is a CONFIG + CREDENTIAL change
(provider_host + real transport/resolver/credential/pinned-cert), NOT new code here.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

# Single source of truth: the spark search-airlock (pure stdlib; no duplication).
SPARK = Path(os.path.expanduser(os.getenv("ALIS_SPARK_ROOT") or os.getenv(
    "MCCLEAN_SPARK_ROOT", str(Path.home() / "alis-orchestrator"))))
if str(SPARK) not in sys.path:
    sys.path.insert(0, str(SPARK))

from compute.search_airlock.pipeline import build_pipeline, run_web_search  # noqa: E402
from compute.search_airlock.search_airlock import SearchAirlockError  # noqa: E402
from compute.search_airlock.egress_guard import EgressDenied  # noqa: E402
from compute.search_airlock.search_proxy import TransportResponse  # noqa: E402

_PLACEHOLDER_HOST = "search.placeholder.local"
_PLACEHOLDER_CFG = {"search_airlock": {"provider_host": _PLACEHOLDER_HOST, "caps": {
    "max_query_chars": 256, "max_fetches_per_query": 3,
    "per_session_budget": 15, "per_day_budget": 100, "spend_cap_usd": 5}}}
_PINNED = {"placeholder-provider-cert"}


def _placeholder_transport(target, query, credential):
    # The seam. A real no-log provider's TLS client replaces this at deploy. Returns canned
    # snippet text so the full pipeline runs live with no real network / no real provider.
    body = (f"[placeholder no-log provider] snippet results for: {query}. "
            "No real provider is configured — swap one in at deploy (config + credential).")
    return TransportResponse(200, {}, body, "placeholder-provider-cert")


def _resolver(host):
    # Controlled resolver. At deploy this resolves ONLY allowlisted hosts (or the proxy resolves);
    # here it returns a public stub so the egress guard's public-IP check passes for the placeholder.
    return ["93.184.216.34"]


def admin_enabled() -> bool:
    return os.getenv("ALIS_WEBSEARCH_ENABLED", "0") == "1"


def run_user_websearch(query: str) -> dict:
    """User-initiated web search through the full confined pipeline. Returns a cited, UNTRUSTED
    summary (or a disabled/refused state). Never raises — refusals are returned as state."""
    if not admin_enabled():
        return {"enabled": False, "reason": "web search is admin-enabled and OFF by default"}
    airlock, _proxy, provider = build_pipeline(
        _PLACEHOLDER_CFG, transport_fn=_placeholder_transport, resolver_fn=_resolver,
        credential=os.getenv("ALIS_WEBSEARCH_CREDENTIAL", "PLACEHOLDER-CREDENTIAL"),
        pinned_cert_sha256=_PINNED, enabled=True,
    )
    try:
        material = run_web_search(query, airlock=airlock, provider=provider, user_initiated=True)
    except (SearchAirlockError, EgressDenied) as e:
        return {"enabled": True, "error": type(e).__name__, "detail": str(e)}
    return {
        "enabled": True,
        "untrusted": True,                     # web content is never organization-authoritative
        "summary": material.summary,
        "citations": [{"url": c.get("url", ""), "title": c.get("title")} for c in material.citations],
    }
