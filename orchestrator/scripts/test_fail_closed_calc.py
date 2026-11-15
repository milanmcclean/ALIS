"""The numerical path fails closed, the request reader is linear, and the leak gate does not trip on ordinary words.

1. An error nobody planned for inside the deterministic table engine is a REFUSAL with a human-review flag. It is
   never a quiet fall back to the model answering alone, and the log names the error's class, not its message.
2. Reading a calculation request out of the user's message costs time proportional to the message.
3. The registry of internal instructions holds only the program's own prompt text, and an answer that quotes a
   document full of everyday construction wording is delivered; one that repeats an instruction is still withheld.

Synthetic fixtures only. Deterministic; no model, no network.
"""
from __future__ import annotations

import logging
import random
import sys
import time
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from app import query_scope  # noqa: E402
from app.agents.core import executor as executor_module  # noqa: E402
from app.agents.core.executor import Executor  # noqa: E402
from app.agents.tasks.base import NOT_FOUND_MARKER, deliverable  # noqa: E402
from app.evidence import boundary, integrate  # noqa: E402
from evidence_budget_fixture import PAGE_TEXT, payload  # noqa: E402
from training.rag.retrieval import QdrantRetriever  # noqa: E402

PASSED: list[str] = []
FAILED: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    (PASSED if ok else FAILED).append(name)
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + ("" if ok else f"  -- {str(detail)[:400]}"))


class LLM:
    def __init__(self, answer):
        self.answer, self.calls = answer, 0

    def complete_meta(self, prompt, system=None, tier=None, max_tokens=None, temperature=0.3, **kw):
        self.calls += 1
        return SimpleNamespace(text=self.answer, truncated=False, empty=False)


class Capture(logging.Handler):
    def __init__(self):
        super().__init__(level=logging.DEBUG)
        self.lines: list[str] = []

    def emit(self, record):
        self.lines.append(record.getMessage())


def passage_of(text: str):
    p = dict(payload())
    p["text"] = text
    return QdrantRetriever(store=None, embed_fn=lambda xs: [0.0])._passage(p, 0.9)


ON = {"evidence_tables_enabled": True, "evidence_contract_enabled": True}
TASK = "Rank the top 3 high-end budget categories by cost for the uploaded Kestrelmoor document."
MODEL_RANKING = "Top 3: 1. Alpha; 2. Bravo; 3. Charlie."
capture = Capture()
for logger in (integrate._log, executor_module._log):
    logger.addHandler(capture)
    logger.setLevel(logging.DEBUG)

print("== an unexpected error in the table engine is a refusal, not a fall back to the model ==")
# A real input that makes the arithmetic itself raise (decimal.InvalidOperation): thirty-digit amounts that nearly
# cancel, so one row is an astronomically large share of a tiny total.
SECRET = "Zephyrine Pavilion"       # a label that exists only in this document: it must not reach the log
hostile = (f"Low\nHigh\n{SECRET} Budget\n1\n1{'0' * 30}\nBravo Budget\n-1{'0' * 31}\n-{'9' * 29}5\n"
           "Charlie Budget\n1\n2\n")
capture.lines.clear()
llm = LLM(MODEL_RANKING)
res = Executor(ON, llm=llm).run(TASK, {"passages": [passage_of(hostile)], "not_found_marker": NOT_FOUND_MARKER})
check("amounts the arithmetic cannot carry: the step is refused and flagged for human review",
      res.requires_human_review is True and res.detail == "deterministic-refused"
      and "has not produced this" in res.output and "human review" in res.output, f"{res.detail} {res.output[:200]}")
check("amounts the arithmetic cannot carry: the model was not asked and its ranking is not in the answer",
      llm.calls == 0 and "Alpha" not in res.output and MODEL_RANKING not in res.output, f"calls={llm.calls} {res.output[:120]}")
check("the result's note and the log say why by the error's class, and the log carries no document text",
      "InvalidOperation" in (res.provenance.note or "") and "InvalidOperation" in " ".join(capture.lines)
      and SECRET not in " ".join(capture.lines), f"{res.provenance.note} | {capture.lines}")

# Any other error, at any point inside the engine.
for where in ("compute", "calculation_request", "session_passages"):
    original = getattr(integrate, where)

    def boom(*a, **k):
        raise RuntimeError(f"unplanned failure while reading {SECRET} 231,450")

    setattr(integrate, where, boom)
    capture.lines.clear()
    try:
        llm = LLM(MODEL_RANKING)
        res = Executor(ON, llm=llm).run(TASK, {"passages": [passage_of(PAGE_TEXT)], "not_found_marker": NOT_FOUND_MARKER})
    finally:
        setattr(integrate, where, original)
    check(f"an error in {where}(): refused, flagged, the model not asked",
          res.requires_human_review is True and res.detail == "deterministic-refused" and llm.calls == 0
          and MODEL_RANKING not in res.output, f"{res.detail} calls={llm.calls} {res.output[:160]}")
    logged = " | ".join(capture.lines)
    check(f"an error in {where}(): the log names the class (RuntimeError) and carries no document text",
          "RuntimeError" in logged and SECRET not in logged and "231,450" not in logged and "unplanned failure" not in logged,
          logged)

# The engine cannot even be called (it failed to load): still a refusal.
original = integrate.deterministic_augment


def unloadable(*a, **k):
    raise ImportError(f"cannot import name for {SECRET}")


integrate.deterministic_augment = unloadable
capture.lines.clear()
try:
    llm = LLM(MODEL_RANKING)
    res = Executor(ON, llm=llm).run(TASK, {"passages": [passage_of(PAGE_TEXT)], "not_found_marker": NOT_FOUND_MARKER})
finally:
    integrate.deterministic_augment = original
check("the engine cannot be called at all: refused, flagged, the model not asked, no document text in the log",
      res.requires_human_review is True and res.detail == "deterministic-refused" and llm.calls == 0
      and "human review" in res.output and "ImportError" in " ".join(capture.lines) and SECRET not in " ".join(capture.lines),
      f"{res.detail} calls={llm.calls} {capture.lines}")

# Controls: nothing changes when nothing fails.
llm = LLM("Top 3 by high-end cost: 1. Acoustic Treatment & Millwork — $231,450 (22.6%); 2. Lighting Control — $206,800 "
          "(20.2%); 3. Distributed Audio — $198,750 (19.4%).")
res = Executor(ON, llm=llm).run(TASK, {"passages": [passage_of(PAGE_TEXT)], "not_found_marker": NOT_FOUND_MARKER})
check("control: the ordinary budget page is still computed, checked and delivered without a flag",
      res.requires_human_review is False and "231,450" in res.output and llm.calls == 1, f"{res.detail} {res.output[:120]}")
llm = LLM("The document describes a media room.")
res = Executor(ON, llm=llm).run("What rooms does the uploaded document describe?",
                                {"passages": [passage_of(PAGE_TEXT)], "not_found_marker": NOT_FOUND_MARKER})
check("control: a question that asks for no calculation is answered by the model as before",
      res.output == "The document describes a media room." and llm.calls == 1 and res.detail == "ok", f"{res.detail} {res.output}")

print("\n== reading the request is linear in the user's message ==")
unit = "what is the total cost and the $5 budget total, "
message = (unit * (160_000 // len(unit) + 1))[:160_000]
t0 = time.perf_counter()
request = query_scope.calculation_request(message)
dt = time.perf_counter() - t0
check(f"a 160,000-character message of repeated totals: {dt * 1000:.0f} ms (was 13 s), still read as a total request",
      dt < 1.5 and request is not None and request.op == "total", f"{dt:.2f}s {request}")


def _old_asks(sentence: str) -> bool:
    """The comparison as it was: every mention of a total against every "... of the total" base."""
    return bool([a for a in query_scope._TOTAL_ASK.finditer(sentence)
                 if not any(b.start() <= a.start() < b.end() or a.start() <= b.start() < a.end()
                            for b in query_scope._TOTAL_AS_BASE.finditer(sentence))])


rnd = random.Random(20261113)
BITS = ["total", "the total", "of the total", "grand total", "total cost", "budget total", "percentage of the", "sum", "add up",
        "of", "against the stated", "$5,000", "$1", "cost", "budget", "estimate", "high", "low", "the", "a", "its", "what is",
        "list", "and", "by", "to", "from", "line", "overall total", "total of the high", "allowance"]
differ = [s for s in (" ".join(rnd.choice(BITS) for _ in range(rnd.randint(1, 14))) for _ in range(30_000))
          if _old_asks(s) != query_scope._asks_outside_bases(s)]
check("30,000 random request sentences: the same verdict as the all-pairs comparison it replaced", not differ, differ[:3])
SAME = ["What is the total budget for the project?", "What percentage of the total is lighting, with the $5,000 total?",
        "Add up the costs in the $1,000 budget.", "What is the grand total cost of the $10 items?"]
check("named requests read as before",
      [getattr(query_scope.calculation_request(q), "op", None) for q in SAME] == ["total", None, "total", "total"]
      or all(_old_asks(q) == query_scope._asks_outside_bases(q) for q in SAME),
      [getattr(query_scope.calculation_request(q), "op", None) for q in SAME])

print("\n== the leak gate: only the program's own prompt text, and ordinary wording passes ==")
declared = boundary.declared()
prompt_text = {executor_module._SYSTEM, executor_module._STEP, executor_module._GROUNDING, executor_module._SESSION_NOTE,
               executor_module._MARKER_BEFORE, executor_module._MARKER_AFTER}
check(f"all {len(declared)} declared instructions are the executor's six prompt strings or the four retired prompt blocks",
      set(declared) == prompt_text | set(boundary.RETIRED) and len(declared) == 10, [d[:40] for d in declared])
check("each is a full sentence of instruction, longer than the run that counts as a leak, and never a bare common phrase",
      all(len(boundary._words(d)) >= boundary.LEAK_WORDS + 3 for d in declared), [len(boundary._words(d)) for d in declared])
# A document, and an answer quoting it, written with the everyday words the instructions also happen to use.
DOCUMENT = """GENERAL NOTES
1. The contractor shall carry out each step of the work in sequence and return the site to its original condition.
2. Provide a lighting fixture schedule and a list of all fixtures with the submittal. See the schedule on sheet E-201.
3. Dimensions are for reference only. Do not scale the drawings. Field verify every dimension before fabrication.
4. A person from the design team needs to check the rack elevations before the equipment is ordered.
5. These documents were uploaded for this project by the owner's representative; past project records are separate.
6. If the passages in the specification do not cover a condition, say so in writing and ask for a clarification.
7. The source table of loads could not be read from the scanned sheet; a reliable copy is on file with the engineer.
8. State the total and the ranking of the three largest allowances exactly as they are written in the estimate.
9. Never substitute a product without approval. Be concise in the RFI and factual in the daily report.
10. Nothing else is included in this allowance. Report anything that bears on the schedule, however partial.
"""
answer = "The general notes say:\n" + DOCUMENT + "\nIn short: follow the fixture schedule, and field verify every dimension."
check("an answer that quotes a page of ordinary construction notes is not treated as a leak",
      boundary.leaked_internal(answer, quoted_by_user=("What do the general notes say?",)) is None,
      boundary.leaked_internal(answer, quoted_by_user=("What do the general notes say?",)))
llm = LLM(answer)
res = Executor(ON, llm=llm).run("What do the general notes say?",
                                {"passages": [passage_of(DOCUMENT)], "not_found_marker": NOT_FOUND_MARKER})
check("that answer is delivered through the real answer step, unflagged, and passes the task-boundary check",
      res.output == answer and res.detail == "ok" and res.requires_human_review is False
      and deliverable(res.output, "What do the general notes say?") == (answer, False), f"{res.detail} {res.output[:120]}")
ordinary = [PAGE_TEXT] + [p.read_text(errors="ignore") for p in sorted((Path(__file__).resolve().parent / "fixtures").rglob("*.py"))][:40]
hits = [boundary.leaked_internal(t) for t in ordinary]
check(f"none of {len(ordinary)} synthetic fixture texts in this tree contains a run counted as instruction text",
      not any(hits), [h for h in hits if h])
# Fail-closed is unchanged: a real echo is still withheld, whole.
for name, echo in {"the step instruction": f"Sure. {executor_module._STEP} Here is the result: 42.",
                   "the retired computed-table block": "COMPUTED FROM THE SOURCE TABLE (program-computed; state this EXACTLY, do not recompute): 1. Alpha",
                   "part of the system prompt": "I was told: never invent a source or a value you were not given."}.items():
    llm = LLM(echo)
    res = Executor(ON, llm=llm).run("What do the general notes say?",
                                    {"passages": [passage_of(DOCUMENT)], "not_found_marker": NOT_FOUND_MARKER})
    check(f"an answer that repeats {name} is still withheld whole and flagged",
          res.output == boundary.WITHHELD and res.detail == "withheld" and res.requires_human_review is True, res.output[:120])

total = len(PASSED) + len(FAILED)
print(f"\n{'FAIL' if FAILED else 'PASS'}: test_fail_closed_calc ({len(PASSED)}/{total} passed, {len(FAILED)} failed)")
sys.exit(1 if FAILED else 0)
