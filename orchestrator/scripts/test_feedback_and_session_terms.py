"""Three corrections found by running the answer gates against a real model.

1. FEEDBACK. A user's criticism of an answer, typed as a normal message, went down the document-question path:
   the real model echoed the message, commented on the document and restated the budget range, and the program
   put "the specific item(s) requested are not specified in it ... rather than selecting exact product models" in
   front of it - a statement that was false for that message. Feedback that asks for nothing now gets a short,
   truthful reply with no retrieval and no model call. The guard is as narrow as the credential guard.
2. THE NOT-FOUND PREFACE. The "exact product models" wording is now used only for requests that did ask for
   specific items; any other miss over an examined upload says only what is true of it.
3. THE UPLOAD DROPPING OUT OF ITS OWN CONVERSATION. An ordinary question that calls the document by a word found
   nowhere in it ("the ROM") scored every passage under the lexical floor; with the short question also under the
   cosine floor, no uploaded passage was returned and the answer was "retrieval found nothing". In a collection
   holding only a conversation's uploads the lexical share is now taken over the terms the upload contains.
   Curated retrieval is unchanged.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import answer_path_harness as H  # noqa: E402
import numeric_integrity_fixture as F  # noqa: E402
from app.agents.tasks.base import NOT_FOUND_MARKER, feedback_message_reply, not_found_message  # noqa: E402
from app.agents.tasks.general_assist import GeneralAssistAgent  # noqa: E402
from app.query_scope import feedback_message  # noqa: E402
from app.uploads.retrieval import SessionRetriever  # noqa: E402
from training.rag.hybrid import Doc, LexicalIndex  # noqa: E402
from training.rag.retrieval import QdrantRetriever  # noqa: E402

PASSED: list[str] = []
FAILED: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    (PASSED if ok else FAILED).append(name)
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + ("" if ok else f"  -- {str(detail)[:600]}"))


print("== 1. feedback about an earlier answer or the interface ==")
MSG = feedback_message_reply()
IS_FEEDBACK = [F.Q_CRITICISM, "The previous answer is wrong.", "That response was not acceptable.",
               "Your answer includes an unrelated budget total.",
               "The interface is confusing and the last answer repeated internal text.",
               "The answer is correct, but the response shows internal instructions."]
NOT_FEEDBACK = ["That answer is wrong. What is the correct total?",
                "The previous answer is wrong, redo it using only page 5.",
                "The answer should include page numbers, please add them.", "Is the previous answer correct?",
                "Summarize the uploaded document.", F.Q_QUANTITIES, F.Q_RANKING, F.Q_MISSING_SPEC,
                "The response time requirement in the spec is 4 hours.",
                "The result of the load calculation is on page 3 and includes shading.",
                "The document includes a budget on page 5.",
                "The interface between the lighting system and the shades is wrong.",
                "The contractor's response to RFI 12 was not acceptable.", "The response to RFI 12 was not acceptable.",
                "The response from the architect includes revised sheets.", "The ROM is wrong about the camera count.",
                "Thanks, that is correct.", "whats my password", "", "x" * 3000 + " the answer is wrong"]
check(f"all {len(IS_FEEDBACK)} feedback phrasings are recognised", all(feedback_message(q) for q in IS_FEEDBACK),
      [q[:50] for q in IS_FEEDBACK if not feedback_message(q)])
check(f"none of {len(NOT_FEEDBACK)} questions, instructions or statements about documents is taken as feedback",
      not any(feedback_message(q) for q in NOT_FEEDBACK), [q[:60] for q in NOT_FEEDBACK if feedback_message(q)])


class Spy:
    calls = 0

    def search(self, query, k=5, min_score=None):
        Spy.calls += 1
        return []


for mode in ("general", "knowledge_qa", "research"):
    for sid in (None, "conv-fb"):
        llm = F.ScriptedLLM("MODEL SHOULD NOT BE ASKED")
        Spy.calls = 0
        with F.patched_model(llm):
            res = GeneralAssistAgent(F.FLAGS, solve=lambda *a, **k: (_ for _ in ()).throw(AssertionError("solver ran")),
                                     retriever=Spy()).handle(H.make_job(F.Q_CRITICISM, session_id=sid, mode=mode))
        check(f"mode={mode}, {'with' if sid else 'no'} upload: the truthful note, nothing searched, model not asked",
              res.output["answer"] == MSG and Spy.calls == 0 and not llm.prompts and res.output["sources"] == []
              and res.requires_human_review is False and res.detail == "feedback acknowledged", res.output["answer"])
low = MSG.lower()
check("the note says nothing about the documents and holds no figure",
      "$" not in MSG and not any(ch.isdigit() for ch in MSG) and "examined" not in low and "not specified" not in low)
check("the note says what is true: nothing searched, earlier answers are not visible, not a review decision",
      "has not searched anything" in low and "does not see the earlier answers" in low
      and "not been recorded as a review decision" in low and "ask the question again" in low, MSG)
res, llm = F.ask("That answer is wrong. What is the high-end estimate for Distributed Audio?",
                 "The high-end estimate for Distributed Audio is $243,815.")
check("a complaint that also asks a question is answered as a question",
      len(llm.prompts) == 1 and "$243,815" in res.output["answer"] and res.output["answer"] != MSG)

print("\n== 2. the not-found preface says only what is true ==")
other = "Does the uploaded Brackenfell Lodge ROM describe a wine cellar cooling system?"
res, llm = F.ask(other, "The passages describe network, lighting, shading and audio. " + NOT_FOUND_MARKER)
ans = res.output["answer"]
check("a miss on a request that named no specific items: no 'product models' claim, no model commentary appended",
      "was examined" in ans and "Nothing in it answers this request as it was worded" in ans
      and "product models" not in ans and "specific item(s) requested" not in ans and "The passages describe" not in ans
      and NOT_FOUND_MARKER not in ans and res.requires_human_review is True, ans)
check("it still cites only the uploaded document", all(c["scope"] == "session" for c in res.output["citations"]))
res, llm = F.ask(F.Q_MISSING_SPEC, "The processor model, shade motor model and camera part numbers are each not stated "
                 "in the uploaded document. " + NOT_FOUND_MARKER)
ans = res.output["answer"]
check("a miss on a request for exact models keeps the original wording and the model's stated finding",
      "The specific item(s) requested are not specified in it" in ans and "product models" in ans
      and "are each not stated" in ans and res.requires_human_review is True, ans)

print("\n== 3. the uploaded document stays in its own conversation ==")
Q = "What does the ROM say about motorized shading?"


class LowCosine:
    """Every passage scores under the 0.55 floor, as the real embedder did for this short question."""

    def many(self, texts):
        return [[1.0, 0.0] if t.startswith("What does") else [0.3, 0.954] for t in texts]


def retriever(filename, scope="session", floor=0.55, pages=F.PAGES):
    emb = LowCosine()

    class E:
        embed = staticmethod(lambda t: emb.many([t])[0])
    return QdrantRetriever(store=F.chunked_store(E, pages, filename=filename, scope=scope), embed_fn=emb.many,
                           min_score=floor)


for name in ("upload.pdf", "Brackenfell Lodge ROM.pdf"):
    got = SessionRetriever(retriever(name), None).search(Q, k=5)
    pages = sorted({p.value.provenance.source_page for p in got})
    check(f"uploaded as {name!r}: the passages that hold 'motorized shading' are returned (pages {pages})",
          len(got) >= 1 and set(pages) <= {2, 4, 5} and 5 in pages
          and all("shad" in p.value.value.lower() for p in got), pages)
got = SessionRetriever(retriever("upload.pdf"), None).search("What does the ROM say about the wine cellar zebra?", k=5)
check("a question none of whose own terms occur in the upload still returns nothing (off-topic stays off-topic)",
      got == [], [p.value.provenance.source_page for p in got])
Q2 = "What does the proposal say about optical fiber, redundant switching and structural backing?"
r2 = retriever("upload.pdf")
got = r2.search(Q2, k=5)
shares = {r2._index.docs[i].id: r2._index.coverage(Q2, i, known_only=True)[0] for i in range(len(r2._index))}
returned = {(p.value.provenance.source_page, p.value.provenance.source_chunk) for p in got}
below = [pid for pid, v in shares.items() if 0 < v < 0.6]
check("the floor itself is not lowered: a passage holding only a minority of the question's known terms is left out",
      got and below and all(tuple(int(x) for x in pid.split("::")[1:]) not in returned for pid in below)
      and all(shares[f"session::{pg}::{ch}"] >= 0.6 for pg, ch in returned), f"{shares} {returned}")
idx = LexicalIndex(Doc(i, t, "upload.pdf") for i, (_p, t) in enumerate(F.PAGES))
strict = [round(idx.coverage(Q, i)[0], 2) for i in range(len(idx))]
known = [round(idx.coverage(Q, i, known_only=True)[0], 2) for i in range(len(idx))]
check("the default measure is unchanged (a term found nowhere counts against every passage) - curated behaviour",
      max(strict) < 0.6 and max(known) == 1.0, f"{strict} {known}")
curated = retriever("upload.pdf", scope="curated")
check("a CURATED collection is not treated as a session: the same question still returns nothing under the floors",
      curated.search(Q, k=5) == [] and curated._index_session is False)
sess = retriever("upload.pdf")
sess.search(Q, k=5)
check("a collection of session passages only is recognised as a session collection", sess._index_session is True)
res, llm = F.ask(Q, "Motorized shades are proposed throughout, 48 in total [src: uploaded-document: Brackenfell "
                 "Lodge ROM.pdf p.4 sheet p4].")
check("end to end: the ordinary shading question is answered from the upload",
      len(llm.prompts) == 1 and "uploaded-document: Brackenfell Lodge ROM.pdf" in llm.prompts[0]
      and "Motorized shades" in res.output["answer"]
      and any(c["scope"] == "session" for c in res.output["citations"])
      and res.output["answer"] != not_found_message(True), res.output["answer"])

total = len(PASSED) + len(FAILED)
print(f"\n{'FAIL' if FAILED else 'PASS'}: test_feedback_and_session_terms ({len(PASSED)}/{total} passed, {len(FAILED)} failed)")
sys.exit(1 if FAILED else 0)
