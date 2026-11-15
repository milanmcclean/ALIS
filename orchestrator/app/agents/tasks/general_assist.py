"""General assist — the umbrella handler for the general_assist ApplicationType.

Dispatches by an optional `mode` parameter to the knowledge-Q&A or research task agents, and
otherwise runs a plain grounded chat through the core. This is what the interface's plain chat and
its "knowledge Q&A" / "research" modes route to (all general_assist Jobs, distinguished by mode).
"""
from __future__ import annotations

from schemas.common import ModelTier
from schemas.jobs import Job

from app.agents.core import solve as core_solve
from app.query_scope import credential_request, document_coverage_intent, feedback_message

from .base import (TaskAgent, TaskResult, answer_coverage, citations, deliverable, examined_document_answer,
                   not_found_message, unavailable_message, with_absence_coverage)
from .declare import UIMode, capability
from .knowledge_qa import KnowledgeQAAgent, account_access_result, feedback_result
from .researcher_agent import ResearcherAgent


@capability("general_assist", tier=ModelTier.everyday, modes=(
    # The neutral home, not a sidebar capability. Hidden keeps it a routing target for prompts sent from
    # the home, and for restoring old general-assist conversations.
    UIMode(id="general_assist", label="Assistant", blurb="General help, grounded in the corpus.",
           hidden=True, order=10),
    UIMode(id="knowledge_qa", label="Grounded Q&A", blurb="Answers grounded in the private corpus, with citations.",
           parameters={"mode": "knowledge_qa"}, order=20),
    UIMode(id="research", label="Research",
           blurb="Compare past work in the organization's archive. Web search is not enabled here.",
           parameters={"mode": "research"}, order=30),
))
class GeneralAssistAgent(TaskAgent):
    name = "general_assist"

    def __init__(self, cfg, solve=core_solve, retriever=None):
        super().__init__(cfg, solve=solve, retriever=retriever)

    def handle(self, job: Job) -> TaskResult:
        mode = (job.input.parameters.get("mode") or "general").lower()
        # A request for a password / sign-in credential is answered the same way in every mode, before any
        # retrieval: a credential is not a document, and a search miss must not read as "it may still be there".
        if credential_request(job.input.instruction or ""):
            return account_access_result(job)
        # Feedback on an earlier answer or the interface asks for nothing and cannot be acted on (no earlier turn
        # reaches this job): it gets a truthful note rather than model commentary on the documents.
        if feedback_message(job.input.instruction or ""):
            return feedback_result(job)
        if mode == "knowledge_qa":
            return KnowledgeQAAgent(self.cfg, solve=self.solve, retriever=self.retriever).handle(job)
        if mode == "research":
            return ResearcherAgent(self.cfg, solve=self.solve, retriever=self.retriever).handle(job)

        # plain general chat — grounded by whatever the retriever has, but free-form
        prompt = job.input.instruction or ""
        if not prompt.strip():
            return TaskResult(job.application, output="", requires_human_review=False,
                              provenance_summary="empty prompt", detail="noop")
        res = self.solve(prompt, cfg=self.cfg, retriever=self.retriever)
        if res.document_unavailable:
            return TaskResult(
                application=job.application,
                output={"answer": unavailable_message(), "sources": [], "citations": [], "searched": []},
                requires_human_review=True,
                provenance_summary="uploaded document unavailable — not answered from other documents",
                detail="document unavailable - flagged for review",
                log=["uploaded document unavailable: refused rather than substitute unrelated records"],
            )
        if not res.passages:
            # RAG-first + never-fabricate: with NO grounding retrieved, REFUSE - do not free-associate
            # an ungrounded answer (e.g. an invented "10 ft" with sources=[]). With a populated index, corpus questions retrieve passages and this path answers grounded.
            return TaskResult(
                application=job.application,
                output={"answer": not_found_message(bool(job.input.parameters.get("session_id"))),
                        "sources": [], "citations": [], "searched": []},
                requires_human_review=True,
                provenance_summary="not found: 0 passages retrieved",
                detail="not found - flagged for review",
                log=["ungrounded synthesis refused: 0 grounding passages"],
            )
        coverage = answer_coverage(res.answer)
        if coverage == "not_found":
            session_id = job.input.parameters.get("session_id")
            # Examined the uploaded document but the requested detail is absent -> say so precisely, citing only
            # the uploaded document, rather than the generic retrieval-failure message.
            intent = document_coverage_intent(prompt)
            examined = examined_document_answer(self.cfg, session_id, res.passages, res.answer,
                                                whole_document=intent is not None,
                                                asked_for_specifics=intent in ("specification", "enumeration"))
            if examined:
                return TaskResult(
                    application=job.application, output=examined, requires_human_review=True,
                    provenance_summary=(f"examined the uploaded document; requested detail not specified "
                                        f"({len(examined['citations'])} page(s) examined)"),
                    detail="examined - detail not specified - flagged for review",
                )
            searched = res.cited_sources()
            return TaskResult(
                application=job.application,
                output={"answer": not_found_message(bool(session_id)),
                        "sources": [], "citations": [], "searched": searched},
                requires_human_review=True,
                provenance_summary=f"not found: {len(searched)} passage(s) searched, none answered this",
                detail="not found - flagged for review",
            )
        answer = res.answer
        if coverage == "partial":
            answer = with_absence_coverage(self.cfg, job.input.parameters.get("session_id"), res.passages, answer)
        answer, withheld = deliverable(answer, prompt)
        notes = [getattr(p, "note", None) for p in list(getattr(res, "provenance", None) or [])[1:]]
        return TaskResult(
            application=job.application,
            output={"answer": answer, "sources": res.cited_sources(), "citations": citations(res.passages)},
            requires_human_review=res.requires_human_review or coverage == "partial" or withheld,
            provenance_summary=f"general assist; {len(res.passages)} grounding passage(s)",
            detail="general chat",
            log=[f"evidence: {n}" for n in notes if n][-3:],
        )
