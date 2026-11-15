"""Regression: the evidence contract (verify_answer) must catch a figures-SWAP — a model answer that keeps the
computed labels in the computed order but pairs them with each other's dollar figures. Presence + order alone
let that through (every value still appears somewhere); verify_answer must also check each label is stated with
its OWN computed value.

A False here flags the result for human review (executor.py) — it never silently ships, and a correctly
formatted answer (including the real deterministic block with equations, percentages and a stated total) must
still pass. Synthetic, content-agnostic.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

os.environ["ALIS_EVIDENCE_CONTRACT"] = "1"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.evidence.contract import DeterministicCalc  # noqa: E402
from app.evidence.integrate import verify_answer  # noqa: E402


class _Aug:
    def __init__(self, result):
        self.refused = False
        self.calc = DeterministicCalc(operation="top_n", column="high", result=result,
                                      table_id="t", source_doc="d", source_hash="h", inputs={"n": len(result)})


PASSED: list[str] = []
FAILED: list[str] = []


def check(cond: bool, label: str) -> None:
    (PASSED if cond else FAILED).append(label)


A = _Aug([["Electrical", 310000], ["HVAC", 250000]])
check(verify_answer({}, A, "1. Electrical — $310,000\n2. HVAC — $250,000")[0] is True,
      "correct pairing verifies")
check(verify_answer({}, A, "Electrical is top at $250,000, followed by HVAC at $310,000.")[0] is False,
      "swapped figures are rejected")

# substring safety: 50,000 must not be matched inside 250,000
B = _Aug([["Alpha", 250000], ["Beta", 50000]])
check(verify_answer({}, B, "1. Alpha — $250,000\n2. Beta — $50,000")[0] is True,
      "substring-distinct values verify")
check(verify_answer({}, B, "1. Alpha — $50,000\n2. Beta — $250,000")[0] is False,
      "swapped substring-distinct values rejected")

# the real deterministic block (equations, percentages, repeated stated total) must pass
C = _Aug([["Site Lighting", 412500], ["Millwork", 337800], ["Distributed Audio", 261400]])
real = ("1. Site Lighting — $412,500 (412,500 ÷ 2,050,000 = 20.1% of the $2,050,000 high-end total)\n"
        "2. Millwork — $337,800 (337,800 ÷ 2,050,000 = 16.5%)\n"
        "3. Distributed Audio — $261,400 (261,400 ÷ 2,050,000 = 12.8%)")
check(verify_answer({}, C, real)[0] is True, "real deterministic block with equations/percentages verifies")

# a missing item is still caught (pre-existing behavior preserved)
check(verify_answer({}, A, "Only Electrical — $310,000 is reported.")[0] is False,
      "missing computed item still rejected")

for label in FAILED:
    print(f"  [FAIL] {label}")
total = len(PASSED) + len(FAILED)
print(f"{'FAIL' if FAILED else 'PASS'}: test_contract_pairing ({len(PASSED)}/{total} passed, {len(FAILED)} failed)")
sys.exit(1 if FAILED else 0)
