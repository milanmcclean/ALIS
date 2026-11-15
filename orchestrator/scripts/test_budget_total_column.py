"""Regression: parse_columnar_budget must take the stated total's HIGH value from the high COLUMN positionally,
whichever column order the sheet uses — never by min()/max() over the two totals.

Before the fix, a High-first table (High header printed before Low) stored the LOW total as stated_total
(it used min() when the high column was first), so every "% of the high-end total" read against the wrong,
smaller denominator and produced impossible percentages above 100%. Synthetic, content-agnostic fixtures;
expected values computed by hand (Electrical 310,000 / 740,000 = 41.9%).
"""
from __future__ import annotations

import sys
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.evidence.tables import parse_columnar_budget  # noqa: E402

HIGH_FIRST = "Category\nHigh\nLow\nElectrical 310,000 120,000\nHVAC 250,000 90,000\nMillwork 180,000 70,000\nTotal 740,000 280,000\n"
LOW_FIRST = "Category\nLow\nHigh\nElectrical 120,000 310,000\nHVAC 90,000 250,000\nMillwork 70,000 180,000\nTotal 280,000 740,000\n"

PASSED: list[str] = []
FAILED: list[str] = []


def check(cond: bool, label: str) -> None:
    (PASSED if cond else FAILED).append(label)


for name, txt in [("high-first", HIGH_FIRST), ("low-first", LOW_FIRST)]:
    t = parse_columnar_budget(txt, source_doc="uploaded document", page=5)
    check(t.complete, f"{name}: table parses complete (Low/High headers present)")
    check(t.stated_total == Decimal("740000"),
          f"{name}: stated_total is the HIGH total 740,000 (got {t.stated_total})")
    # the high column of each data row is the larger of its two values
    hi = {r.label: r.cells["high"].numeric for r in t.rows}
    check(hi.get("Electrical") == Decimal("310000"), f"{name}: Electrical high=310,000")
    if t.stated_total:
        pct = (Decimal("310000") / t.stated_total * 100).quantize(Decimal("0.1"))
        check(pct == Decimal("41.9"), f"{name}: Electrical % of high total = 41.9 (got {pct}) — never >100%")

for label in FAILED:
    print(f"  [FAIL] {label}")
total = len(PASSED) + len(FAILED)
print(f"{'FAIL' if FAILED else 'PASS'}: test_budget_total_column ({len(PASSED)}/{total} passed, {len(FAILED)} failed)")
sys.exit(1 if FAILED else 0)
