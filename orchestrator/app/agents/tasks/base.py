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
    # Blanks before a line break are taken from the start of their run only, so a long run with no break is crossed once.
    return re.sub(r"[ \t]{2,}", " ", re.sub(r"(?:(?<![ \t])[ \t]+)?\n[ \t]*", "\n", t)).strip()


def _describe_pages(pages: list) -> str:
    seen = sorted({p for p in pages if isinstance(p, int)})
    if not seen:
        return ""
    return (f"page {seen[0]}" if len(seen) == 1 else "pages " + ", ".join(str(p) for p in seen))


def examined_document_answer(cfg: dict, session_id, passages: list, model_text, *,
                             whole_document: bool = False, asked_for_specifics: bool = True) -> Optional[dict]:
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
    if whole_document and total and len(distinct_pages) >= int(total) and _examined_in_full(cfg, session_id, sp):
        scope = f"The uploaded document ({doc}) was examined in full"
    elif where:
        scope = f"The uploaded document ({doc}) was examined ({where}" + (f" of {total}" if total else "") + ")"
    else:
        scope = f"The uploaded document ({doc}) was examined"
    if asked_for_specifics:
        header = (f"{scope}. The specific item(s) requested are not specified in it — it documents the project's "
                  "systems and scope rather than selecting exact product models. No unrelated records were used; "
                  "flagged for review.")
    else:
        # The request was not a lookup of specific items (models, part numbers), so nothing is said about product
        # models: only what is true of any such miss. The model's own text is not appended here - for a message
        # that asked for nothing specific it is commentary, not a finding.
        header = (f"{scope}. Nothing in it answers this request as it was worded. No unrelated records were used; "
                  "flagged for review.")
    body = strip_marker(model_text)
    negative = re.search(r"\bnot\b|\bno\b|unspecified|not stated|not specified|does not|doesn't|n't", body, re.I)
    answer = f"{header}\n\n{body}" if (asked_for_specifics and len(body) > 40 and negative) else header
    notes = [p.value.provenance.note for p in sp]
    return {"answer": answer, "sources": notes, "citations": citations(sp), "searched": notes}


# Executor results whose text the program rendered itself (see app/agents/core/executor.py).
PROGRAM_RENDERED = ("deterministic", "deterministic-refused", "withheld")


def _examined_in_full(cfg: dict, session_id, session_passages: list) -> bool:
    """Whether these passages are every chunk of every page of the session's uploads. Passages that carry no
    chunk position (older rows) cannot show a gap, so they do not block the claim the page count supports."""
    if any(not isinstance(getattr(p.value.provenance, "source_chunk", None), int) for p in session_passages):
        return True
    try:
        from app.evidence.coverage import document_coverage
        cov = document_coverage(cfg, session_id, session_passages)
        return bool(cov and cov.full)
    except Exception:  # noqa: BLE001 — when coverage cannot be established, "in full" is not claimed
        return False


def absence_coverage_note(cfg: dict, session_id, passages: list) -> Optional[str]:
    """One sentence, written by the program, saying what a "not specified in the document" conclusion rests on.

    A model that reports an item as absent usually cites the one page that prompted the conclusion, which reads as
    if only that page was looked at. This states the actual coverage: the whole document when every page was
    examined in full, otherwise exactly which pages were - in which case absence from the rest of the document is
    NOT established and the sentence says so. It never softens the conclusion itself. None when no uploaded
    passage was examined."""
    if not session_id:
        return None
    try:
        from app.evidence.coverage import document_coverage
        cov = document_coverage(cfg, session_id, passages)
    except Exception:  # noqa: BLE001
        cov = None
    if cov is None:
        return None
    doc = cov.documents[0] if len(cov.documents) == 1 else "the uploaded documents"
    seen = sorted({pg for _d, pg in cov.pages_complete + cov.pages_partial if isinstance(pg, int)})
    where = _describe_pages(seen)
    if cov.full:
        n = int(cov.sheets_total)
        return (f"Coverage: this conclusion rests on all {n} page{'s' if n != 1 else ''} of {doc}, each examined in "
                "full - not only on the page(s) cited above.")
    limits = []
    if cov.sheets_total and cov.sheets_indexed is not None and cov.sheets_indexed < cov.sheets_total:
        limits.append(f"{cov.sheets_indexed} of its {cov.sheets_total} pages could be read")
    if cov.pending:
        limits.append("part of it is still being processed")
    if cov.pages_partial:
        limits.append("some pages were only partly examined")
    examined = f"{where} of {doc}" if where else doc
    if cov.sheets_total and where:
        examined = f"{where} of {cov.sheets_total} in {doc}"
    detail = f" ({'; '.join(limits)})" if limits else ""
    return (f"Coverage: only {examined} {'was' if len(seen) == 1 else 'were'} examined{detail}, so this shows the item "
            "is absent from the text examined - it is not established for the rest of the document.")


def with_absence_coverage(cfg: dict, session_id, passages: list, answer: str) -> str:
    """The answer with the coverage sentence appended, when it reports something as absent from an upload."""
    if not isinstance(answer, str) or not _DECLINE.search(answer):
        return answer
    note = absence_coverage_note(cfg, session_id, passages)
    return f"{answer.rstrip()}\n\n{note}" if note else answer


def account_access_message() -> str:
    """What the user reads when they ask the assistant for a password or other sign-in credential. Nothing is
    searched, disclosed, reset or changed; the message points at the real recovery route."""
    return ("ALIS can't look up, show, or reset passwords or other sign-in details. They are not kept in the "
            "documents ALIS searches, so nothing was searched for this and no account information was disclosed or "
            "changed. If you are locked out or have forgotten your password, use \"Need help signing in?\" on the "
            "sign-in page to send a recovery request; an administrator reviews it and resets access after "
            "confirming who you are. You can also contact your ALIS administrator directly.")


def feedback_message_reply() -> str:
    """What the user reads when a message is feedback on an earlier answer or the interface and asks for nothing.
    Every statement in it is about how the system works; none is about the documents."""
    return ("This reads as feedback on an earlier answer or on the interface, not as a question about the documents, "
            "so ALIS has not searched anything or produced a new answer. Each message is handled on its own: ALIS "
            "does not see the earlier answers in this conversation, so it cannot revise one from a comment. To get a "
            "corrected answer, ask the question again. To record a decision on a specific answer, use the review "
            "controls on that answer; this message has not been recorded as a review decision.")


def deliverable(answer, question: str = "") -> tuple:
    """Last check before an answer leaves a task: (text, withheld). Text that repeats the program's internal
    instructions is replaced whole by the withheld notice - it is never trimmed and passed along."""
    from app.evidence.boundary import WITHHELD, leaked_internal
    if isinstance(answer, str) and leaked_internal(answer, quoted_by_user=(question,)):
        return WITHHELD, True
    return answer, False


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
    evidence_note = getattr(ex.provenance, "note", None)
    if ex.detail in PROGRAM_RENDERED:
        # The program wrote this text itself (a computed table result, a refusal to compute one, or a withheld
        # answer). It is not model prose, so it is not read for decline wording: it is delivered as it stands,
        # with exactly the review posture the Executor gave it.
        return {"found": True, "answer": ex.output, "sources": sources, "citations": citations(passages),
                "searched": sources, "passages": passages, "requires_review": ex.requires_human_review,
                "evidence_note": evidence_note, "program_rendered": True}
    coverage = answer_coverage(ex.output)
    if coverage == "not_found" and ex.detail != "truncated":
        return {"found": False, "answer": None, "sources": [], "citations": [], "searched": sources, "passages": passages,
                "requires_review": True,
                "examined_session": bool(_session_passages(passages)), "model_text": ex.output,
                "evidence_note": evidence_note}
    return {"found": True, "answer": ex.output, "sources": sources, "citations": citations(passages), "searched": sources,
            "passages": passages, "requires_review": ex.requires_human_review or coverage == "partial",
            "evidence_note": evidence_note, "declines_part": coverage == "partial"}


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
