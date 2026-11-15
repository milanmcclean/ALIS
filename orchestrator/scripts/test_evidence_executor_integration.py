"""Proof that the deterministic table engine and the final-answer check fire on the real Executor path
(app/agents/core/executor.py), over a retrieved two-column budget page, rather than only as a standalone library:
  - flag ON: the Executor puts the program-computed top 3 in the model prompt;
  - a compliant answer verifies and is not flagged;
  - a wrong ranking (largest category right, the next two wrong) is caught -> requires_human_review;
  - flag OFF: no computed block, no verification, behaviour unchanged.

The page is the synthetic fixture in evidence_budget_fixture.py. Hand-worked top 3 of its High column, against
the stated total 1,025,350: Acoustic Treatment & Millwork 231,450 (22.6%), Lighting Control 206,800 (20.2%),
Distributed Audio 198,750 (19.4%)."""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.agents.core.executor import Executor  # noqa: E402
from app.agents.tasks.base import NOT_FOUND_MARKER  # noqa: E402
from evidence_budget_fixture import payload  # noqa: E402
from training.rag.retrieval import QdrantRetriever  # noqa: E402

PASSED: list[str] = []
FAILED: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    (PASSED if ok else FAILED).append(name)
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + ("" if ok else f"  -- {detail}"))


passage = QdrantRetriever(store=None, embed_fn=lambda xs: [0.0])._passage(payload(), 0.9)
MARKER = "COMPUTED FROM THE SOURCE TABLE"          # the removed instruction block; must never be in a prompt again
FACT_SOURCE = "[src: computed by ALIS from "       # how the computed evidence is labelled in the evidence list


def computed_section(prompt: str) -> str:
    """The computed-evidence line of the prompt. The grounding passage above it already carries every figure on
    the page, so the computed line's contents are checked here, not anywhere in the prompt."""
    lines = [ln for ln in prompt.splitlines() if FACT_SOURCE in ln]
    return lines[0] if lines else ""


class LLM:
    """Captures the prompt and returns a scripted answer, so both a compliant and a wrong answer can be tested."""
    def __init__(self, answer):
        self.answer = answer
        self.prompt = None

    def complete_meta(self, prompt, system=None, tier=None, max_tokens=None, temperature=0.3, **kw):
        self.prompt = prompt
        return SimpleNamespace(text=self.answer, truncated=False, empty=False)


TASK = "Rank the top 3 high-end budget categories by cost for the uploaded Kestrelmoor document."
ON = {"evidence_tables_enabled": True, "evidence_contract_enabled": True}
OFF = {"evidence_tables_enabled": False, "evidence_contract_enabled": False}
# Largest category right, then two smaller ones; it omits Lighting Control and Distributed Audio.
WRONG = "Top 3: 1. Acoustic Treatment & Millwork; 2. Display and Projection; 3. Automated Shades."

# 1) flag ON, a compliant answer stating the computed top 3 -> injected + verified, NOT flagged.
good_answer = ("Top 3 by high-end cost: 1. Acoustic Treatment & Millwork — $231,450 (22.6%); "
               "2. Lighting Control — $206,800 (20.2%); 3. Distributed Audio — $198,750 (19.4%).")
llm = LLM(good_answer)
res = Executor(ON, llm=llm).run(TASK, {"passages": [passage], "not_found_marker": NOT_FOUND_MARKER})
block = computed_section(llm.prompt or "")
check("flag ON: the model's evidence carries the program-COMPUTED top 3 as a statement of fact",
      "231,450" in block and "206,800" in block and "198,750" in block, block[:300])
check("flag ON: all three correct categories are in the computed line, including the two the wrong ranking omits",
      all(x in block for x in ["Acoustic Treatment & Millwork", "Lighting Control", "Distributed Audio"]), block[:300])
check("flag ON: the prompt carries NO instruction block about the computation",
      MARKER not in (llm.prompt or "") and "EXACTLY" not in (llm.prompt or "")
      and "do not recompute" not in (llm.prompt or ""))
check("flag ON: a compliant answer is VERIFIED and delivered as written (not flagged for review)",
      res.requires_human_review is False and res.output == good_answer
      and "verified in the final answer" in res.provenance.note, res.provenance.note)

# 2) flag ON, the wrong ranking -> caught by verification -> requires_human_review.
bad = LLM(WRONG)
res_bad = Executor(ON, llm=bad).run(TASK, {"passages": [passage], "not_found_marker": NOT_FOUND_MARKER})
order = [res_bad.output.find(x) for x in ["Acoustic Treatment & Millwork", "Lighting Control", "Distributed Audio"]]
check("flag ON: the wrong ranking is CAUGHT and NOT delivered (the program-rendered result is)",
      "deterministic-table check FAILED" in res_bad.provenance.note and all(o >= 0 for o in order)
      and order == sorted(order) and "Display and Projection" not in res_bad.output
      and "Automated Shades" not in res_bad.output, res_bad.output[:200])

# 3) flag OFF -> no computed block injected, no verification -> unchanged behaviour.
off_llm = LLM(WRONG)
res_off = Executor(OFF, llm=off_llm).run(TASK, {"passages": [passage], "not_found_marker": NOT_FOUND_MARKER})
check("flag OFF: NO computed block in the prompt (behaviour unchanged)", MARKER not in (off_llm.prompt or ""))
check("flag OFF: the wrong answer is NOT flagged by this engine (no verification runs)",
      res_off.requires_human_review is False)

print(f"{'FAIL' if FAILED else 'PASS'}: test_evidence_executor_integration ({len(FAILED)} failed)")
sys.exit(1 if FAILED else 0)
