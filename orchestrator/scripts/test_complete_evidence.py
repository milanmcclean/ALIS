#!/usr/bin/env python3
"""A whole budget table reaches the synthesis model, through the real Executor, with no mid-table truncation.

The synthetic Kestrelmoor page-5 high-end budget sits in ONE retrieved chunk. The retriever passes the full chunk
text and the Executor renders each passage's full value, so the model prompt holds the complete table (all six
figures) and nothing beyond the one requested passage.

Negative control: a 500-character view of the same chunk (what the reranker's best_window shows the model, and
what a naive truncation would send) drops the two figures that, with the largest, make the correct top 3. A
ranking over that view would put Architectural Lighting Controls second, which is why complete evidence matters.
"""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.agents.core.executor import Executor  # noqa: E402
from app.agents.core.researcher import Passage  # noqa: E402
from app.agents.tasks.base import NOT_FOUND_MARKER  # noqa: E402
from schemas.common import ExtractionMethod, Provenance, ProvenancedValue, VerificationState  # noqa: E402

# The page-5 high-end budget as a single retrieved chunk. The largest figure comes early; the second and third
# largest (Custom Millwork and Equipment Enclosures, Whole House Audio) sit past character 500.
# Top 3 of the six: 341,600 > 297,400 > 254,300; the next is 249,800, which sits inside the first 500 characters.
PAGE5 = (
    "KESTRELMOOR RESIDENCE — HIGH-END SYSTEMS BUDGET (page 5). Each category below is given at its high-end "
    "extended cost; shares are taken against the stated high-end total of $1,620,700. "
    "Structured Network Cabling for the main house and outbuildings: $118,200. "
    "Architectural Lighting Controls, keypads and dimming panels: $249,800. "
    "Motorized Window Shading on the living-level glazing: $341,600. "
    "Programming, integration and commissioning time is spread over the categories listed here and is not "
    "carried as a separate line. "
    "Whole House Audio with in-ceiling and landscape speakers: $254,300. "
    "Video Distribution with displays and mounts: $132,700. "
    "Custom Millwork and Equipment Enclosures for racks and display concealment: $297,400. "
    "Figures are extended costs in US dollars."
)
FIGURES = ["118,200", "249,800", "341,600", "254,300", "132,700", "297,400"]
# The two figures that make the correct top 3 alongside the largest, and that fall beyond a 500-character window:
LATE = ["254,300", "297,400"]

RESULTS: list[bool] = []


def check(label: str, ok: bool, detail: str = "") -> None:
    RESULTS.append(ok)
    print(f"  [{'PASS' if ok else 'FAIL'}] {label}" + ("" if ok else f"  -- {detail}"))


passage = Passage(
    value=ProvenancedValue(value=PAGE5, provenance=Provenance(
        method=ExtractionMethod.retrieval, confidence=0.9, verification=VerificationState.unverified,
        source_scope="session", source_filename="Kestrelmoor ROM.pdf", source_page=5,
        note="uploaded-document: Kestrelmoor ROM.pdf p.5")),
    score=0.9)


class CapturingLLM:
    """Captures the exact prompt the Executor sends; no model is called."""

    def __init__(self):
        self.prompt = None

    def complete_meta(self, prompt, system=None, tier=None, max_tokens=None, temperature=0.3, **kw):
        self.prompt = prompt
        return SimpleNamespace(text="(ranking withheld; not under test)", truncated=False, empty=False)


cap = CapturingLLM()
Executor({"vector_store_backend": "stub"}, llm=cap).run(
    "Rank the top 3 high-end budget categories by cost and give each category's percentage of the high-end total.",
    {"passages": [passage], "not_found_marker": NOT_FOUND_MARKER})

check("the synthesis prompt was built", bool(cap.prompt), "no prompt captured")
missing = [f for f in FIGURES if f not in (cap.prompt or "")]
check("ALL six budget figures reach the model (complete-table evidence, no truncation)", not missing,
      f"missing from prompt: {missing}")
check("the full page-5 chunk text is present verbatim (no indiscriminate expansion, no shrink)",
      PAGE5 in (cap.prompt or ""))
# Only the one passage's text should be present: no other documents pulled in.
check("exactly the requested evidence is present (one grounding passage, no unrelated context)",
      (cap.prompt or "").count("[src: ") == 1, f"src blocks={(cap.prompt or '').count('[src: ')}")

# --- negative control: a 500-character view drops the two figures that make the correct answer ---
window = PAGE5[:500]
dropped = [f for f in LATE if f not in window]
check("CONTROL: a 500-char window DROPS Custom Millwork ($297,400) and Whole House Audio ($254,300)",
      set(dropped) == set(LATE), f"window still contained: {[f for f in LATE if f in window]}")
check("CONTROL: those same figures ARE in the full evidence the model actually receives",
      all(f in (cap.prompt or "") for f in LATE))

failed = RESULTS.count(False)
print(f"\n{'FAIL' if failed else 'PASS'}: test_complete_evidence ({failed} failed)")
sys.exit(1 if failed else 0)
