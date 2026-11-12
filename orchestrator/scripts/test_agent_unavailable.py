#!/usr/bin/env python3
"""Grounded Q&A over an unavailable uploaded document, through the real KnowledgeQAAgent.

A request scoped to an uploaded document whose index can't be searched must come back as an actionable "the document
couldn't be accessed" result: not an answer grounded on another project's curated records, not an exception that
fails the job, and not "not found", which would imply the document lacks the answer.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.agents.tasks.knowledge_qa import KnowledgeQAAgent  # noqa: E402
from app.uploads.retrieval import SessionRetriever  # noqa: E402

RESULTS: list[bool] = []


def check(label: str, ok: bool, detail: str = "") -> None:
    RESULTS.append(ok)
    print(f"  [{'PASS' if ok else 'FAIL'}] {label}" + ("" if ok else f"  -- {detail}"))


class _Prov:
    def __init__(self, scope="curated"):
        self.source_scope = scope
        self.note = "curated: Org/Selvarin MEP Checklist.pdf"


class _Val:
    def __init__(self, t):
        self.value = t
        self.provenance = _Prov()


class P:
    def __init__(self, t):
        self.value = _Val(t)
        self.score = 0.9


class FailingSession:                       # project A (uploaded) can't be searched
    def search(self, q, k=5, min_score=None):
        raise RuntimeError("Qdrant 500: collection unavailable")


class CuratedB:                             # project B: an unrelated organization record
    def search(self, q, k=3):
        return [P("Project B Selvarin MEP: squash court, steam room, rooftop observatory")]


def job(instr, session_id="conv-x"):
    return SimpleNamespace(application="knowledge_qa",
                           input=SimpleNamespace(instruction=instr, parameters={"session_id": session_id}))


CFG = {"vector_store_backend": "stub"}

# a document-restricted retriever over an unavailable session, beside a project-B curated corpus
retr = SessionRetriever(FailingSession(), CuratedB(), curated_reference=False)
agent = KnowledgeQAAgent(CFG, retriever=retr)

raised = False
error = ""
res = None
try:
    res = agent.handle(job("Give a low-voltage coordination checklist based only on the uploaded Kestrelmoor document"))
except Exception as e:  # noqa: BLE001 — an exception here would fail the job
    raised = True
    error = f"{type(e).__name__}: {e}"

check("agent did not raise/500 on an unavailable document", not raised,
      f"{error} propagated out of the agent (the job would fail)")
if res is not None:
    body = json.dumps(res.output if hasattr(res, "output") else res)
    ans = (res.output or {}).get("answer", "") if hasattr(res, "output") else ""
    check("answer is the actionable unavailable state (not curated, not 'not found')",
          "couldn't be accessed" in ans and "Project B" not in body and "squash court" not in body
          and "Retrieval found nothing" not in ans, f"answer={ans[:120]!r}")
    check("no Project B / curated evidence in the result (source isolation)",
          "Project B" not in body and "MEP Checklist" not in body and "squash" not in body)
    check("flagged for human review", bool(getattr(res, "requires_human_review", False)))
else:
    check("answer is the actionable unavailable state", False, "no result (exception path)")
    check("no Project B / curated evidence", False, "no result")
    check("flagged for human review", False, "no result")

failed = RESULTS.count(False)
print(f"\n{'FAIL' if failed else 'PASS'}: test_agent_unavailable ({failed} failed)")
sys.exit(1 if failed else 0)
