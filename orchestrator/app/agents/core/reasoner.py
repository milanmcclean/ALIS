"""Reasoner — decompose a goal into an ordered plan of typed, tier-assigned steps.

Asks the everyday model for a short numbered plan, then classifies each step deterministically:
  * kind     — `research` (needs corpus retrieval) vs `execute` (produce/act).
  * tier     — defaults to `everyday`; a step escalates to `heavy` only when complexity warrants.

Escalation heuristic (documented, deterministic so it is auditable): a step escalates to `heavy`
if its text contains reasoning-heavy markers (analyze, cross-reference, reconcile, calculate,
compare, evaluate, compliance interpretation) OR is long (> 180 chars). Everything else stays
everyday. This keeps interactive work on the fast tier and reserves the big model for the few
steps that need it.

NEVER-FABRICATE: if the planner model is unavailable, truncates, or returns nothing parseable, the
Reasoner FAILS and FLAGS (like the Executor) — it does NOT substitute a generic plan. A fabricated
plan reported as trustworthy (the old fallback: confidence 0.7, requires_human_review=False) is
exactly the silent violation this platform must never commit.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from schemas.common import ExtractionMethod, ModelTier, VerificationState

from .base import Agent, AgentResult

from app.obs import get_logger
_log = get_logger(__name__)

_RESEARCH_MARKERS = ("research", "find", "look up", "retrieve", "search", "what does",
                     "requirement", "precedent", "corpus", "knowledge", "cite", "reference")
_HEAVY_MARKERS = ("analyze", "cross-reference", "cross reference", "reconcile", "calculate",
                  "compare", "evaluate", "interpret", "compliance", "derive")


class PlanningError(Exception):
    """The planner could not produce a real plan — truncated, empty, or unparseable output, or a
    transport failure. It is NEVER handled by substituting a generic fallback plan: that would
    report a fabricated plan as trustworthy (confidence 0.7, requires_human_review=False), the exact
    never-fabricate violation this platform must not commit. run() converts it into a FLAGGED result
    (confidence 0.0, requires_human_review=True) so the job surfaces for human review.
    """
    def __init__(self, detail: str):
        self.detail = detail
        super().__init__(detail)


@dataclass
class Step:
    index: int
    description: str
    kind: str   # "research" | "execute"
    tier: ModelTier


def _classify(description: str) -> tuple[str, ModelTier]:
    low = description.lower()
    kind = "research" if any(m in low for m in _RESEARCH_MARKERS) else "execute"
    tier = ModelTier.heavy if (len(description) > 180 or any(m in low for m in _HEAVY_MARKERS)) \
        else ModelTier.everyday
    return kind, tier


def _parse_steps(text: str) -> list[str]:
    steps = []
    for line in text.splitlines():
        m = re.match(r"\s*(?:\d+[.)]|[-*])\s+(.*)", line)
        if m and m.group(1).strip():
            steps.append(m.group(1).strip())
    return steps


class Reasoner(Agent):
    name = "reasoner"
    model_tier = ModelTier.everyday

    # Planning-call reasoning budget. Measured demand
    # for the "numbered list" planning prompt is small — max 322 tokens over 20 real goals, so the
    # prior 512 did not truncate in the sample. 1536 gives comfortable headroom for a verbose/edge
    # goal. But headroom is NOT the real fix: a truncated or unparseable plan FAILS LOUD (below),
    # never papered over with a generic substitute. That fail-and-flag is the non-negotiable rule.
    MAX_TOKENS = 1536

    def plan(self, goal: str, context: dict | None = None) -> list[Step]:
        try:
            res = self.llm.complete_meta(
                f"Break this goal into 2-4 concrete, ordered steps. Reply ONLY as a numbered "
                f"list, one short imperative step per line.\n\nGOAL: {goal}",
                system="You are a planning module. Output only a numbered list of steps.",
                tier=ModelTier.everyday, max_tokens=self.MAX_TOKENS, temperature=0.0,
            )
        except Exception as e:
            _log.error("planner model call failed: %r", e, exc_info=True)
            raise PlanningError("planner transport error") from e

        if res.truncated:
            _log.error("planner TRUNCATED at max_tokens=%d (finish_reason=length); FAILING, "
                       "not substituting a plan", self.MAX_TOKENS)
            raise PlanningError(
                f"planner truncated (finish_reason=length) at max_tokens={self.MAX_TOKENS}")

        descriptions = _parse_steps(res.text)
        if not descriptions:
            # No parseable plan. This previously SILENTLY substituted a generic 2-step fallback and
            # reported confidence 0.7 / requires_human_review=False — a fabricated plan presented as
            # trustworthy. Removed: a planner that cannot plan must fail and flag, like the Executor.
            _log.error("planner returned no parseable steps (empty=%s); FAILING, not substituting",
                       res.empty)
            raise PlanningError("planner produced no usable plan")

        return [Step(i, d, *_classify(d)) for i, d in enumerate(descriptions)]

    def run(self, task: str, context: dict | None = None) -> AgentResult:
        try:
            steps = self.plan(task, context)
        except PlanningError as e:
            _log.warning("reasoner FLAGGING job (no plan produced): %s", e.detail)
            return AgentResult(
                output=[],
                provenance=self._prov(
                    method=ExtractionMethod.generated, confidence=0.0,
                    note=f"planning FAILED ({e.detail}); no plan produced",
                    verification=VerificationState.flagged,
                ),
                requires_human_review=True,
                detail=f"planning failed: {e.detail}",
            )
        used_heavy = any(s.tier == ModelTier.heavy for s in steps)
        return AgentResult(
            output=steps,
            provenance=self._prov(
                method=ExtractionMethod.generated, confidence=0.7,
                note=f"planned {len(steps)} steps (heavy={used_heavy})",
            ),
            requires_human_review=False,
            detail=f"{len(steps)} steps",
        )
