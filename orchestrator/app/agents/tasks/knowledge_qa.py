"""Grounded Q&A — answer NL questions over the organization's corpus, always with source provenance.

Retrieval-first via the core (grounded_answer): it ALWAYS retrieves, then synthesizes only if
grounded. If what it retrieves doesn't answer the question, it says retrieval found nothing and flags the
result for review, rather than inventing an answer or a citation.
"""
from __future__ import annotations

from schemas.jobs import ApplicationType, Job

from app.query_scope import credential_request, document_coverage_intent, feedback_message

from .base import (TaskAgent, TaskResult, account_access_message, deliverable, examined_document_answer,
                   feedback_message_reply, grounded_answer, not_found_message, unavailable_message,
                   with_absence_coverage)
from .declare import named_agent


@named_agent
class KnowledgeQAAgent(TaskAgent):
    application = ApplicationType.general_assist  # surfaced as the "knowledge Q&A" interface mode
    name = "knowledge_qa"

    def handle(self, job: Job) -> TaskResult:
        question = job.input.instruction or ""
        if not question.strip():
            return TaskResult(job.application, output="No question was asked.", requires_human_review=True,
                              provenance_summary="no question provided", detail="empty question")
        if credential_request(question):
            return account_access_result(job)
        if feedback_message(question):
            return feedback_result(job)
        from app.uploads.retrieval import SessionUnavailable
        try:
            g = grounded_answer(self.cfg, self.retriever, question)
        except SessionUnavailable:
            # The uploaded document this question is scoped to can't be reached — do not answer from the
            # curated corpus and do not call it "not found" (which would imply the document lacks the answer).
            return TaskResult(job.application,
                              output={"answer": unavailable_message(), "sources": [], "citations": [], "searched": []},
                              requires_human_review=True,
                              provenance_summary="uploaded document unavailable — not answered from other documents",
                              detail="document unavailable - flagged for review",
                              log=["uploaded document unavailable: refused rather than substitute unrelated records"])
        if not g["found"]:
            session_id = job.input.parameters.get("session_id")
            # If the uploaded document was examined but the requested detail is absent, say THAT precisely
            # (not specified in the examined document) — distinct from a retrieval failure, and never citing
            # unrelated records. Falls back to the generic message for a genuine retrieval miss.
            intent = document_coverage_intent(question)
            examined = examined_document_answer(self.cfg, session_id, g.get("passages") or [], g.get("model_text"),
                                                whole_document=intent is not None,
                                                asked_for_specifics=intent in ("specification", "enumeration"))
            if examined:
                return TaskResult(job.application, output=examined, requires_human_review=True,
                                  provenance_summary=(f"examined the uploaded document; requested detail not "
                                                      f"specified ({len(examined['citations'])} page(s) examined)"),
                                  detail="examined - detail not specified - flagged for review",
                                  log=["uploaded document examined; requested specifics not stated in it"])
            # never fabricate: no grounding => say so
            return TaskResult(job.application,
                              output={"answer": not_found_message(bool(session_id)),
                                      "sources": [], "citations": [], "searched": g["searched"]},
                              requires_human_review=True,
                              provenance_summary=f"not found: {len(g['searched'])} passage(s) searched, none answered this",
                              detail="not found - flagged for review", log=[f"searched: {g['searched']}"])
        answer, review = g["answer"], g["requires_review"]
        log = [f"sources: {g['sources']}"]
        if g.get("evidence_note"):
            log.append(f"evidence: {g['evidence_note']}")      # which answer path ran, for the job record
        if not g.get("program_rendered"):
            # A "not specified in the document" statement is given the coverage it actually rests on.
            answer = with_absence_coverage(self.cfg, job.input.parameters.get("session_id"), g["passages"], answer)
        answer, withheld = deliverable(answer, question)
        if withheld:
            review = True
            log.append("answer withheld: it repeated internal instruction text")
        return TaskResult(
            application=job.application,
            output={"answer": answer, "sources": g["sources"], "citations": g["citations"]},
            requires_human_review=review,
            provenance_summary=f"answered from {len(g['sources'])} source(s): {g['sources']}",
            detail="partly grounded - flagged for review" if review else "grounded answer",
            log=log,
        )


def feedback_result(job: Job) -> TaskResult:
    """The reply to feedback about an earlier answer or the interface. No retrieval, no model call."""
    return TaskResult(job.application,
                      output={"answer": feedback_message_reply(), "sources": [], "citations": [], "searched": []},
                      requires_human_review=False,
                      provenance_summary="feedback message: nothing asked, so nothing searched or generated",
                      detail="feedback acknowledged",
                      log=["feedback about an earlier answer or the interface recognised: no retrieval, no model call"])


def account_access_result(job: Job) -> TaskResult:
    """The reply to a request for a password or other sign-in credential. No retrieval, no model call."""
    return TaskResult(job.application,
                      output={"answer": account_access_message(), "sources": [], "citations": [], "searched": []},
                      requires_human_review=False,
                      provenance_summary="account-access request: directed to the recovery process; nothing searched",
                      detail="account access guidance",
                      log=["account-access request recognised: no retrieval, no model call, nothing disclosed"])
