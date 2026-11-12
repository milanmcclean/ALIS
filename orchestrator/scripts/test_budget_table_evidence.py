"""Proof, through the real code paths, of how much of a two-column budget page reaches each stage of answering
a ranking question over it. Three views of the same chunk are compared:
  (a) the text DISPLAYED to the reranker during selection -> LexicalIndex.best_window(query, text, 500)  [partial]
  (b) the evidence RETAINED after selection              -> QdrantRetriever._passage(payload)         [whole]
  (c) the evidence PASSED to the reasoning model         -> the Executor prompt                       [whole]
and (d) asks whether the COMPLETE table, every Low and High figure and both totals, was in (c).

The 500-character window bounds only what selection looks at, not what the model receives; a wrong ranking
over a whole table in the prompt is therefore a reasoning error, not an evidence truncation. The page is the
synthetic fixture in evidence_budget_fixture.py; its first and last High figures sit more than 500 characters
apart once whitespace is collapsed, so no single display window can hold all of them."""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.agents.core.executor import Executor  # noqa: E402
from app.agents.tasks.base import NOT_FOUND_MARKER  # noqa: E402
from evidence_budget_fixture import (  # noqa: E402
    HIGH, HIGH_TOTAL, LOW, LOW_TOTAL, PAGE_TEXT, SOURCE_FILENAME, payload)
from training.rag.hybrid import Doc, LexicalIndex  # noqa: E402
from training.rag.retrieval import QdrantRetriever  # noqa: E402

WINDOW = 500
QUERY = "top 3 budget categories by cost"

PASSED: list[str] = []
FAILED: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    (PASSED if ok else FAILED).append(name)
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + ("" if ok else f"  -- {detail}"))


# (b) RETAINED after selection: the real _passage keeps the whole chunk text.
retr = QdrantRetriever(store=None, embed_fn=lambda xs: [0.0], min_score=0.0)
passage = retr._passage(payload(), 0.9)
retained = passage.value.value
check(f"(b) RETAINED after selection is the whole {len(PAGE_TEXT)}-char chunk (real _passage, not truncated)",
      retained == PAGE_TEXT and len(retained) > WINDOW and all(f in retained for f in HIGH),
      f"len={len(retained)} missing={[f for f in HIGH if f not in retained]}")

# (a) DISPLAYED to the reranker: best_window(500) is a PARTIAL view.
idx = LexicalIndex([Doc(0, PAGE_TEXT, SOURCE_FILENAME)])
window = idx.best_window(QUERY, PAGE_TEXT, WINDOW)
in_window = [f for f in HIGH if f in window]
check(f"(a) the reranker DISPLAY window ({WINDOW} chars) is PARTIAL: it omits some High figures",
      len(in_window) < len(HIGH), f"window had {in_window}")


# (c) PASSED to the reasoning model: capture the real Executor prompt.
class CapturingLLM:
    def __init__(self):
        self.prompt = None

    def complete_meta(self, prompt, system=None, tier=None, max_tokens=None, temperature=0.3, **kw):
        self.prompt = prompt
        return SimpleNamespace(text="(ranking withheld; not under test)", truncated=False, empty=False)


cap = CapturingLLM()
Executor({"vector_store_backend": "stub"}, llm=cap).run(
    "Rank the top 3 high-end budget categories by cost.", {"passages": [passage], "not_found_marker": NOT_FOUND_MARKER})
passed_to_model = cap.prompt or ""
missing_high = [f for f in HIGH if f not in passed_to_model]
check(f"(c) the prompt PASSED to the reasoning model includes all {len(HIGH)} High figures",
      not missing_high, f"missing from model prompt: {missing_high}")

# (d) the complete table: every Low and High figure plus both totals reached the model.
missing_any = [f for f in LOW + HIGH + [LOW_TOTAL, HIGH_TOTAL] if f not in passed_to_model]
check("(d) the COMPLETE budget table (all Low and High figures and both totals) was in the model's evidence",
      not missing_any, f"missing from model prompt: {missing_any}")

print(f"  display window High figures (a): {in_window}")
print(f"  High figures retained after selection (b): {len([f for f in HIGH if f in retained])}/{len(HIGH)}")
print(f"  High figures passed to the reasoning model (c): {len(HIGH) - len(missing_high)}/{len(HIGH)}")

print(f"{'FAIL' if FAILED else 'PASS'}: test_budget_table_evidence ({len(FAILED)} failed)")
sys.exit(1 if FAILED else 0)
