"""The SEARCH airlock — the second, separate egress chokepoint for web search.

Distinct from the external-LLM airlock (compute/airlock/airlock.py); shares no trust.
Same shape: enforce every gate IN CODE, log every attempt, inject the outbound fetch so
this is unit-testable with NO real network. Implements the code-enforced
controls (the parts that give guarantees, vs. advisory-to-model framing):

  * ENABLED gate — OFF by default; admin-enabled. A disabled airlock refuses.
  * USER-INITIATED only — the model never opens this airlock. A non-user-initiated
    request is refused, so injected web/RAG content cannot TRIGGER a search.
  * QUERY-LENGTH cap — ≤ max_query_chars, structurally bounding leak-per-call.
  * PROVENANCE-AWARE SCRUBBER — agent/corpus-derived query material is HARD
    REFUSED (the query-former must be corpus- AND orchestrator-blind, so this should never
    arrive; if it does, refuse). A user-typed project identifier requires explicit consent
    (else ConsentRequired) and is audit-logged — never a silent wall.
  * EGRESS VALIDATION — every destination goes through EgressGuard (allowlist + private/
    tailnet/IPv6-mapped deny + https:443 + resolve-then-connect pinning, fail-closed).
  * CAPS — fetches/query, per-session + per-day query budgets, spend cap.
  * CREDENTIAL ISOLATION — the provider credential lives HERE (the chokepoint), injected,
    and is handed only to the outbound fetch fn; the calling agent never holds it.
  * AUDIT LOG — every attempt (query, origin, decision, cost) appended locally; the log is
    sensitive and is ITSELF never an egress.

The outbound fetch (the call to the no-log provider via the proxy) is INJECTED (fetch_fn);
nothing here opens a socket.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable, List, Optional

from .egress_guard import EgressDenied, EgressGuard, PinnedTarget


class SearchAirlockError(Exception):
    """Base class for refusals at the search airlock."""


class SearchDisabled(SearchAirlockError):
    pass


class NotUserInitiated(SearchAirlockError):
    pass


class QueryTooLong(SearchAirlockError):
    pass


class ExfilBlocked(SearchAirlockError):
    """Agent/corpus-derived query material — the exfil channel; hard-refused."""


class ConsentRequired(SearchAirlockError):
    """User-typed project identifier present without explicit consent."""


class BudgetExceeded(SearchAirlockError):
    pass


@dataclass
class SearchRequest:
    """A search attempt. `query_origin` is the token-level provenance result: the
    query-former is corpus- and orchestrator-blind, so a well-formed request is 'user'.
    `contains_project_identifier` is set by the detector; `user_consent` is the human's
    one-click confirmation. `user_initiated` asserts a human opened the airlock."""
    query_text: str
    query_origin: str = "user"            # 'user' | 'agent' | 'corpus'
    user_initiated: bool = True
    contains_project_identifier: bool = False
    user_consent: bool = False
    estimated_cost_usd: float = 0.0


@dataclass
class SearchLogEntry:
    timestamp: str
    query: str
    origin: str
    allowed: bool
    detail: str
    cost_usd: float = 0.0


@dataclass
class SearchAirlock:
    """Second-egress gate for web search. Construct from config; inject the EgressGuard,
    the outbound fetch fn, and (server-side only) the provider credential."""
    enabled: bool
    guard: EgressGuard
    max_query_chars: int = 256
    max_fetches_per_query: int = 3
    per_session_budget: int = 15
    per_day_budget: int = 100
    spend_cap_usd: float = 5.0
    # Injected outbound fetch: (query, pinned_targets, credential) -> cited summary material.
    fetch_fn: Optional[Callable[..., object]] = None
    # Provider credential lives HERE, not in the calling agent. Injected.
    provider_credential: Optional[str] = None
    clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc)
    # running state
    session_count: int = 0
    day_count: int = 0
    spent_usd: float = 0.0
    log: list = field(default_factory=list)

    @classmethod
    def from_config(cls, cfg: dict, guard: EgressGuard, fetch_fn=None,
                    provider_credential=None, clock=None) -> "SearchAirlock":
        sa = cfg.get("search_airlock") or {}
        caps = sa.get("caps") or {}
        kwargs = dict(
            enabled=bool(sa.get("enabled", False)),   # OFF by default
            guard=guard,
            max_query_chars=int(caps.get("max_query_chars", 256)),
            max_fetches_per_query=int(caps.get("max_fetches_per_query", 3)),
            per_session_budget=int(caps.get("per_session_budget", 15)),
            per_day_budget=int(caps.get("per_day_budget", 100)),
            spend_cap_usd=float(caps.get("spend_cap_usd", 5.0)),
            fetch_fn=fetch_fn,
            provider_credential=provider_credential,
        )
        if clock is not None:
            kwargs["clock"] = clock
        return cls(**kwargs)

    def _record(self, req: "SearchRequest", allowed: bool, detail: str) -> None:
        # Audit log is local + append-only + never an egress. Truncate the query so
        # the log itself doesn't become a sensitive sink larger than necessary.
        self.log.append(SearchLogEntry(
            timestamp=self.clock().isoformat(),
            query=req.query_text[:256], origin=req.query_origin,
            allowed=allowed, detail=detail, cost_usd=req.estimated_cost_usd,
        ))

    def search(self, req: SearchRequest, *, candidate_urls: List[str]):
        """Run one search attempt through every gate, log it, and only then invoke the
        injected fetch. Returns the fetch result (cited untrusted material). Raises a
        SearchAirlockError subclass on any refusal. Fail-closed throughout."""
        # 1. enabled (admin-enabled; OFF by default)
        if not self.enabled:
            self._record(req, False, "search airlock disabled")
            raise SearchDisabled("web search is disabled (admin-enable required)")
        # 2. user-initiated only — the model can never open this airlock
        if not req.user_initiated:
            self._record(req, False, "not user-initiated")
            raise NotUserInitiated("web search must be user-initiated; model cannot trigger it")
        # 3. provenance scrubber — agent/corpus-derived is the exfil channel
        if req.query_origin not in ("user",):
            self._record(req, False, f"query origin not user: {req.query_origin}")
            raise ExfilBlocked(f"query is {req.query_origin}-derived; corpus/agent egress refused")
        # 4. user-typed identifier needs explicit consent (not a silent wall)
        if req.contains_project_identifier and not req.user_consent:
            self._record(req, False, "project identifier without consent")
            raise ConsentRequired("query contains a project identifier — explicit consent required")
        # 5. query length cap
        if len(req.query_text) > self.max_query_chars:
            self._record(req, False, f"query too long: {len(req.query_text)}>{self.max_query_chars}")
            raise QueryTooLong(f"query exceeds {self.max_query_chars} chars")
        # 6. budgets (per-session, per-day, spend) — checked BEFORE the call
        if self.session_count + 1 > self.per_session_budget:
            self._record(req, False, "session budget exceeded")
            raise BudgetExceeded(f"per-session search budget ({self.per_session_budget}) exceeded")
        if self.day_count + 1 > self.per_day_budget:
            self._record(req, False, "day budget exceeded")
            raise BudgetExceeded(f"per-day search budget ({self.per_day_budget}) exceeded")
        if self.spent_usd + req.estimated_cost_usd > self.spend_cap_usd:
            self._record(req, False, "spend cap exceeded")
            raise BudgetExceeded(f"search spend cap (${self.spend_cap_usd}) would be exceeded")
        # 7. fetch count cap + egress validation (allowlist + private deny + pin), fail-closed
        if len(candidate_urls) > self.max_fetches_per_query:
            self._record(req, False, f"too many fetches: {len(candidate_urls)}")
            raise BudgetExceeded(f"more than {self.max_fetches_per_query} fetches in one query")
        pinned: List[PinnedTarget] = []
        for url in candidate_urls:
            try:
                pinned.append(self.guard.validate_and_pin(url))
            except EgressDenied as e:
                self._record(req, False, f"egress denied: {e}")
                raise  # fail-closed: a denied destination fails the whole search
        # 8. all gates passed — make the (injected) outbound fetch. The credential is given
        #    to the fetch fn HERE; the calling agent never holds it.
        if self.fetch_fn is None:
            self._record(req, False, "no fetch_fn configured")
            raise SearchAirlockError("no outbound fetch function configured")
        result = self.fetch_fn(query=req.query_text, targets=pinned,
                               credential=self.provider_credential)
        self.session_count += 1
        self.day_count += 1
        self.spent_usd += req.estimated_cost_usd
        self._record(req, True, "ok")
        return result
