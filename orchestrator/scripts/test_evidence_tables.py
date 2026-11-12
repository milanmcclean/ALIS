"""Proof for the deterministic table engine: the program, not the model, ranks a budget table and works out
percentages, and the answers come from the source text rather than being written into the code.

The budget list below is synthetic. Expected values were worked out by hand (stated High total 1,025,350):
  1. Acoustic Treatment & Millwork  $231,450   231,450 / 1,025,350 = 22.57% -> 22.6%
  2. Lighting Control               $206,800   206,800 / 1,025,350 = 20.17% -> 20.2%
  3. Distributed Audio              $198,750   198,750 / 1,025,350 = 19.38% -> 19.4%
The list carries six of the page's eight categories, so its rows sum to 945,750, not the stated total; a
percentage taken against that sum would read 24.5% for the top row. Further fixtures cover a large value at
the END (the case an early-stopping reader gets wrong), negative values, repeated labels, thousands
separators, missing values and an incomplete table."""
from __future__ import annotations

import sys
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.evidence.tables import TableIncomplete, extract_currency_rows, from_rows, rounded  # noqa: E402

PASSED: list[str] = []
FAILED: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    (PASSED if ok else FAILED).append(name)
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + ("" if ok else f"  -- {detail}"))


# --- a line-per-row currency list with a total line --------------------------------------------------------
# The amounts are the source; the ranking and percentages below are derived by the engine and compared with
# the hand-worked values in the docstring. Document order is not rank order, and the largest row is last.
BUDGET = """Kestrelmoor technology budget - high estimates (page 3)
Network and Wi-Fi: $39,850
Distributed Audio: $198,750
Automated Shades: $126,300
Lighting Control: $206,800
Display and Projection: $142,600
Acoustic Treatment & Millwork: $231,450
High-end total: $1,025,350
"""
STATED_TOTAL = Decimal("1025350")
LISTED_SUM = (Decimal("39850") + Decimal("198750") + Decimal("126300") + Decimal("206800")
              + Decimal("142600") + Decimal("231450"))   # = 945,750

t = extract_currency_rows(BUDGET, source_doc="Kestrelmoor budget.pdf", page=3)
check("the total line is taken as the stated total, not as a category row",
      t.stated_total == STATED_TOTAL and len(t.rows) == 6, f"rows={len(t.rows)} total={t.stated_total}")

top3 = t.rank("amount", n=3, largest=True)
pcts = {r.row_id: pct for r, v, pct in t.percentages("amount")}
ranked = [(r.label, v, rounded(pcts[r.row_id])) for r, v in top3]
expect = [("Acoustic Treatment & Millwork", Decimal("231450"), Decimal("22.6")),
          ("Lighting Control", Decimal("206800"), Decimal("20.2")),
          ("Distributed Audio", Decimal("198750"), Decimal("19.4"))]
check("the derived top 3 by cost are correct (label, amount, %)", ranked == expect, f"got={ranked}")
check("percentages use the STATED total (1,025,350), not the summed total of the listed rows (945,750)",
      t.stated_total is not None and LISTED_SUM == Decimal("945750") and LISTED_SUM != t.stated_total
      and rounded((Decimal("231450") / t.stated_total) * 100) == Decimal("22.6")
      and rounded((Decimal("231450") / LISTED_SUM) * 100) == Decimal("24.5"),
      f"stated={t.stated_total} listed_sum={LISTED_SUM}")
mx = t.extremum("amount", largest=True)
check("max is Acoustic Treatment & Millwork $231,450",
      mx[0].label == "Acoustic Treatment & Millwork" and mx[1] == Decimal("231450"), f"got={mx[0].label} {mx[1]}")

# --- a large value near the END, reordered, with thousands separators ---------------------------------------
# A reader that stops early ranks the first large value it sees; the engine ranks the real maximum.
syn = from_rows([("Alpha", "$12,000"), ("Bravo", "$9,500"), ("Charlie", "$15,250"),
                 ("Delta", "$8,000"), ("Echo (largest, at the end)", "$99,900")],
                source_doc="syn-large-at-end")
mx = syn.extremum("amount", largest=True)
check("max is the LARGE value at the END (not the first large one)",
      mx[0].label.startswith("Echo") and mx[1] == Decimal("99900"), f"got={mx[0].label} {mx[1]}")
check("top 2 ranks Echo then Charlie",
      [r.label for r, _ in syn.rank("amount", n=2)] == ["Echo (largest, at the end)", "Charlie"])

# --- negative values ----------------------------------------------------------------------------------------
neg = from_rows([("Credit adjustment", "-$5,000"), ("Base scope", "$40,000"), ("Change order", "$7,500")],
                source_doc="syn-neg")
check("a negative amount is parsed as negative",
      neg._row("Credit adjustment").cells["amount"].numeric == Decimal("-5000"),
      f"got={neg._row('Credit adjustment').cells['amount'].numeric}")

# --- similar descriptions stay distinct rows ----------------------------------------------------------------
sim = from_rows([("Lighting - interior", "$30,000"), ("Lighting - exterior", "$18,000"),
                 ("Lighting - interior", "$5,000")], source_doc="syn-similar")
check("a repeated label is kept as DISTINCT rows (not merged)",
      len(sim.rows) == 3 and any("not merged" in w for w in sim.warnings), f"rows={len(sim.rows)} warn={sim.warnings}")
check("the total sums ALL rows, including both 'interior' entries (30,000 + 18,000 + 5,000 = 53,000)",
      sim.total("amount") == Decimal("53000"))

# --- a missing value does not vote --------------------------------------------------------------------------
miss = from_rows([("Scope A", "$10,000"), ("Scope B", "TBD"), ("Scope C", "$4,000")], source_doc="syn-missing")
check("an unparseable 'TBD' row is excluded from arithmetic and flagged in the warnings",
      miss.count("amount") == 2 and miss.total("amount") == Decimal("14000")
      and any("did not parse" in w for w in miss.warnings))

# --- safeguard: no document-wide ranking over an incomplete table -------------------------------------------
partial = from_rows([("Seen 1", "$10,000"), ("Seen 2", "$20,000")], source_doc="syn-partial", complete=False)
refused = False
try:
    partial.rank("amount", n=1)
except TableIncomplete:
    refused = True
check("top-N over an INCOMPLETE table is refused (TableIncomplete), not guessed", refused)

print(f"{'FAIL' if FAILED else 'PASS'}: test_evidence_tables ({len(FAILED)} failed)")
sys.exit(1 if FAILED else 0)
