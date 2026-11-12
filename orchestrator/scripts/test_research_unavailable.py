#!/usr/bin/env python3
"""Research over an unavailable uploaded document, through the real ResearcherAgent.

A research request whose uploaded session document can't be searched must come back as an actionable "the document
couldn't be accessed" result. It must never research the organization's other records (project B) instead, and the
exception must not become a generic job failure.

Negative control: the unwrapped inner method (_run_research) raises SessionUnavailable, which shows the hazard the
handle() wrapper guards against is real, while handle() returns the safe result. Only the planner model is stubbed;
the retriever failure interrupts the real research path at corpus_search, before any execution or synthesis call.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.agents.tasks.researcher_agent import ResearcherAgent  # noqa: E402
from app.uploads.retrieval import SessionRetriever, SessionUnavailable  # noqa: E402

RESULTS: list[bool] = []


def check(label: str, ok: bool, detail: str = "") -> None:
    RESULTS.append(ok)
    print(f"  [{'PASS' if ok else 'FAIL'}] {label}" + ("" if ok else f"  -- {detail}"))


class _Prov:
    def __init__(self):
        self.source_scope = "curated"
        self.note = "curated: Org/Selvarin MEP Checklist.pdf"


class _Val:
    def __init__(self, t):
        self.value = t
        self.provenance = _Prov()


class P:
    def __init__(self, t):
        self.value = _Val(t)
        self.score = 0.9


class FailingSession:                       # the uploaded (session) document's index can't be reached
    def search(self, q, k=5, min_score=None):
        raise RuntimeError("Qdrant 500: collection unavailable")


class CuratedB:                             # a different project's organization records
    def search(self, q, k=3):
        return [P("Project B Selvarin: squash court, steam room, rooftop observatory budget $604,900")]


class _StubRes:
    def __init__(self, text):
        self.text = text
        self.truncated = False
        self.empty = not text.strip()


class StubLLM:                              # the plan succeeds, so the real path reaches the (failing) retriever
    def complete_meta(self, prompt, system=None, tier=None, max_tokens=None, temperature=0.0, **kw):
        return _StubRes("1. Look up the Kestrelmoor budget in the archive\n"
                        "2. Summarize the Kestrelmoor budget totals")


def job(instr="Compare the Kestrelmoor budget against our other recent projects", session_id="conv-x"):
    return SimpleNamespace(application="researcher", job_id="job-research-1", progress=None,
                           input=SimpleNamespace(instruction=instr, parameters={"session_id": session_id}))


CFG = {"vector_store_backend": "stub"}


# Research is not document-restricted (curated_reference defaults to True). Even so, a FAILED session search must
# not be silently replaced by research over other records.
def make_retr():
    return SessionRetriever(FailingSession(), CuratedB(), curated_reference=True)


# --- negative control: the unwrapped inner method raises SessionUnavailable ---
inner_raised = False
try:
    ResearcherAgent(CFG, retriever=make_retr(), llm=StubLLM())._run_research(job())
except SessionUnavailable:
    inner_raised = True
except Exception as e:  # noqa: BLE001 — any other error means the setup never reached the retriever
    check("control setup reached the retriever (no unrelated error)", False, f"{type(e).__name__}: {e}")
check("CONTROL: unwrapped research path RAISES SessionUnavailable (the hazard is real)", inner_raised,
      "the inner path did not raise, so the control is vacuous")

# --- the wrapped entry point returns the actionable unavailable state ---
raised = False
res = None
try:
    res = ResearcherAgent(CFG, retriever=make_retr(), llm=StubLLM()).handle(job())
except Exception as e:  # noqa: BLE001
    raised = True
    check("handle did not raise/500 on an unavailable document", False, f"{type(e).__name__}: {e}")

if res is not None:
    body = json.dumps(res.output)
    ans = (res.output or {}).get("answer", "")
    check("handle did not raise/500 on an unavailable document", not raised)
    check("answer is the actionable unavailable state (not 'not found', not a summary)",
          "couldn't be accessed" in ans and "Retrieval found nothing" not in ans, f"answer={ans[:120]!r}")
    check("NO other-project (Project B) evidence leaked into the research result (source isolation)",
          "Project B" not in body and "squash" not in body and "steam room" not in body and "604,900" not in body)
    check("flagged for human review", bool(getattr(res, "requires_human_review", False)))
    check("provenance states the document was unavailable, not answered from other documents",
          "unavailable" in (res.provenance_summary or "").lower())
else:
    for label in ("answer is the actionable unavailable state", "no Project B leak", "flagged for review",
                  "provenance states unavailable"):
        check(label, False, "no result (exception path)")

failed = RESULTS.count(False)
print(f"\n{'FAIL' if failed else 'PASS'}: test_research_unavailable ({failed} failed)")
sys.exit(1 if failed else 0)
