"""test_not_found.py: a "not found" answer is flagged, cites nothing, and never reads as grounded.

Runs the real task agents and the real Executor with the model stubbed, because what's under test is what
happens to the model's reply. The declining replies are real ones from a live model. No live services.
"""
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.agents.core import Retriever, SolveResult  # noqa: E402
from app.agents.core.base import CompletionResult, LLMClient  # noqa: E402
from app.agents.tasks.base import NOT_FOUND_MARKER, answer_coverage, not_found_message  # noqa: E402
from app.agents.tasks.general_assist import GeneralAssistAgent  # noqa: E402
from schemas.common import ModelTier  # noqa: E402
from schemas.jobs import ApplicationType, Job, JobInput  # noqa: E402

PASS = True


def check(label, ok, detail=""):
    global PASS
    PASS = PASS and bool(ok)
    print(f"  [{'PASS' if ok else 'FAIL'}] {label}" + (f": {detail}" if detail else ""))


REPLY = {"text": ""}
PROMPTS = []


def fake_complete_meta(self, prompt, *, system=None, **_kw):
    if system and "planning" in system:  # research plans first, and each step then gets the reply under test
        return CompletionResult(text="1. " + QUESTION, finish_reason="stop", empty=False, truncated=False)
    PROMPTS.append(prompt)
    text = REPLY["text"]
    return CompletionResult(text=text, finish_reason="stop", empty=not text.strip(), truncated=False)


LLMClient.complete_meta = fake_complete_meta
CFG = {"model_endpoint": "http://127.0.0.1:9/v1", "model_name": "none", "environment": "test"}
STORE = SimpleNamespace(points=[SimpleNamespace(payload={"text": "sprinkler system general notes for new buildings",
                                                         "source": "notes.pdf", "chunk_index": 1})])


def fake_solve(goal, *, cfg, retriever):
    """Plain chat plans first. The plan isn't under test, so this hands back what the Executor would."""
    return SolveResult(goal=goal, answer=REPLY["text"], steps=[], passages=retriever.search(goal), provenance=[],
                       requires_human_review=False)


def make_job(question, parameters):
    return Job(job_id="j1", application=ApplicationType.general_assist, model_tier=ModelTier.everyday,
               input=JobInput(instruction=question, parameters=parameters),
               created_at="2026-01-01T00:00:00Z", updated_at="2026-01-01T00:00:00Z")


def run(mode, question, reply, retriever=None):
    REPLY["text"] = reply
    job = make_job(question, {"mode": mode} if mode else {})
    return GeneralAssistAgent(CFG, solve=fake_solve, retriever=retriever or Retriever(STORE)).handle(job)


QUESTION = "What do the sprinkler system notes say for new buildings?"
print("=== test_not_found ===")

DECLINES = [
    NOT_FOUND_MARKER,
    f"{NOT_FOUND_MARKER}\nThe passages are about drainage.",
    "The provided sources do not contain any information about automatic sprinkler systems.",
    "The grounding passages from the firm's knowledge base do not contain specific information about the "
    "requirements for automatic sprinkler systems. Therefore, I cannot determine what the notes require.",
    "The organization's general notes do not contain specific information about fire-rated assemblies or egress "
    "requirements. The provided passages reference fire protection in the context of exterior walls.",
    "I cannot determine that from these passages.",
    "No information about this was provided.",
    "",
]
for reply in DECLINES:
    for mode in ("knowledge_qa", "research", None):
        r = run(mode, QUESTION, reply)
        name = f"{mode or 'chat'}: {(reply or '(empty reply)')[:44]!r}"
        ok = (r.requires_human_review and r.output["answer"] == not_found_message() and r.output["sources"] == []
              and r.output["citations"] == [] and r.detail.startswith("not found")
              and "grounded answer" not in r.detail and r.provenance_summary.startswith("not found"))
        check(f"{name} is flagged and cites nothing", ok, "" if ok else f"{r.detail} | {r.output}")

r = run("knowledge_qa", QUESTION, DECLINES[2])
check("what was searched stays available to a reviewer", r.output["searched"] == ["retrieved-from-kb: notes.pdf#chunk1"])
check("the statement says retrieval found nothing", r.output["answer"].startswith("Retrieval found nothing"))
check("and doesn't claim the records lack it", "may still be there" in r.output["answer"])

r = run("knowledge_qa", QUESTION, "")
check("the model is told how to decline", NOT_FOUND_MARKER in PROMPTS[-1])

ANSWER = "Yes, an automatic fire sprinkler system shall be installed in all new buildings, per NFPA 13."
for mode in ("knowledge_qa", "research", None):
    r = run(mode, QUESTION, ANSWER)
    ok = r.requires_human_review == (mode == "research") and r.output["answer"].startswith(ANSWER) and r.output["sources"] and r.output["citations"]
    check(f"{mode or 'chat'}: a real answer is cited, and only Research is flagged", ok, "" if ok else str(r.output))
check("a real answer reads as grounded", run("knowledge_qa", QUESTION, ANSWER).detail == "grounded answer")

PARTIAL = "New buildings need an automatic fire sprinkler system per NFPA 13. The passages don't address egress."
for mode in ("knowledge_qa", "research", None):
    r = run(mode, QUESTION, PARTIAL)
    check(f"{mode or 'chat'}: a partial answer is kept, and flagged",
          r.requires_human_review and r.output["answer"].startswith(PARTIAL) and r.output["citations"])
check("and doesn't read as fully grounded", run("knowledge_qa", QUESTION, PARTIAL).detail.startswith("partly grounded"))

EMPTY = Retriever(SimpleNamespace(points=[]))
for mode in ("knowledge_qa", "research", None):
    r = run(mode, QUESTION, "should never be used", retriever=EMPTY)
    check(f"{mode or 'chat'}: nothing retrieved says so, flagged",
          r.requires_human_review and r.output["answer"] == not_found_message() and r.output["citations"] == [])

job_session = make_job(QUESTION, {"mode": "knowledge_qa", "session_id": "conv-1"})
REPLY["text"] = DECLINES[2]
r = GeneralAssistAgent(CFG, retriever=Retriever(STORE)).handle(job_session)
check("a session question names the uploaded documents", "uploaded documents" in r.output["answer"])

check("an answer that names an absent section isn't a decline", answer_coverage("Section 6 requires sprinklers.") == "answered")

print(f"\n=== test_not_found: {'PASS' if PASS else 'FAIL'} ===")
sys.exit(0 if PASS else 1)
