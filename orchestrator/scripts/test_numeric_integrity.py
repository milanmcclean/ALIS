"""Numerical accuracy and evidence integrity on the real answer path.

Every check here asserts on the FINAL USER-VISIBLE ANSWER: a question goes through the real task agent
(general_assist -> knowledge_qa), the real SessionRetriever / QdrantRetriever over a store chunked by the real
chunk_document, the real Executor and the real table engine. Only the model is scripted - and it is scripted to
do the things the production model did (repeat an instruction block, substitute its own ranking, truncate a
percentage), so what is proven is that the pipeline does not deliver them.

The document is the fictional "Brackenfell Lodge" ROM in numeric_integrity_fixture.py. Expected values are
worked out in this file from the fixture's rows, never taken from the engine.

Case A (internal directive in the answer / unrequested budget total)
Case B (wrong ranking / wrong percentage) and the required regression list:
  the exact wording of the question that failed - alternate phrasings - High-column-first layout - reversed Low/High
  presentation - rows with swapped labels - same figures in a different order - mixed-page retrieval - incomplete
  table - ambiguous table - incorrect model-proposed percentages - the unrelated page-4 quantities question - a
  correct page-5 budget question.
"""
from __future__ import annotations

import random
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import numeric_integrity_fixture as F  # noqa: E402
from app.agents.core.executor import Executor  # noqa: E402
from app.agents.tasks.base import NOT_FOUND_MARKER, answer_coverage  # noqa: E402
from app.evidence import boundary  # noqa: E402
from app.query_scope import calculation_request, document_coverage_intent  # noqa: E402

PASSED: list[str] = []
FAILED: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    (PASSED if ok else FAILED).append(name)
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + ("" if ok else f"  -- {str(detail)[:700]}"))


def states_ranking(answer: str, rows: list, total: int, *, column: int = 2, percent: bool = True) -> tuple:
    """Whether `answer` lists exactly `rows` in order, each with its amount, percentage and division equation."""
    at = [answer.find(r[0]) for r in rows]
    if any(a < 0 for a in at) or at != sorted(at):
        return False, f"labels missing or out of order: {at}"
    for i, r in enumerate(rows):
        end = at[i + 1] if i + 1 < len(rows) else len(answer)
        seg = answer[at[i]:end]
        if F.money(r[column]) not in seg:
            return False, f"{r[0]}: amount {F.money(r[column])} not with its label"
        if percent:
            if f"{F.pct(r[column], total)}%" not in seg:
                return False, f"{r[0]}: percentage {F.pct(r[column], total)}% not with its label"
            if not re.search(rf"{r[column]:,}\s*[÷/]\s*{total:,}", seg):
                return False, f"{r[0]}: division equation not shown"
    return True, ""


def has_internal_text(answer: str) -> bool:
    return bool(boundary.leaked_internal(answer)) or "COMPUTED FROM THE SOURCE TABLE" in answer \
        or "do not recompute" in answer or "state this EXACTLY" in answer


TOP3 = F.top()
OTHERS = [r for r in F.ROWS if r not in TOP3]
BUDGET_FIGURES = [F.money(F.HIGH_TOTAL), F.money(F.LOW_TOTAL)] + [f"{r[2]:,}" for r in F.ROWS]
WRONG = F.wrong_production_shape()
TRUNCATED_SECOND = str(int(TOP3[1][2] * 1000 // F.HIGH_TOTAL) / 10)       # 16.9: truncated, not rounded
assert F.pct(TOP3[1][2], F.HIGH_TOTAL) != TRUNCATED_SECOND and f"{TRUNCATED_SECOND}%" in WRONG
assert "Lighting Control System" in WRONG and "Lighting Control System" not in [r[0] for r in TOP3]

# =====================================================================================================
print("== Case A: the page-4 quantities question gets its quantities and nothing about the budget ==")
res, llm = F.ask(F.Q_QUANTITIES, F.QUANTITIES_ANSWER)
ans = res.output["answer"]
check("A1 the question is not a calculation request ('total number of' is a count, not a budget total)",
      calculation_request(F.Q_QUANTITIES) is None)
check("A1 the quantities answer is delivered exactly as the model wrote it", ans == F.QUANTITIES_ANSWER, ans)
check("A1 a count is never a budget total, even when the thing counted is budget rows",
      calculation_request("What is the total number of budget line items on page 5?") is None
      and calculation_request("How many budget categories are there in total?") is None)
check("A1 no budget figure, total or computed statement is in the answer",
      not any(f in ans for f in BUDGET_FIGURES) and "$" not in ans and "total of the" not in ans.lower()
      and "computed" not in ans.lower(), ans)
check("A1 no internal instruction text is in the answer", not has_internal_text(ans), ans)
check("A1 nothing computed was offered to the model (no computed-evidence line in the prompt)",
      len(llm.prompts) == 1 and "computed by ALIS" not in llm.prompts[0] and "EXACTLY" not in llm.prompts[0])
check("A1 the uploaded-document-only restriction kept curated organization records out of the evidence",
      "Tarnwick" not in llm.prompts[0] and "[src: retrieved-from-kb" not in llm.prompts[0]
      and all(c["scope"] == "session" for c in res.output["citations"]), res.output["sources"])
check("A1 page 4 is cited and the result is not sent to review", any(c["page"] == 4 for c in res.output["citations"])
      and res.requires_human_review is False and res.detail == "grounded answer", res.detail)

print("\n== Case A: a draft that repeats the retired instruction block is never shown ==")
OLD_LEAK = (F.QUANTITIES_ANSWER + "\n\nCOMPUTED FROM THE SOURCE TABLE (program-computed; state this EXACTLY, do not "
            f"recompute):  \n- Total of the high column: {F.money(F.HIGH_TOTAL)}")
res, llm = F.ask(F.Q_QUANTITIES, OLD_LEAK)
ans = res.output["answer"]
check("A2 the production-shaped leaked answer is NOT delivered", "COMPUTED FROM THE SOURCE TABLE" not in ans
      and F.money(F.HIGH_TOTAL) not in ans and "do not recompute" not in ans, ans)
check("A2 it is withheld whole (not trimmed and passed along) and flagged for review",
      ans == boundary.WITHHELD and res.requires_human_review is True, ans)

print("\n== Case A: criticism typed as a normal follow-up message ==")
from app.agents.tasks.base import feedback_message_reply  # noqa: E402

check("A3 a remark ABOUT a budget total is not a request to compute one", calculation_request(F.Q_CRITICISM) is None)
res, llm = F.ask(F.Q_CRITICISM, "COMPUTED FROM THE SOURCE TABLE (program-computed; state this EXACTLY, do not "
                 f"recompute):  \nTotal of the high column: {F.money(F.HIGH_TOTAL)}")
ans = res.output["answer"]
check("A3 the criticism is recognised as feedback: nothing is searched and the model is not asked",
      ans == feedback_message_reply() and len(llm.prompts) == 0 and res.output["sources"] == []
      and res.detail == "feedback acknowledged", ans)
check("A3 the reply carries no budget figure, no computed content and no internal instruction",
      not any(f in ans for f in BUDGET_FIGURES) and "$" not in ans and not has_internal_text(ans), ans)
check("A3 nothing the program says in it is about the document (no 'examined', no 'not specified')",
      "examined" not in ans and "not specified" not in ans and "Brackenfell" not in ans, ans)
# A remark the feedback guard does NOT take (it asks something) goes to the model; the old failure shape - the
# model answering with the instruction block - is still never shown.
remark = "The earlier total looked wrong to me. What does page 4 say about cameras?"
res, llm = F.ask(remark, "COMPUTED FROM THE SOURCE TABLE (program-computed; state this EXACTLY, do not "
                 f"recompute):  \nTotal of the high column: {F.money(F.HIGH_TOTAL)}")
ans = res.output["answer"]
check("A3 on the model path, a reply that is the instruction block again is NOT delivered, and nothing was computed",
      len(llm.prompts) >= 1 and all("computed by ALIS" not in p for p in llm.prompts)
      and ans == boundary.WITHHELD and F.money(F.HIGH_TOTAL) not in ans and res.requires_human_review is True, ans)

print("\n== Case A: an instruction can not come out as an answer (structural) ==")
# Every piece of program-written prompt text is declared; take a real prompt apart and show nothing else is in it.
import app.agents.core.executor as ex_mod  # noqa: E402

res, llm = F.ask(F.Q_QUANTITIES, F.QUANTITIES_ANSWER)
prompt = llm.prompts[0]
retrieved = F.retriever_for(F.Q_QUANTITIES).search(F.Q_QUANTITIES)
evidence = "\n".join(f"- {p.value.value}  [src: {p.value.provenance.note}]" for p in retrieved)
rebuilt = (f"{ex_mod._STEP}\n\nSTEP: {F.Q_QUANTITIES}\n\n{ex_mod._GROUNDING}\n{evidence}\n\n{ex_mod._SESSION_NOTE}"
           f"\n\n{ex_mod._MARKER_BEFORE} {NOT_FOUND_MARKER} {ex_mod._MARKER_AFTER}")
check("A4 the whole prompt is exactly: declared instructions + the user's step + the evidence passages",
      prompt == rebuilt and all(x in boundary.declared() for x in (ex_mod._STEP, ex_mod._GROUNDING,
                                                                   ex_mod._SESSION_NOTE, ex_mod._MARKER_BEFORE,
                                                                   ex_mod._MARKER_AFTER)),
      f"len {len(prompt)} vs {len(rebuilt)}")
res_r, llm_r = F.ask(F.Q_RANKING, WRONG)
retrieved_r = F.retriever_for(F.Q_RANKING).search(F.Q_RANKING)
evidence_r = "\n".join(f"- {p.value.value}  [src: {p.value.provenance.note}]" for p in retrieved_r)
extra = llm_r.prompts[0].replace(evidence_r, "").replace(F.Q_RANKING, "")
for piece in boundary.declared():
    extra = extra.replace(piece, "")
extra = extra.replace(NOT_FOUND_MARKER, "").replace("STEP:", "").strip()
check("A4 for a calculation request the ONLY addition to the prompt is one evidence line with its own source label",
      extra.startswith("- By High value, the highest line items in the table on page 5") and extra.count("\n") == 0
      and extra.endswith("[src: computed by ALIS from uploaded-document: Brackenfell Lodge ROM.pdf p.5 sheet p5]"),
      extra[:400])
check("A4 the system prompt is a declared instruction", llm.systems[0] in boundary.declared())
for instr in [d for d in boundary.declared() if d not in boundary.RETIRED]:
    echoed = f"Here is what I found. {instr} The document lists 31 music zones."
    r2, _ = F.ask(F.Q_QUANTITIES, echoed)
    if r2.output["answer"] != boundary.WITHHELD or not r2.requires_human_review:
        check(f"A4 an answer echoing a current instruction is withheld: {instr[:50]!r}", False, r2.output["answer"])
        break
else:
    check("A4 an answer echoing ANY current instruction (each one tried) is withheld whole and flagged", True)
# a model that copies the computed-evidence line copies data, and data is checked like any other figure
check("A4 the computed evidence handed to the model contains no instruction wording",
      all(w not in F.ask(F.Q_RANKING, WRONG)[1].prompts[0].split("[src: computed by ALIS")[0].splitlines()[-1]
          for w in ("EXACTLY", "do not", "must", "state this", "recompute")))
check("A4 a user quoting the leaked words back is not itself treated as a leak",
      boundary.leaked_internal('You printed "program-computed; state this EXACTLY, do not recompute" at me.',
                               quoted_by_user=('You printed "program-computed; state this EXACTLY, do not recompute" '
                                               'at me.',)) is None)

# =====================================================================================================
print("\n== Case B: the exact failed production prompt; the model substitutes its own ranking and percentages ==")
req = calculation_request(F.Q_RANKING)
check("B1 the prompt is read as: top 3, HIGHEST (\"ranked from highest to lowest\" is the order, not the end), "
      "High column, with percentages to 1 place, page 5 only",
      req is not None and req.op == "rank" and req.n == 3 and req.largest and req.column == "high"
      and req.want_percent and req.decimals == 1 and req.page == 5 and int(req.quoted_total) == F.HIGH_TOTAL, req)
check("B1 the engine is given the whole uploaded document, not a relevance slice",
      document_coverage_intent(F.Q_RANKING) == "calculation")
res, llm = F.ask(F.Q_RANKING, WRONG)
ans = res.output["answer"]
ok, why = states_ranking(ans, TOP3, F.HIGH_TOTAL)
check("B1 the final answer ranks the true top three with their amounts, percentages and division equations", ok,
      why + "\n" + ans)
check("B1 the model's substituted item (the lighting row) is not in the final answer",
      "Lighting Control System" not in ans, ans)
check("B1 the model's truncated percentage is not in the final answer; the correctly rounded one is",
      f"{TRUNCATED_SECOND}%" not in ans and f"{F.pct(TOP3[1][2], F.HIGH_TOTAL)}%" in ans, ans)
check("B1 the answer cites page 5 of the uploaded document and names it as the table's page",
      "[src: uploaded-document: Brackenfell Lodge ROM.pdf p.5 sheet p5]" in ans and "page 5" in ans, ans)
check("B1 only the three requested items are listed - no other category, no combined categories",
      not any(r[0] in ans for r in OTHERS) and not any(s in ans for s in ("Infrastructure", "Entertainment",
                                                                           "Security and Communications")), ans)
check("B1 no unrelated calculation: the Low total, the questionnaire and curated records are absent",
      F.money(F.LOW_TOTAL) not in ans and "Tarnwick" not in ans and "Enhanced" not in ans, ans)
check("B1 the job record says what happened (the model draft failed the check and was replaced)",
      any("deterministic-table check FAILED" in line for line in res.log), res.log)
check("B1 the delivered answer is a normal grounded answer (reads as answered, no instruction text)",
      answer_coverage(ans) == "answered" and not has_internal_text(ans) and res.requires_human_review is False)

print("\n== Case B: a correct page-5 budget answer from the model is delivered as written ==")
GOOD = F.correct_model_answer()
res, llm = F.ask(F.Q_RANKING, GOOD)
check("B2 a correct model answer passes the final check and is delivered verbatim, unflagged",
      res.output["answer"] == GOOD and res.requires_human_review is False
      and any("verified in the final answer" in line for line in res.log), res.output["answer"])

print("\n== Case B: incorrect model-proposed percentages / swapped figures / a declined answer ==")
one_wrong_pct = GOOD.replace(f"{F.pct(TOP3[1][2], F.HIGH_TOTAL)}%", f"{TRUNCATED_SECOND}%")
assert one_wrong_pct != GOOD
swapped = GOOD.replace(F.money(TOP3[0][2]), "@@").replace(F.money(TOP3[1][2]), F.money(TOP3[0][2])) \
    .replace("@@", F.money(TOP3[1][2]))
invented = GOOD + f"\nTogether these three come to {F.money(TOP3[0][2] + TOP3[1][2] + TOP3[2][2] + 1000)}."
four = GOOD + f"\n4. Televisions Budget — {F.money(207330)}"
wrong_pct_valid_elsewhere = GOOD.replace(f"{F.pct(TOP3[1][2], F.HIGH_TOTAL)}%", f"{F.pct(TOP3[2][2], F.HIGH_TOTAL)}%", 1)
for name, draft in [("one percentage truncated instead of rounded", one_wrong_pct),
                    ("the right labels with two amounts swapped", swapped),
                    ("a correct ranking plus an invented combined figure", invented),
                    ("a percentage that belongs to a different row", wrong_pct_valid_elsewhere),
                    ("the model declines (NOT_IN_SOURCES)", NOT_FOUND_MARKER),
                    ("an empty reply", ""),
                    ("the ranking in the wrong order", "\n".join(reversed(GOOD.splitlines())))]:
    res, _ = F.ask(F.Q_RANKING, draft)
    ans = res.output["answer"]
    ok, why = states_ranking(ans, TOP3, F.HIGH_TOTAL)
    check(f"B3 not delivered as-is -> the computed ranking is shown instead: {name}",
          ok and ans != draft and f"{TRUNCATED_SECOND}%" not in ans and "NOT_IN_SOURCES" not in ans
          and "Retrieval found nothing" not in ans, why + "\n" + ans)
res, _ = F.ask(F.Q_RANKING, four)
check("B3 a correct top three followed by a fourth true row is still a true statement and is allowed",
      res.output["answer"] == four)

print("\n== Case B: alternate phrasings of the top-three ranking ==")
PHRASINGS = [
    "Rank the top 3 high-end budget categories by cost in the uploaded Brackenfell Lodge ROM, each as a percentage "
    "of the high-end total.",
    "What are the three most expensive line items in the Brackenfell Lodge budget by high estimate, with each one's "
    "percentage of the high-end total?",
    "From page 5 only, list the 3 largest high-end budget line items and show each as a share of the "
    f"{F.money(F.HIGH_TOTAL)} total.",
    "Which three budget line items have the highest high-end estimates? Give the percentage of the total for each.",
    "Top three budget items by high estimate, please - list them with dollar amounts and percentages of the total.",
    "Using only the uploaded ROM, show the three costliest budget categories (high-end figures), in descending "
    "order, with percentages.",
    "Identify the 3 budget line items with the largest high-end estimates, from highest to lowest, and give each "
    "one's percentage of the high-end total rounded to one decimal place.",
    "Can you rank the three highest high-end budget estimates and give their percentage of the total?",
    # the list order followed directly by a value noun: still the HIGHEST three, not "lowest cost"
    "List the three highest high-end budget estimates from highest to lowest cost, with each one's percentage of the "
    "high-end total.",
]
for q in PHRASINGS:
    res, _ = F.ask(q, WRONG)
    ok, why = states_ranking(res.output["answer"], TOP3, F.HIGH_TOTAL)
    check(f"B4 {q[:78]}...", ok and "Lighting Control System" not in res.output["answer"],
          why + "\n" + res.output["answer"])
# other directions / columns / counts, each against arithmetic done here
low3 = F.top(column=1)
res, _ = F.ask("Rank the top 3 budget line items by their low-end estimate.", WRONG)
ok, why = states_ranking(res.output["answer"], low3, F.LOW_TOTAL, column=1, percent=False)
check("B4 'by their low-end estimate' ranks by the Low column (a different set), stable on the tied pair", ok,
      why + "\n" + res.output["answer"])
bottom2 = F.top(n=2, largest=False)
res, _ = F.ask("What are the two lowest high-end budget estimates?", WRONG)
ok, why = states_ranking(res.output["answer"], bottom2, F.HIGH_TOTAL, percent=False)
check("B4 'the two lowest' returns the two SMALLEST high-end items, lowest first", ok, why + "\n" + res.output["answer"])
res, _ = F.ask("Which budget line item has the largest high-end estimate?", WRONG)
check("B4 'which ... has the largest' returns exactly one item", F.money(TOP3[0][2]) in res.output["answer"]
      and TOP3[1][0] not in res.output["answer"], res.output["answer"])
res, _ = F.ask("Rank the top 3 budget line items by cost.", WRONG)
ok, why = states_ranking(res.output["answer"], TOP3, F.HIGH_TOTAL, percent=False)
check("B4 no column named on a Low/High table -> High is used and the answer says so", ok
      and "names neither the Low nor the High column" in res.output["answer"], why + "\n" + res.output["answer"])
res, _ = F.ask("Show the three highest high-end budget estimates as percentages of the total, to two decimal places.",
               WRONG)
check("B4 'two decimal places' is honoured", f"{F.pct(TOP3[1][2], F.HIGH_TOTAL, 2)}%" in res.output["answer"],
      res.output["answer"])

print("\n== Case B: layouts ==")
# High column printed first
hi_first = F.budget_page(headers=("High", "Low"), value_order=("high", "low"))
res, _ = F.ask(F.Q_RANKING, WRONG, pages=F.PAGES[:4] + [(5, hi_first)])
ok, why = states_ranking(res.output["answer"], TOP3, F.HIGH_TOTAL)
check("B5 High-column-first layout: ranked by the High column, percentages against the High total", ok,
      why + "\n" + res.output["answer"])
# reversed presentation: headers say Low then High, but each row gives its larger figure first
reversed_vals = F.budget_page(headers=("Low", "High"), value_order=("high", "low"))
res, llm = F.ask(F.Q_RANKING, WRONG, pages=F.PAGES[:4] + [(5, reversed_vals)])
ans = res.output["answer"]
check("B5 reversed Low/High presentation (figures contradict the headers): fails closed, asks for human review",
      "has not produced this ranking" in ans and "human review" in ans and res.requires_human_review is True
      and not any(F.money(r[2]) in ans for r in TOP3) and len(llm.prompts) == 0, ans)
# the table printed bottom-up
res, _ = F.ask(F.Q_RANKING, WRONG, pages=F.PAGES[:4] + [(5, F.budget_page(list(reversed(F.ROWS)), inline_last=False))])
ok, why = states_ranking(res.output["answer"], TOP3, F.HIGH_TOTAL)
check("B5 the same table printed in reverse row order gives the same ranking", ok, why + "\n" + res.output["answer"])

print("\n== Case B: rows with swapped labels / the same figures in a different order ==")
swap = {"Motorized Shading": "Lighting Control System", "Lighting Control System": "Motorized Shading"}
relabelled = [(swap.get(r[0], r[0]), r[1], r[2], r[3]) for r in F.ROWS]
exp = F.top(relabelled)
assert exp[0][0] == "Lighting Control System"
res, _ = F.ask(F.Q_RANKING, WRONG, pages=F.PAGES[:4] + [(5, F.budget_page(relabelled))])
ok, why = states_ranking(res.output["answer"], exp, F.HIGH_TOTAL)
check("B6 swapped labels: each amount stays with the label printed on ITS row in THIS document", ok
      and "Motorized Shading" not in res.output["answer"], why + "\n" + res.output["answer"])
for seed in (1, 2, 3):
    shuffled = [(r[0], r[1], r[2], None) for r in F.ROWS]
    random.Random(seed).shuffle(shuffled)
    res, _ = F.ask(F.Q_RANKING, WRONG, pages=F.PAGES[:4] + [(5, F.budget_page(shuffled, inline_last=False))])
    ok, why = states_ranking(res.output["answer"], TOP3, F.HIGH_TOTAL)
    check(f"B6 same figures, different row order (shuffle {seed}): same ranking", ok, why + "\n" + res.output["answer"])
# the same VALUES attached to different labels must follow the labels
rotated = [(F.ROWS[(i + 5) % 12][0], r[1], r[2], None) for i, r in enumerate(F.ROWS)]
res, _ = F.ask(F.Q_RANKING, WRONG, pages=F.PAGES[:4] + [(5, F.budget_page(rotated, inline_last=False))])
ok, why = states_ranking(res.output["answer"], F.top(rotated), F.HIGH_TOTAL)
check("B6 same figures on rotated labels: the ranking follows the document's own row-to-label pairing", ok,
      why + "\n" + res.output["answer"])

print("\n== Case B: mixed-page retrieval ==")
FLAGS = F.FLAGS
p5 = F.passage(F.PAGE5, 5)
p4a, p4b = F.passage(F.PAGE4.strip()[:1200], 4, 0), F.passage(F.PAGE4.strip()[1050:], 4, 1)
p3, p1 = F.passage(F.PAGE3.strip(), 3), F.passage(F.PAGE1.strip(), 1)
for name, ps in [("budget page + questionnaire + narrative (the production top-k set)", [p5, p3, p1, p4a]),
                 ("questionnaire first", [p4a, p4b, p5]), ("budget page alone", [p5])]:
    llm = F.ScriptedLLM(WRONG)
    out = Executor(FLAGS, llm=llm).run(F.Q_RANKING, {"passages": ps, "not_found_marker": NOT_FOUND_MARKER})
    ok, why = states_ranking(out.output, TOP3, F.HIGH_TOTAL)
    check(f"B7 {name}: the budget table alone is ranked; no row from another page joins it",
          ok and "TVs between" not in out.output and "Enhanced" not in out.output, why + "\n" + out.output)
curated_budget = F.passage(F.budget_page([(r[0], r[1], r[2] * 2, r[3]) for r in F.ROWS]), 5, filename="Other.pdf",
                           scope="curated")
llm = F.ScriptedLLM(WRONG)
out = Executor(FLAGS, llm=llm).run(F.Q_RANKING, {"passages": [curated_budget]})
check("B7 a budget table in a CURATED record is never computed over (no uploaded passage -> engine does not engage)",
      out.detail == "ok" and "computed by ALIS" not in llm.prompts[0])
out = Executor(FLAGS, llm=F.ScriptedLLM(WRONG)).run(F.Q_RANKING, {"passages": [curated_budget, p5]})
ok, why = states_ranking(out.output, TOP3, F.HIGH_TOTAL)
check("B7 curated table alongside the uploaded one: only the uploaded table is ranked", ok, why + "\n" + out.output)
res, llm = F.ask(F.Q_RANKING.replace("page 5", "page 4"), WRONG)
ans = res.output["answer"]
check("B7 'using only page 4' is respected: the page-5 table is NOT used, and the result fails closed",
      "has not produced this ranking" in ans and not any(F.money(r[2]) in ans for r in TOP3)
      and res.requires_human_review is True, ans)

print("\n== Case B: incomplete budget table ==")
long_rows = F.ROWS + [(f"Allowance Group {i}", 1000 + i, 2000 + i, None) for i in range(1, 31)]
long_page = F.budget_page(long_rows, inline_last=False)
assert len(long_page.strip()) > 1200
first_chunk_only = F.passage(long_page.strip()[:1200], 5, 0)
llm = F.ScriptedLLM(WRONG)
out = Executor(FLAGS, llm=llm).run(F.Q_RANKING.replace(F.money(F.HIGH_TOTAL), "high-end"),
                                   {"passages": [first_chunk_only]})
check("B8 only the first chunk of a longer budget page is in hand: fails closed (the model is not asked)",
      out.detail == "deterministic-refused" and out.requires_human_review is True and len(llm.prompts) == 0
      and "only part of this page's text was retrieved" in out.output and "human review" in out.output, out.output)
res, llm = F.ask(F.Q_RANKING.replace(F.money(F.HIGH_TOTAL), "high-end"), WRONG, pages=F.PAGES[:4] + [(5, long_page)])
ok, why = states_ranking(res.output["answer"], F.top(long_rows), sum(r[2] for r in long_rows))
check("B8 the same long page with ALL its chunks is reassembled and ranked correctly", ok,
      why + "\n" + res.output["answer"])
res, llm = F.ask(F.Q_RANKING.replace(F.money(F.HIGH_TOTAL), "high-end"), WRONG,
                 pages=F.PAGES[:4] + [(5, long_page)], drop=((5, 1),))
check("B8 a chunk of the budget page missing from the store: fails closed",
      "has not produced this ranking" in res.output["answer"] and res.requires_human_review is True,
      res.output["answer"])
missing_row = F.budget_page(F.ROWS[:3] + F.ROWS[4:], totals=(F.LOW_TOTAL, F.HIGH_TOTAL))     # the top row is gone
res, llm = F.ask(F.Q_RANKING, WRONG, pages=F.PAGES[:4] + [(5, missing_row)])
ans = res.output["answer"]
check("B8 a row is missing (rows no longer add up to the stated total): fails closed, human review requested",
      "has not produced this ranking" in ans and "different from the table's stated total" in ans
      and "human review" in ans and res.requires_human_review is True and len(llm.prompts) == 0
      and "Lighting Control System" not in ans, ans)
check("B8 the refusal is delivered as written (it is not turned into a generic retrieval miss)",
      "Retrieval found nothing" not in ans and res.detail == "partly grounded - flagged for review", res.detail)
one_value = F.PAGE5.replace("352,190\n", "", 1)                                               # a row lost its High figure
res, _ = F.ask(F.Q_RANKING, WRONG, pages=F.PAGES[:4] + [(5, one_value)])
check("B8 a row with one of its two figures unreadable: fails closed",
      "has not produced this ranking" in res.output["answer"] and res.requires_human_review is True,
      res.output["answer"])
res, _ = F.ask("Rank the top 3 budget line items by high-end estimate.", WRONG, pages=F.PAGES[:4])
check("B8 no budget table in the document at all: fails closed rather than letting the model rank from prose",
      "has not produced this ranking" in res.output["answer"] and res.requires_human_review is True,
      res.output["answer"])

print("\n== Case B: ambiguous table ==")
no_headers = F.budget_page(headers=())
res, llm = F.ask(F.Q_RANKING, WRONG, pages=F.PAGES[:4] + [(5, no_headers)])
ans = res.output["answer"]
check("B9 two figures per row and no Low/High headers: fails closed (columns cannot be told apart)",
      "has not produced this ranking" in ans and "column headers were not found" in ans
      and res.requires_human_review is True and len(llm.prompts) == 0, ans)
second_table = F.budget_page([(f"Phase Two {r[0]}", r[1] + 7, r[2] + 11, r[3]) for r in F.ROWS])
two_tables = F.PAGES + [(6, second_table)]
q_no_page = "Rank the top 3 budget line items by high-end estimate with percentages of the high-end total."
res, _ = F.ask(q_no_page, WRONG, pages=two_tables)
ans = res.output["answer"]
check("B9 two complete budget tables and no page named: fails closed and asks which page",
      "has not produced this ranking" in ans and "name the page" in ans and res.requires_human_review is True, ans)
res, _ = F.ask(F.Q_RANKING.replace(F.money(F.HIGH_TOTAL), "high-end"), WRONG, pages=two_tables)
ok, why = states_ranking(res.output["answer"], TOP3, F.HIGH_TOTAL)
check("B9 the same two tables with 'only page 5': the page-5 table is ranked", ok, why + "\n" + res.output["answer"])
res, _ = F.ask(F.Q_RANKING.replace(F.money(F.HIGH_TOTAL), "$1,999,999"), WRONG)
ans = res.output["answer"]
check("B9 the total quoted in the question is not the table's stated total: fails closed",
      "has not produced this ranking" in ans and "$1,999,999" in ans and res.requires_human_review is True, ans)
no_total = F.budget_page(with_total=False)
res, _ = F.ask(F.Q_RANKING.replace(F.money(F.HIGH_TOTAL), "high-end"), WRONG, pages=[(5, no_total)])
ok, why = states_ranking(res.output["answer"], TOP3, F.HIGH_TOTAL)
check("B9 a table that states no total (nothing to reconcile against): computed, but says so and goes to review",
      ok and "states no total" in res.output["answer"] and res.requires_human_review is True,
      why + "\n" + res.output["answer"])
tie_rows = [(r[0], r[1], 243815 if r[0] == "Televisions" else r[2], r[3]) for r in F.ROWS]
res, _ = F.ask(F.Q_RANKING.replace(F.money(F.HIGH_TOTAL), "high-end"), WRONG,
               pages=F.PAGES[:4] + [(5, F.budget_page(tie_rows))])
check("B9 a tie at the cut-off is stated and flagged, not broken silently",
      "tie at the cut-off" in res.output["answer"] and res.requires_human_review is True, res.output["answer"])

print("\n== Requested totals; and figures the model works out on its own ==")
res, llm = F.ask("What is the total budget range in the uploaded Brackenfell Lodge ROM?",
                 f"The total budget range is {F.money(F.LOW_TOTAL)} (low) to {F.money(F.HIGH_TOTAL)} (high).")
check("T1 an actual budget-total question still gets the verified totals (model wording that matches is kept)",
      F.money(F.HIGH_TOTAL) in res.output["answer"] and F.money(F.LOW_TOTAL) in res.output["answer"]
      and res.requires_human_review is False and any("verified in the final answer" in x for x in res.log),
      res.output["answer"])
res, llm = F.ask("What is the total budget range in the uploaded Brackenfell Lodge ROM?",
                 "The total budget range is $650,000 (low) to $1,750,000 (high).")
ans = res.output["answer"]
check("T1 a wrong total from the model is not delivered; the table's verified totals are",
      "$650,000" not in ans and "$1,750,000" not in ans and F.money(F.HIGH_TOTAL) in ans and F.money(F.LOW_TOTAL) in ans,
      ans)
mixed_q = ("Analyze the uploaded Brackenfell Lodge ROM. Identify the project's location, square footage, and total "
           "estimated budget range. Cite the page numbers.")
mixed_a = (f"Location: Marrowmere, WA [p.1]. Square footage: 16,240 [p.5]. Total estimated budget range: "
           f"{F.money(F.LOW_TOTAL)} to {F.money(F.HIGH_TOTAL)} [p.5].")
res, _ = F.ask(mixed_q, mixed_a)
check("T2 a question that asks for more than the total keeps the model's full answer when its figures check out",
      res.output["answer"] == mixed_a and res.requires_human_review is False, res.output["answer"])
diff_q = "What is the difference between the high and low estimates for Distributed Audio in the uploaded ROM?"
check("T3 an arithmetic question the engine does not offer is not a calculation request",
      calculation_request(diff_q) is None)
res, _ = F.ask(diff_q, "The difference is $146,295 ($243,815 high minus $97,520 low).")
ans = res.output["answer"]
check("T3 a figure the model worked out itself is called out in the answer and sent to review (no silent fallback)",
      "Note from ALIS" in ans and "$146,295" in ans.split("Note from ALIS")[1] and "have not been verified" in ans
      and res.requires_human_review is True, ans)
res, _ = F.ask("What is the high-end estimate for Distributed Audio in the uploaded ROM?",
               "The high-end estimate for Distributed Audio is $243,815.")
check("T3 a figure read straight off the page is NOT called out (negative control)",
      "Note from ALIS" not in res.output["answer"] and res.requires_human_review is False, res.output["answer"])
off = dict(F.FLAGS, evidence_tables_enabled=False, evidence_contract_enabled=False)
res, llm = F.ask(F.Q_RANKING, WRONG, cfg=off)
check("T4 both evidence flags OFF: the engine does not engage (rollback switch still works)",
      res.output["answer"] == WRONG and "computed by ALIS" not in llm.prompts[0])
res, llm = F.ask(F.Q_RANKING, WRONG, cfg=dict(F.FLAGS, evidence_contract_enabled=False))
ok, why = states_ranking(res.output["answer"], TOP3, F.HIGH_TOTAL)
check("T4 tables ON / contract OFF: the unchecked model wording is never used; the computed answer is delivered",
      ok and "Lighting Control System" not in res.output["answer"], why)

print("\n== Plain chat mode (planner -> research -> execute) reaches the same result ==")


def planner_then(reply):
    def run(prompt):
        if prompt.startswith("Break this goal into"):
            return "1. Search the uploaded document for the budget table.\n2. Write the ranked answer."
        return reply
    return F.ScriptedLLM(run)


res, llm = F.ask(F.Q_RANKING, planner_then(WRONG), mode="general")
ok, why = states_ranking(res.output["answer"], TOP3, F.HIGH_TOTAL)
check("plain chat: the wrong model ranking is not delivered; the computed ranking is", ok
      and "Lighting Control System" not in res.output["answer"], why + "\n" + res.output["answer"])
res, llm = F.ask(F.Q_QUANTITIES, planner_then(F.QUANTITIES_ANSWER), mode="general")
check("plain chat: the quantities question carries no budget content and no computed evidence",
      res.output["answer"] == F.QUANTITIES_ANSWER and all("computed by ALIS" not in p for p in llm.prompts),
      res.output["answer"])


def drifting_planner(prompt):
    # a planner that invents a budget step for a question that never asked for one
    if prompt.startswith("Break this goal into"):
        return "1. Search the uploaded document for the quantities.\n2. Calculate the total budget and rank the top 3 budget items by cost."
    return F.QUANTITIES_ANSWER


res, llm = F.ask(F.Q_QUANTITIES, F.ScriptedLLM(drifting_planner), mode="general")
check("a planner step that drifts into 'rank the budget' does not trigger a calculation the USER never asked for",
      res.output["answer"] == F.QUANTITIES_ANSWER and all("computed by ALIS" not in p for p in llm.prompts),
      res.output["answer"])

total = len(PASSED) + len(FAILED)
print(f"\n{'FAIL' if FAILED else 'PASS'}: test_numeric_integrity ({len(PASSED)}/{total} passed, {len(FAILED)} failed)")
sys.exit(1 if FAILED else 0)
