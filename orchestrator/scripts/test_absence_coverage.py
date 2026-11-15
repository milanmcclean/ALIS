""""Not specified in the document" must say what it rests on.

Production answered a document-only request for exact processor / shade-motor / camera models with three firm
"Not specified in the ROM." statements - correct, and accepted - but cited one page while making a claim about the
whole document. Here, on the final user-visible answer through the real task agent:
  - the refusals are kept word for word (never softened), still flagged for review, still citing only the upload;
  - when every page was examined in full, the answer says so (the claim rests on the whole document);
  - when only part of the document was examined (a top-k slice, an unread page, a missing chunk, an upload still
    processing) the answer says exactly that, and that absence from the rest is NOT established;
  - "examined in full" in the not-found reply is no longer claimed when a chunk of a page is missing.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import answer_path_harness as H  # noqa: E402
import numeric_integrity_fixture as F  # noqa: E402
from app.agents.tasks.base import NOT_FOUND_MARKER  # noqa: E402
from app.agents.tasks.general_assist import GeneralAssistAgent  # noqa: E402
from app.evidence.coverage import document_coverage  # noqa: E402

PASSED: list[str] = []
FAILED: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    (PASSED if ok else FAILED).append(name)
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + ("" if ok else f"  -- {str(detail)[:700]}"))


def ask(question, reply, *, coverage=None, **retr):
    llm = F.ScriptedLLM(reply)
    retriever = F.retriever_for(question, **retr)
    job = H.make_job(question, session_id="conv-abs", mode="knowledge_qa")
    with F.patched_model(llm, **(coverage or {})):
        return GeneralAssistAgent(F.FLAGS, retriever=retriever).handle(job), llm


FULL = "Coverage: this conclusion rests on all 5 pages of Brackenfell Lodge ROM.pdf, each examined in full"

print("== the accepted refusal, with the whole document examined ==")
res, llm = ask(F.Q_MISSING_SPEC, F.MISSING_SPEC_ANSWER)
ans = res.output["answer"]
check("the three 'Not specified in the ROM.' statements are kept word for word", ans.startswith(F.MISSING_SPEC_ANSWER)
      and ans.count("Not specified in the ROM.") == 3, ans)
check("the answer now states that the conclusion rests on all 5 pages, not only the cited page", FULL in ans, ans)
check("still flagged for review, still 'partly grounded'", res.requires_human_review is True
      and res.detail == "partly grounded - flagged for review")
check("only the uploaded document is cited; curated organization records were never gathered",
      all(c["scope"] == "session" for c in res.output["citations"]) and "Tarnwick" not in llm.prompts[0]
      and "Orrin" not in ans)
check("the citations cover every page of the upload", {c["page"] for c in res.output["citations"]} == {1, 2, 3, 4, 5})
check("no model or manufacturer was invented by the added sentence", "HX-900" not in ans and "Orrin" not in ans)

print("\n== the same refusal when the examination was NOT document-wide ==")
res, _ = ask(F.Q_MISSING_SPEC, F.MISSING_SPEC_ANSWER, whole_document=False)
ans = res.output["answer"]
check("top-k only: 'all pages' is NOT claimed", FULL not in ans and "each examined in full" not in ans, ans)
check("top-k only: the answer says which pages were examined and that absence elsewhere is not established",
      "Coverage: only" in ans and "it is not established for the rest of the document" in ans, ans)
check("top-k only: the refusal itself is unchanged and still flagged", ans.startswith(F.MISSING_SPEC_ANSWER)
      and res.requires_human_review is True)
res, _ = ask(F.Q_MISSING_SPEC, F.MISSING_SPEC_ANSWER, drop=((2, 1),))
ans = res.output["answer"]
check("a chunk of page 2 missing from the index: 'all pages ... in full' is NOT claimed",
      FULL not in ans and "some pages were only partly examined" in ans, ans)
res, _ = ask(F.Q_MISSING_SPEC, F.MISSING_SPEC_ANSWER, coverage={"sheets_total": 6, "sheets_indexed": 5})
ans = res.output["answer"]
check("one page of the upload could not be read at ingest: says 5 of its 6 pages could be read",
      FULL not in ans and "5 of its 6 pages could be read" in ans, ans)
res, _ = ask(F.Q_MISSING_SPEC, F.MISSING_SPEC_ANSWER, coverage={"pending": 1})
check("an upload still processing: 'all pages' is NOT claimed",
      FULL not in res.output["answer"] and "still being processed" in res.output["answer"], res.output["answer"])

print("\n== the not-found reply ('examined in full') ==")
decline = ("The automation processor model, the shade motor model and the camera part numbers are each not stated in "
           "the uploaded document. " + NOT_FOUND_MARKER)
res, _ = ask(F.Q_MISSING_SPEC, decline)
ans = res.output["answer"]
check("whole document examined: 'was examined in full ... not specified in it' (unchanged, firm, flagged)",
      "was examined in full" in ans and "not specified in it" in ans and res.requires_human_review is True
      and NOT_FOUND_MARKER not in ans, ans)
res, _ = ask(F.Q_MISSING_SPEC, decline, drop=((4, 1),))
ans = res.output["answer"]
check("a chunk of page 4 missing: 'examined in full' is no longer claimed (pages are listed instead)",
      "examined in full" not in ans and "was examined (pages 1, 2, 3, 4, 5 of 5)" in ans
      and "not specified in it" in ans, ans)

print("\n== no coverage sentence where none belongs ==")
res, _ = ask(F.Q_QUANTITIES, F.QUANTITIES_ANSWER)
check("an answer that reports nothing as absent gets no coverage sentence", "Coverage:" not in res.output["answer"])
res, _ = ask(F.Q_RANKING, F.wrong_production_shape())
check("a computed ranking gets no coverage sentence", "Coverage:" not in res.output["answer"])

print("\n== coverage is decided from the passages themselves ==")
q = F.Q_MISSING_SPEC
import app.uploads.sessions as sessions  # noqa: E402
_orig = sessions.coverage
sessions.coverage = lambda cfg, sid: {"uploads": 1, "pending": 0, "sheets_indexed": 5, "sheets_total": 5}
try:
    all_ps = F.retriever_for(q).search(q)
    cov = document_coverage(F.FLAGS, "conv-abs", all_ps)
    check("every chunk of every page -> full", cov.full and len(cov.pages_complete) == 5 and not cov.pages_partial)
    for missing in range(len(all_ps)):
        part = all_ps[:missing] + all_ps[missing + 1:]
        if document_coverage(F.FLAGS, "conv-abs", part).full:
            check("any single missing chunk -> not full", False, f"missing passage {missing}")
            break
    else:
        check(f"any single missing chunk (each of {len(all_ps)} tried) -> not full", True)
finally:
    sessions.coverage = _orig

total = len(PASSED) + len(FAILED)
print(f"\n{'FAIL' if FAILED else 'PASS'}: test_absence_coverage ({len(PASSED)}/{total} passed, {len(FAILED)} failed)")
sys.exit(1 if FAILED else 0)
