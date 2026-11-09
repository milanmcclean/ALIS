"""Search airlock — the second, separate, tightly-confined egress for web search.

Phase 1 (egress chokepoint): EgressGuard (address validation, resolve-then-connect,
private/tailnet/IPv6-mapped deny, fail-closed) + SearchAirlock (enabled-gate, user-initiated,
provenance scrubber, caps, credential isolation, audit log). See docs/WEB-SEARCH-SECURITY.md.
"""
from .egress_guard import EgressDenied, EgressGuard, PinnedTarget, INTERNAL_PORTS
from .search_airlock import (
    SearchAirlock, SearchRequest, SearchAirlockError, SearchDisabled,
    NotUserInitiated, QueryTooLong, ExfilBlocked, ConsentRequired, BudgetExceeded,
)
from .searxng import (
    SearxngProvider, LocalEndpointGuard, PublicEgressGuard,
    build_searxng_pipeline, run_searxng_search,
)

__all__ = [
    "EgressGuard", "EgressDenied", "PinnedTarget", "INTERNAL_PORTS",
    "SearchAirlock", "SearchRequest", "SearchAirlockError", "SearchDisabled",
    "NotUserInitiated", "QueryTooLong", "ExfilBlocked", "ConsentRequired", "BudgetExceeded",
    "SearxngProvider", "LocalEndpointGuard", "PublicEgressGuard",
    "build_searxng_pipeline", "run_searxng_search",
]
