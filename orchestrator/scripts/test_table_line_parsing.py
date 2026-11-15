"""Splitting a table line into its label and its trailing figures: correct, and linear-time on hostile input.

Uploaded document text is untrusted. The split is done by tokenizing the line once and walking backward, never by
a regular expression with nested repetition over the whole line, so a pathological line cannot stall a request.
"""
from __future__ import annotations

import sys
import time
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.evidence import tables  # noqa: E402
from app.evidence.tables import (MAX_ROW_LINE_CHARS, currency_row, extract_currency_rows,  # noqa: E402
                                 parse_columnar_budget, split_trailing_numbers)
from evidence_budget_fixture import HIGH, HIGH_TOTAL, LOW, PAGE_TEXT  # noqa: E402

PASSED: list[str] = []
FAILED: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    (PASSED if ok else FAILED).append(name)
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + ("" if ok else f"  -- {str(detail)[:300]}"))


CASES = [
    ("Acoustic Treatment & Millwork 98,700", ("Acoustic Treatment & Millwork", ["98,700"])),
    ("    Distributed Audio Budget ", ("Distributed Audio Budget", [])),
    ("$485,150 $1,025,350", ("", ["$485,150", "$1,025,350"])),
    ("$ 485,150 $ 1,025,350", ("", ["$485,150", "$1,025,350"])),
    ("Conditioned Area: 9,640", ("Conditioned Area:", ["9,640"])),
    ("Cat6 Wiring Budget", ("Cat6 Wiring Budget", [])),
    ("Phase 2 Audio Budget 12,000 30,500", ("Phase 2 Audio Budget", ["12,000", "30,500"])),
    ("Wiring Cat6", ("Wiring Cat6", [])),
    ("TVs between 60\" - 100\" diagonal size :", ("TVs between 60\" - 100\" diagonal size :", [])),
    ("Credit -5,000 -1,250.50", ("Credit", ["-5,000", "-1,250.50"])),
    ("12,34 56", ("12,34", ["56"])),
    ("", ("", [])),
]
for line, want in CASES:
    check(f"split {line!r}", split_trailing_numbers(line) == want, split_trailing_numbers(line))

print("\n== hostile lines return promptly ==")
HOSTILE = {
    "digit groups and spaces ending in a non-number": "1 " * 100 + "12,345 " * 20 + "x",
    "the same, far over the row-length cap": "1 " * 200_000 + "12,345 " * 50_000 + "x",
    "currency signs and spaces ending in a non-number": ("$ " * 100 + "1,000 " * 30 + "!")[:MAX_ROW_LINE_CHARS],
    "one enormous digit token then a letter": "9" * 500_000 + "a",
    "comma groups without end then a letter": "1," + "000," * 200_000 + "x",
    "alternating number and tab": ("7\t" * 190 + "z")[:MAX_ROW_LINE_CHARS],
}
for name, line in HOSTILE.items():
    t0 = time.perf_counter()
    label, nums = split_trailing_numbers(line)
    dt = time.perf_counter() - t0
    check(f"{name} ({len(line):,} chars): {dt * 1000:.1f} ms, no figures taken", dt < 0.5 and nums == [], f"{dt:.3f}s {nums[:3]}")
page = "Low\nHigh\n" + "\n".join(HOSTILE.values()) + "\nAlpha Budget\n100\n900\nBravo Budget\n200\n800\nTotal:\n$300 $1,700\n"
t0 = time.perf_counter()
t = parse_columnar_budget(page, source_doc="hostile.pdf")
dt = time.perf_counter() - t0
check(f"a whole page of hostile lines parses in {dt * 1000:.0f} ms and still reads its two real rows",
      dt < 2.0 and [r.label for r in t.rows] == ["Alpha", "Bravo"] and t.stated_total == Decimal("1700"),
      f"{dt:.2f}s {[r.label for r in t.rows]}")
for name, line in {"200,000 label characters and no currency sign": "a" * 200_000,
                   "200,000 label characters then a currency sign with no amount": "a " * 100_000 + "$",
                   "label characters and dashes then a currency sign": ("ab - " * 79 + "$")}.items():
    t0 = time.perf_counter()
    rows = extract_currency_rows(line + "\nAlpha: $100\nBravo: $200\nTotal: $300\n", source_doc="hostile.pdf")
    dt = time.perf_counter() - t0
    check(f"currency-list parser, {name} ({len(line):,} chars): {dt * 1000:.1f} ms, real rows still read",
          dt < 0.5 and [r.label for r in rows.rows] == ["Alpha", "Bravo"] and rows.stated_total == Decimal("300"),
          f"{dt:.3f}s {[r.label for r in rows.rows]}")
check("a line over the row-length cap is treated as prose (its trailing figures are not cell values)",
      split_trailing_numbers("word " * 100 + "1,000 2,000") == ("word " * 100 + "1,000 2,000", []))

print("\n== a currency row is read in one pass: same rows as the pattern it replaced, in linear time ==")
import itertools  # noqa: E402
import random  # noqa: E402
import re  # noqa: E402

# The pattern extract_currency_rows used before. Kept here only as the reference the one-pass reader is compared
# with, on lines short enough for it to be safe: it is cubic in the line's length on a line that never matches.
_OLD_ROW = re.compile(r"(?P<label>[A-Za-z][A-Za-z0-9 &/\-'’.]+?)\s*[:\-–]?\s*(?P<cur>[$£€])\s?"
                      r"(?P<num>\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)")


def _old(line: str):
    m = _OLD_ROW.search(line)
    return (m.group("label"), m.group("cur"), m.group("num")) if m else None


ROWS = [
    ("Lighting Control: $48,500", ("Lighting Control", "$", "48,500")),
    ("Audio - $ 1,250.50 allowance", ("Audio", "$", "1,250.50")),
    ("A $5", ("A ", "$", "5")),
    ("A$5", None),
    ("Shades & Drapery – €12,000", ("Shades & Drapery", "€", "12,000")),
    ("2 Rack Budget $900 then Wiring $100", ("Rack Budget", "$", "900")),
    ("Cost: $ x, Wiring $12", ("Wiring", "$", "12")),
    ("O'Brien's A/V   :   £7", ("O'Brien's A/V", "£", "7")),
    ("Total -- $5", ("Total -", "$", "5")),
    ("$100 only", None),
]
for line, want in ROWS:
    got = currency_row(line)
    check(f"row {line!r}", got == want and got == _old(line), f"{got} / pattern {_old(line)}")
mismatch, compared, matched = [], 0, 0
for n in range(6):
    for chars in itertools.product("a1 $-:,.\t(", repeat=n):
        line = "".join(chars)
        compared += 1
        matched += _old(line) is not None
        if currency_row(line) != _old(line):
            mismatch.append(line)
rnd = random.Random(20261113)
alphabet = list("aBz109  \t\xa0$$£€:-–,.&/'’(x٣é\x0b")
for _ in range(60_000):
    line = "".join(rnd.choice(alphabet) for _ in range(rnd.randint(0, 40)))
    compared += 1
    matched += _old(line) is not None
    if currency_row(line) != _old(line):
        mismatch.append(line)
for line in (PAGE_TEXT + "\nAlpha: $100\nBravo - $ 200\nTotal: $300\n").splitlines():
    compared += 1
    if currency_row(line) != _old(line):
        mismatch.append(line)
check(f"{compared:,} lines (every string of up to 5 characters over a 10-character alphabet, 60,000 random lines, "
      f"the budget fixture): same result as the pattern on every one ({matched:,} are rows)",
      not mismatch and matched > 3000, mismatch[:3])

# The reported input: label characters, a long run of spaces, a currency sign with no amount. 2.4 s per line on
# the pattern at the 400-character cap.
reported = "a" * 100 + " " * 298 + "$x"
t0 = time.perf_counter()
for _ in range(200):
    got = currency_row(reported)
dt = (time.perf_counter() - t0) / 200
check(f"the reported 400-character line: {dt * 1e6:.0f} microseconds, no row (the pattern took 2.4 s)",
      got is None and dt < 0.01, f"{dt:.4f}s {got}")
hostile_page = "\n".join([reported, "a" * 100 + " " * 297 + "$ x", ("ab " * 132 + "$")[:400], ("a -" * 133)[:399] + "$",
                          ("a $" * 134)[:400], ("a\t" * 199) + "$1"] * 200)
t0 = time.perf_counter()
rows = extract_currency_rows(hostile_page + "\nAlpha: $100\nBravo: $200\nTotal: $300\n", source_doc="hostile.pdf")
dt = time.perf_counter() - t0
check(f"1,200 hostile 400-character lines in one text: {dt * 1000:.0f} ms, the real rows still read",
      dt < 2.0 and [r.label for r in rows.rows][-2:] == ["Alpha", "Bravo"] and rows.stated_total == Decimal("300"),
      f"{dt:.2f}s {len(rows.rows)}")


class _Counted(str):
    """A line that counts every character read from it, so the bound is on work done, not on a clock."""
    reads = 0

    def __getitem__(self, i):
        _Counted.reads += 1
        return str.__getitem__(self, i)


worst = 0.0
for line in [reported, ("ab " * 132 + "$")[:400], ("a $1x" * 80)[:400], ("a - " * 99) + "$ 1", "$" * 400, "a" * 399 + "$",
             (" " * 199 + "$") * 2]:
    _Counted.reads = 0
    currency_row(_Counted(line))
    worst = max(worst, _Counted.reads / max(1, len(line)))
check(f"work is proportional to the line: at most {worst:.1f} indexed reads per character on the worst shapes",
      worst <= 4.0, worst)
check("the parser no longer holds a whole-line row pattern", not hasattr(tables, "_ROW"))

print("\n== the existing budget fixture parses exactly as before ==")
t = parse_columnar_budget(PAGE_TEXT, source_doc="k.pdf")
check("8 rows, every Low and High figure in document order, High total",
      [f"{int(r.cells['low'].numeric):,}" for r in t.rows] == LOW
      and [f"{int(r.cells['high'].numeric):,}" for r in t.rows] == HIGH
      and f"{int(t.stated_total):,}" == HIGH_TOTAL and t.complete, [r.label for r in t.rows])

total = len(PASSED) + len(FAILED)
print(f"\n{'FAIL' if FAILED else 'PASS'}: test_table_line_parsing ({len(PASSED)}/{total} passed, {len(FAILED)} failed)")
sys.exit(1 if FAILED else 0)
