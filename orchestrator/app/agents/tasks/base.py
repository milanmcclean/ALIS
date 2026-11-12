"""Task-agent base. Each task agent is THIN: it frames a Job and delegates to the agent core
(app/agents/core), never reimplementing reasoning/retrieval/execution.
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from schemas.common import ModelTier
from schemas.jobs import Job

from app.agents.core import Executor, Researcher, Retriever, solve as core_solve
from app.plugins import call_tool


def citations(passages: list) -> list:
    """Structured citations, so a client can separate the uploaded document from organization records."""
    out = []
    for p in passages:
        v = p.value.provenance
        out.append({"scope": v.source_scope or "curated", "filename": v.source_filename, "page": v.source_page,
                    "sheet": v.source_sheet, "relpath": v.source_relpath, "note": v.note, "score": round(p.score, 3)})
    return out


# Retrieving passages doesn't mean they answer the question. The model is asked for this marker when they
# don't, and its wording is checked too, because a model can ignore the instruction. A wrong match costs a
# review, while a miss presents "not found" as a grounded answer.
NOT_FOUND_MARKER = "NOT_IN_SOURCES"
_DECLINE = re.compile(
    r"\b(?:(?:do|does|did) not|don't|doesn't|didn't) (?:contain|include|provide|mention|address|cover|specify|state|say|"
    r"discuss|describe|answer|have)\b"
    r"|\bno (?:specific |relevant |direct |explicit )?(?:information|mention|details?|reference|passages?)\b"
    r"|\b(?:cannot|can't|can not|unable to) (?:determine|find|answer|confirm|locate)\b"
    r"|\bnot (?:mentioned|specified|addressed|covered|found|stated|provided|available)\b",
    re.IGNORECASE,
)
_SENTENCE_END = re.compile(r"(?<=[.!?])\s")


def not_found_message(session: bool = False) -> str:
    """What the user reads when retrieval didn't answer. It says the records may still hold the answer."""
    where = "the uploaded documents or the organization's records" if session else "the organization's records"
    return (f"Retrieval found nothing in {where} that answers this, so there is no grounded answer. "
            "Flagged for review: the answer may still be there, worded differently.")


def unavailable_message() -> str:
    """What the user reads when a request scoped to an uploaded document can't reach it — the document's
    processing failed or is still in progress, or it can't currently be accessed. This is distinct from a
    search that ran and found nothing; nothing is answered from other documents. Actionable: retry/re-upload."""
    return ("The uploaded document for this request couldn't be accessed — its processing may have failed or is "
            "still in progress. Nothing was answered from other documents. Re-upload or retry, then run this "
            "again. Flagged for review.")


def answer_coverage(text) -> str:
    """How an answer relates to its passages: "not_found", "partial", or "answered".

    "not_found" when it's empty, carries the marker, or opens by declining. "partial" when it answers,
    then declines part of the question later on, so a real answer is kept but still gets a review.
    """
    body = (text or "").strip() if isinstance(text, str) else ""
    if not body or NOT_FOUND_MARKER in body:
        return "not_found"
    if _DECLINE.search(_SENTENCE_END.split(body, maxsplit=1)[0]):
        return "not_found"
    return "partial" if _DECLINE.search(body) else "answered"


def grounded_answer(cfg: dict, retriever, question: str, *, tier=ModelTier.everyday, llm=None) -> dict:
    """Retrieve-first grounding: ALWAYS retrieve from the corpus, then (only if grounded) synthesize.

    QA/research must not depend on a planner choosing to retrieve — grounding is mandatory. Returns
    {found, answer, sources, citations, searched, passages, requires_review}. found=False means nothing
    answered the question, whether nothing was retrieved or what was retrieved didn't cover it. Then the
    answer is None, nothing is cited, and `searched` names what was looked at. Uses the core Researcher + Executor.
    """
    passages = Researcher(cfg, retriever=retriever, llm=llm).run(question).output
    sources = [p.value.provenance.note for p in passages]
    if not passages:
        return {"found": False, "answer": None, "sources": [], "citations": [], "searched": [], "passages": [],
                "requires_review": True}
    ex = Executor(cfg, llm=llm).run(question, {"passages": passages, "tier": tier, "not_found_marker": NOT_FOUND_MARKER})
    coverage = answer_coverage(ex.output)
    if coverage == "not_found" and ex.detail != "truncated":
        return {"found": False, "answer": None, "sources": [], "citations": [], "searched": sources, "passages": passages,
                "requires_review": True}
    return {"found": True, "answer": ex.output, "sources": sources, "citations": citations(passages), "searched": sources,
            "passages": passages, "requires_review": ex.requires_human_review or coverage == "partial"}


@dataclass
class TaskResult:
    """Uniform return the orchestrator consumes to update a Job."""
    application: str
    output: Any
    requires_human_review: bool
    provenance_summary: str
    output_ref: Optional[str] = None
    detail: str = ""
    log: list = field(default_factory=list)


class TaskAgent:
    """Base task agent. Holds config, the core `solve` (injectable for tests), and a retriever."""

    application: str
    name: str = "task"
    uses_model: bool = True

    def __init__(self, cfg: dict, solve: Callable = core_solve,
                 retriever: Optional[Retriever] = None):
        self.cfg = cfg
        self.solve = solve
        self.retriever = retriever
        self.tool_history: list[dict] = []

    def tool(self, name: str, **params):
        """Call a registered tool from agent code, with this job's retriever (session scope included).
        An unknown tool raises KeyError, and the job fails loudly rather than answering without it."""
        started = time.monotonic()
        try:
            result = call_tool(name, self.cfg, retriever=self.retriever, **params)
        except Exception as exc:  # noqa: BLE001 - record safe failure, then preserve the error
            self.tool_history.append({"name": name, "state": "failed", "error": type(exc).__name__,
                                      "duration_ms": round((time.monotonic() - started) * 1000, 1)})
            raise
        summary = {"name": name, "state": "completed",
                   "duration_ms": round((time.monotonic() - started) * 1000, 1)}
        if isinstance(result, dict):
            if "found" in result:
                summary["found"] = bool(result["found"])
            if isinstance(result.get("passages"), list):
                summary["passage_count"] = len(result["passages"])
            if isinstance(result.get("sources"), list):
                summary["source_count"] = len(result["sources"])
        self.tool_history.append(summary)
        return result

    def handle(self, job: Job) -> TaskResult:
        raise NotImplementedError
