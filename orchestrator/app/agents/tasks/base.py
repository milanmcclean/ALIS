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


def _session_passages(passages: list) -> list:
    return [p for p in passages if getattr(p.value.provenance, "source_scope", None) == "session"]


def strip_marker(text) -> str:
    """The model's text with the not-found marker removed and whitespace tidied."""
    t = (text or "").replace(NOT_FOUND_MARKER, " ") if isinstance(text, str) else ""
    return re.sub(r"[ \t]{2,}", " ", re.sub(r"[ \t]*\n[ \t]*", "\n", t)).strip()


def _describe_pages(pages: list) -> str:
    seen = sorted({p for p in pages if isinstance(p, int)})
    if not seen:
        return ""
    return (f"page {seen[0]}" if len(seen) == 1 else "pages " + ", ".join(str(p) for p in seen))


def examined_document_answer(cfg: dict, session_id, passages: list, model_text, *,
                             whole_document: bool = False) -> Optional[dict]:
    """When an uploaded document WAS examined but the requested detail is absent, build a precise
    negative-answer payload instead of the generic retrieval-failure message. It (a) names the examined
    document, (b) states the detail is not specified in it, (c) is calibrated by how much of the document
    was examined (so it never over-claims a specification is "definitely absent" without coverage), and
    (d) cites ONLY the uploaded document, never curated records. Returns None when no uploaded-document
    passage was examined — the caller then falls back to the generic retrieval-failure message, which is
    the correct response to a genuine retrieval miss or an unavailable source.
    """
    if not session_id:
        return None
    sp = _session_passages(passages)
    if not sp:
        return None
    names = sorted({(p.value.provenance.source_filename or "the uploaded document") for p in sp})
    doc = names[0] if len(names) == 1 else ", ".join(names)
    pages_seen = [p.value.provenance.source_page for p in sp]
    total = None
    try:
        from app.uploads import sessions
        total = (sessions.coverage(cfg, session_id) or {}).get("sheets_total")
    except Exception:  # noqa: BLE001 — coverage is a calibration nicety, never a hard dependency
        total = None
    distinct_pages = sorted({p for p in pages_seen if isinstance(p, int)})
    where = _describe_pages(distinct_pages)
    # "Examined in full" may be claimed ONLY when the retrieval actually scanned the whole document (a
    # coverage-intent question routed to document_passages). Top-k retrieval can touch >= sheets_total distinct
    # pages via one chunk each while leaving most chunks unread, so "in full" off a top-k miss would turn a
    # retrieval gap into a confident false "not specified" — the exact fail-closed error to avoid.
    if whole_document and total and len(distinct_pages) >= int(total):
        scope = f"The uploaded document ({doc}) was examined in full"
    elif where:
        scope = f"The uploaded document ({doc}) was examined ({where}" + (f" of {total}" if total else "") + ")"
    else:
        scope = f"The uploaded document ({doc}) was examined"
    header = (f"{scope}. The specific item(s) requested are not specified in it — it documents the project's "
              "systems and scope rather than selecting exact product models. No unrelated records were used; "
              "flagged for review.")
    body = strip_marker(model_text)
    negative = re.search(r"\bnot\b|\bno\b|unspecified|not stated|not specified|does not|doesn't|n't", body, re.I)
    answer = f"{header}\n\n{body}" if (len(body) > 40 and negative) else header
    notes = [p.value.provenance.note for p in sp]
    return {"answer": answer, "sources": notes, "citations": citations(sp), "searched": notes}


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
                "requires_review": True, "examined_session": False, "model_text": None}
    ex = Executor(cfg, llm=llm).run(question, {"passages": passages, "tier": tier, "not_found_marker": NOT_FOUND_MARKER})
    coverage = answer_coverage(ex.output)
    if coverage == "not_found" and ex.detail != "truncated":
        return {"found": False, "answer": None, "sources": [], "citations": [], "searched": sources, "passages": passages,
                "requires_review": True,
                "examined_session": bool(_session_passages(passages)), "model_text": ex.output}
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
