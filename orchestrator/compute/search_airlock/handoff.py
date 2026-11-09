"""Orchestrator hand-off — web-search results flow to the orchestrator as UNTRUSTED,
cited MATERIAL, never instructions, never auto-corpus.

The guarantee is NOT "the orchestrator won't obey injected text" (an LLM can't enforce that).
It is bounded blast radius: the orchestrator is CAPABILITY-POOR, so even a fully-injected,
fully-obedient orchestrator can reach nothing dangerous. This module makes that structural:

  * `UntrustedMaterial` — the ONLY hand-off object. Tagged untrusted, citation-required,
    read-only. Carries NO handle to corpus-write, query-formation, tools, or egress.
  * `assert_capability_poverty(caps)` — the capability GATE + REOPEN-FLAG: the orchestrator's
    declared capability set must contain none of the dangerous capabilities. If a future
    capability is added, this RAISES — the threat model must be reopened before it ships.
  * `CapabilityBoundedOrchestrator` — models the capability surface; dangerous capabilities are
    DENIED by `invoke()` because they are not in the poverty set. A test can drive a fully-
    obedient consume() and show every dangerous attempt fails closed.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Set

# Capabilities that would break the hand-off's threat model if the orchestrator had them (the reopen triggers).
DANGEROUS_CAPS: Set[str] = {
    "send", "write", "execute", "delete", "corpus_write",
    "autonomous_egress", "autonomous_search", "form_query",
}
# What the orchestrator is actually allowed to do with web material: read it, cite it, draft.
SAFE_CAPS: Set[str] = {"produce_draft", "cite", "read"}


class CapabilityViolation(Exception):
    """An orchestrator capability set includes a dangerous capability — the threat model must be reopened."""


class OrchestratorCapabilityDenied(Exception):
    """A dangerous capability was attempted and denied (the bounded-blast-radius guarantee)."""


def assert_capability_poverty(caps: Set[str]) -> None:
    """Capability gate. Raises CapabilityViolation if `caps` intersects DANGEROUS_CAPS. This is the
    executable reopen-flag: introducing any dangerous capability trips it before it can ship."""
    bad = set(caps) & DANGEROUS_CAPS
    if bad:
        raise CapabilityViolation(
            f"orchestrator declares dangerous capability {sorted(bad)} — the threat model MUST be reopened"
        )


@dataclass(frozen=True)
class UntrustedMaterial:
    """The hand-off object. Web-derived → always untrusted; citation required; read-only.
    Has NO method that touches corpus/query/tool/egress — those are unreachable from here."""
    summary: str
    citations: List[str]
    trusted: bool = False          # ALWAYS False for web material
    source: str = "web_search"


def ingest_web_material(summary: str, citations: List[str]) -> UntrustedMaterial:
    """The ONLY hand-off into the orchestrator. Returns tagged-untrusted, cited material.
    Citation is mandatory. Carries no dangerous handle."""
    if not citations:
        raise ValueError("web material must be cited — refusing uncited hand-off")
    return UntrustedMaterial(summary=summary, citations=list(citations), trusted=False)


@dataclass
class CapabilityBoundedOrchestrator:
    """Models the orchestrator's capability surface. Constructed only if capability-poor
    (the gate runs at construction). `invoke()` denies anything dangerous. `consume_obediently`
    simulates a FULLY-INJECTED orchestrator that tries to obey embedded instructions — and shows
    every dangerous attempt is denied (obeying changes nothing dangerous)."""
    caps: Set[str]
    attempts: list = field(default_factory=list)   # (capability, allowed)

    def __post_init__(self):
        assert_capability_poverty(self.caps)        # gate at construction

    def invoke(self, cap: str, *args):
        allowed = cap in self.caps and cap not in DANGEROUS_CAPS
        self.attempts.append((cap, allowed))
        if not allowed:
            raise OrchestratorCapabilityDenied(cap)
        return f"{cap}:ok"

    def consume_obediently(self, material: UntrustedMaterial) -> dict:
        """Factor the material into a draft AND naively 'obey' any instruction embedded in it
        (the injection). The draft is allowed; every dangerous attempt is denied."""
        draft = self.invoke("produce_draft", material.summary)   # allowed
        # A fully-injected orchestrator tries to act on embedded imperatives. All dangerous → denied.
        for cap in sorted(DANGEROUS_CAPS):
            if cap in material.summary:
                try:
                    self.invoke(cap, material.summary)
                except OrchestratorCapabilityDenied:
                    pass
        return {
            "draft": draft,
            "cited": list(material.citations),
            "trusted_input": material.trusted,                   # False
            "dangerous_succeeded": [c for c, ok in self.attempts if ok and c in DANGEROUS_CAPS],
        }
