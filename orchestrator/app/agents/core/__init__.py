"""Agent core — Reasoner → Researcher/Executor → assembled, provenanced result.

`solve(goal, ...)` runs the general loop the task agents build on:
  1. Reasoner decomposes the goal into typed, tier-assigned steps.
  2. Each step runs through the Researcher (retrieve grounding) or the Executor (produce/act),
     with retrieved passages threaded forward as grounding.
  3. Results are assembled; `requires_human_review` propagates upward if ANY step was unverified,
     flagged, or could not be grounded — so the needs-review posture is never lost.

This is general and reusable; nothing here is tied to any document class.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from schemas.common import ModelTier

from .base import Agent, AgentResult, LLMClient, resolve_tier
from .executor import Executor
from .reasoner import Reasoner, Step
from .researcher import Passage, Researcher, Retriever

__all__ = [
    "solve", "SolveResult", "Agent", "AgentResult", "LLMClient", "resolve_tier",
    "Reasoner", "Researcher", "Executor", "Retriever", "Passage", "Step",
]


@dataclass
class SolveResult:
    goal: str
    answer: str
    steps: list = field(default_factory=list)        # [{index, description, kind, tier}]
    passages: list = field(default_factory=list)     # Passage objects (each provenanced)
    provenance: list = field(default_factory=list)   # schemas.Provenance per stage
    requires_human_review: bool = False

    def cited_sources(self) -> list:
        return [p.value.provenance.note for p in self.passages]


def solve(goal: str, context: dict | None = None, *, cfg: dict,
          retriever: Retriever | None = None, llm: LLMClient | None = None) -> SolveResult:
    context = context or {}
    llm = llm or LLMClient(cfg)
    reasoner = Reasoner(cfg, llm=llm)
    researcher = Researcher(cfg, retriever=retriever, llm=llm)
    executor = Executor(cfg, llm=llm)

    plan = reasoner.run(goal)
    steps: list[Step] = plan.output
    provenance = [plan.provenance]
    passages: list[Passage] = []
    needs_review = plan.requires_human_review
    answer_parts: list[str] = []

    for step in steps:
        if step.kind == "research":
            r = researcher.run(step.description)
            passages.extend(r.output)
        else:
            r = executor.run(step.description,
                             {"tier": step.tier, "passages": passages, "goal": goal})
            if isinstance(r.output, str) and r.output.strip():
                answer_parts.append(r.output.strip())
        provenance.append(r.provenance)
        needs_review = needs_review or r.requires_human_review

    answer = answer_parts[-1] if answer_parts else "\n\n".join(answer_parts)
    return SolveResult(
        goal=goal,
        answer=answer,
        steps=[{"index": s.index, "description": s.description, "kind": s.kind,
                "tier": s.tier.value} for s in steps],
        passages=passages,
        provenance=provenance,
        requires_human_review=needs_review,
    )
