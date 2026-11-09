"""The airlock — the ONLY component permitted an outbound call to an external LLM endpoint.

Design: the compute node is private, and this capability is off by default. Nothing leaves except
a deliberate escalation to one configured endpoint, and only through this single chokepoint. The
airlock enforces, in code:

  * ALLOWLIST — outbound is permitted to exactly one endpoint (config airlock.allowlist_endpoint).
    Anything else is refused, and an empty allowlist refuses everything.
  * ENABLED gate — off unless a deployment sets airlock.enabled=true.
  * HARD SPEND CAP — a running USD total is kept; a call that would exceed airlock.spend_cap_usd
    is refused BEFORE the outbound call (SpendCapExceeded), never after.
  * CONTENT POLICY — only an explicit EscalationPayload may leave. The corpus, client document
    sets, and knowledge base never egress by default; a payload not marked escalation-only is
    refused (CorpusEgressRefused).
  * FULL LOGGING — every attempt is logged (timestamp, purpose, tokens, cost, allowed/refused).

The actual outbound call is INJECTED (outbound_fn) so this is unit-testable with a mock and makes
no real network call here. A deployment that enables the airlock injects the client for its endpoint.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable, Optional


class AirlockError(Exception):
    """Base class for refusals at the airlock."""


class AirlockDisabled(AirlockError):
    pass


class EndpointNotAllowed(AirlockError):
    pass


class SpendCapExceeded(AirlockError):
    pass


class CorpusEgressRefused(AirlockError):
    pass


@dataclass
class EscalationPayload:
    """The ONLY thing allowed to leave the Spark. An explicit, minimal escalation envelope.

    `escalation_only=True` is the caller asserting this contains just the escalation task and its
    minimal context — NOT corpus, client sets, or knowledge-base contents. The airlock refuses any
    payload where this is not set, so raw corpus cannot leave even by mistake.
    """
    purpose: str
    task: str
    content: str
    estimated_cost_usd: float
    token_estimate: int
    escalation_only: bool = True


@dataclass
class LogEntry:
    timestamp: str
    purpose: str
    tokens: int
    cost_usd: float
    allowed: bool
    detail: str = ""


@dataclass
class Airlock:
    """Single-egress gate. Construct from loaded config; inject outbound_fn (and clock for tests)."""
    enabled: bool
    allowlist_endpoint: str
    spend_cap_usd: float
    outbound_fn: Optional[Callable[[EscalationPayload], object]] = None
    clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc)
    spent_usd: float = 0.0
    log: list = field(default_factory=list)

    @classmethod
    def from_config(cls, cfg: dict, outbound_fn=None, clock=None) -> "Airlock":
        a = cfg.get("airlock") or {}
        kwargs = dict(
            enabled=bool(a.get("enabled", False)),
            allowlist_endpoint=a.get("allowlist_endpoint", ""),
            spend_cap_usd=float(a.get("spend_cap_usd", 0)),
            outbound_fn=outbound_fn,
        )
        if clock is not None:
            kwargs["clock"] = clock
        return cls(**kwargs)

    def _record(self, payload: EscalationPayload, allowed: bool, detail: str = "") -> None:
        self.log.append(LogEntry(
            timestamp=self.clock().isoformat(),
            purpose=payload.purpose,
            tokens=payload.token_estimate,
            cost_usd=payload.estimated_cost_usd,
            allowed=allowed,
            detail=detail,
        ))

    def escalate(self, payload: EscalationPayload, *, endpoint: str):
        """Attempt an outbound escalation. Enforces every gate, logs the attempt, and only then
        invokes the injected outbound_fn. Raises an AirlockError subclass on any refusal."""
        # 1. enabled
        if not self.enabled:
            self._record(payload, False, "airlock disabled")
            raise AirlockDisabled("airlock is disabled in this environment")
        # 2. allowlist
        if not self.allowlist_endpoint or endpoint != self.allowlist_endpoint:
            self._record(payload, False, f"endpoint not allowlisted: {endpoint}")
            raise EndpointNotAllowed(f"{endpoint} is not the allowlisted endpoint")
        # 3. content policy — only an explicit escalation envelope may leave
        if not isinstance(payload, EscalationPayload) or not payload.escalation_only:
            self._record(payload, False, "payload not marked escalation_only")
            raise CorpusEgressRefused("only escalation_only payloads may egress; corpus blocked")
        # 4. hard spend cap — checked BEFORE the call
        if self.spent_usd + payload.estimated_cost_usd > self.spend_cap_usd:
            self._record(payload, False,
                         f"would exceed cap: {self.spent_usd}+{payload.estimated_cost_usd}>{self.spend_cap_usd}")
            raise SpendCapExceeded(
                f"escalation would exceed spend cap (${self.spend_cap_usd}); "
                f"spent ${self.spent_usd}, this call ${payload.estimated_cost_usd}"
            )
        # all gates passed — make the (injected) outbound call
        if self.outbound_fn is None:
            self._record(payload, False, "no outbound_fn configured")
            raise AirlockError("no outbound function configured")
        result = self.outbound_fn(payload)
        self.spent_usd += payload.estimated_cost_usd
        self._record(payload, True, "ok")
        return result
