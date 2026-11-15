"""The field patterns (app/parser/example_fields.py) on untrusted page text: linear time, and the same values.

Every pattern there was rewritten so that no two unbounded whitespace runs sit side by side, none starts with an
unanchored whitespace run, and a repeated word repeats a bounded number of times. This test holds the patterns as
they were (PREVIOUS, below) for one purpose: to show that on every text short enough for the old forms to be safe,
the new forms capture the same value at the same place, in the same order. Then it times the new forms on the
shapes that stalled the old ones, with explicit bounds the old forms miss by orders of magnitude.
"""
from __future__ import annotations

import random
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.parser import example_fields as ef  # noqa: E402
from app.parser import extract  # noqa: E402
from schemas.common import ExtractionMethod  # noqa: E402

PASSED: list[str] = []
FAILED: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    (PASSED if ok else FAILED).append(name)
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + ("" if ok else f"  -- {str(detail)[:300]}"))


# The patterns as they were before this change. Reference only; never used by the product.
PREVIOUS_LABELS = {
    "project_name": [r"project\s*name\s*[:\-]\s*(.+)", r"\bproject\s*[:\-]\s*(.+)"],
    "project_address": [r"(?:project\s*)?address\s*[:\-]\s*(.+)"],
    "parcel_apn": [r"(?:apn|parcel(?:\s*(?:no\.?|#))?)\s*[:\-#]?\s*([\w\-]+)"],
    "sheet_number": [r"sheet\s*(?:no\.?|number|#)?\s*[:\-]?\s*([A-Za-z]{1,2}-?\d+[\w.]*)"],
    "sheet_title": [r"sheet\s*title\s*[:\-]\s*(.+)"],
    "document_date": [r"\bdate\s*[:\-]\s*(.+)"],
    "revision_id": [r"\brev(?:ision)?\s*[:\-]?\s*([\w.\-]+)"],
    "designer_org": [r"(?:company|designer|prepared\s*by)\s*[:\-]\s*(.+)"],
}
PREVIOUS_CALLOUTS = {
    "setback": re.compile(r"((?:front|rear|side|interior\s*side|street\s*side)?\s*set\s?back)\s*[:\-]?\s*([0-9'\"\-. ]+)", re.I),
    "building_height": re.compile(
        r"((?:\b(?:building|max(?:imum|\.)?|overall)\s+(?:(?:allowable|allowed|building)\s+)*|^[ \t]*)height)"
        r"\s*[:\-]?\s*([0-9'\"\-. ]+(?:\s*(?:ft|feet))?)", re.I | re.M),
    "occupancy": re.compile(r"occupancy(?:\s*(?:group|classification|class))?\s*[:\-]?\s*([A-Za-z0-9\-/]+)", re.I),
    "parking": re.compile(r"parking(?:\s*(?:spaces|stalls|count|required|provided))?\s*[:\-]?\s*([0-9]+)", re.I),
    "lot_coverage": re.compile(r"(?:lot\s*)?coverage\s*[:\-]?\s*([0-9.]+\s*%?)", re.I),
    "square_footage": re.compile(r"(?:total|gross|building|floor)\s*(?:area|floor\s*area|s\.?f\.?)\s*[:\-]?\s*([0-9,]+)", re.I),
}
# The stock patterns only: a deployment's own extraction_labels.local.yaml patterns are prepended at import.
NEW_LABELS = {f: ps[-len(PREVIOUS_LABELS[f]):] for f, ps in ef._LABELS.items() if f in PREVIOUS_LABELS}
NEW_CALLOUTS = {k.value: rx for k, rx in ef._CALLOUTS}


def values(rx, text: str) -> list:
    """Where each value was captured and what it is, in order: the only part of a match the product uses."""
    return [(m.span(m.lastindex), m.group(m.lastindex)) for m in rx.finditer(text)]


print("== the same values, at the same places ==")
check("every stock field has a pattern to compare", set(NEW_LABELS) == set(PREVIOUS_LABELS)
      and set(NEW_CALLOUTS) == set(PREVIOUS_CALLOUTS), (sorted(NEW_LABELS), sorted(NEW_CALLOUTS)))
PAIRS = [(f"label {f} #{i + 1}", re.compile(old, re.I | re.M), re.compile(new, re.I | re.M))
         for f in PREVIOUS_LABELS for i, (old, new) in enumerate(zip(PREVIOUS_LABELS[f], NEW_LABELS[f]))]
PAIRS += [(f"callout {k}", PREVIOUS_CALLOUTS[k], NEW_CALLOUTS[k]) for k in PREVIOUS_CALLOUTS]

WORDS = ["sheet", "sheet no", "sheet no.", "sheet number", "sheet #", "sheet title", "project", "project name", "address",
         "parcel", "parcel no", "parcel #", "apn", "date", "rev", "revision", "company", "designer", "prepared by",
         "prepared", "by", "front", "rear", "side", "interior side", "street side", "interior", "set back", "setback",
         "set", "back", "building", "max", "max.", "maximum", "overall", "allowable", "allowed", "height", "ceiling",
         "occupancy", "group", "classification", "class", "parking", "spaces", "stalls", "required", "lot", "coverage",
         "total", "gross", "floor", "area", "floor area", "sf", "s.f.", "ft", "feet", "A-101", "A1", "no12", "R-3",
         "B", "12", "5", "25'-0\"", "10'", "35 ft", "4,250", "45%", "45 %", "3.5", "-", ":", "#", ".", ",", "'", "\"",
         "see", "x", "!", "%"]
GAPS = ["", " ", " ", " ", "  ", "\t", "\n", "\n", " \n ", "\n  ", "\xa0", ":", ": ", " - ", "-", " : "]
rnd = random.Random(20261113)


def sample() -> str:
    return "".join(rnd.choice(WORDS) + rnd.choice(GAPS) for _ in range(rnd.randint(1, 9)))


TEXTS = [sample() for _ in range(40_000)]
TEXTS += ["".join(rnd.choice("sheetno.#:- \n\tA1revparcl5'\"%") for _ in range(rnd.randint(0, 24))) for _ in range(40_000)]
TEXTS += [
    "SHEET NO: A-201\nSHEET TITLE: FLOOR PLAN\nPROJECT NAME: Example House\nDATE: 2024.01.15\nREV 3\nAPN: 123-456-789",
    "FRONT SETBACK: 25'-0\"\nREAR YARD SETBACK\n10'-0\"\nMAXIMUM ALLOWABLE BUILDING HEIGHT 35 FT\nCEILING HEIGHT 9'-0\"",
    "OCCUPANCY GROUP: R-3\nPARKING SPACES PROVIDED: 2\nLOT COVERAGE 45 %\nTOTAL FLOOR AREA: 4,250\nHEIGHT: 28'-6\"",
    "SEE SHEET A-501 FOR DETAILS\nsheet\n\nA-101\nparcel # - 12\nrevision - -B\nbuilding building height 30 feet",
    "max height\t12\nheight 5   \t ft\n   height - 7\noverall allowed building height: 40'",
]
for name, old, new in PAIRS:
    differing = [t for t in TEXTS if values(old, t) != values(new, t)]
    found = sum(1 for t in TEXTS if old.search(t))
    check(f"{name}: same captured values on {len(TEXTS):,} texts ({found:,} with a match)", not differing and found > 50,
          [(t, values(old, t), values(new, t)) for t in differing[:2]] or found)
# The one place the two forms can differ: a height qualified by more than MAX_HEIGHT_QUALIFIERS further words.
chain = "maximum " + "allowable " * (ef.MAX_HEIGHT_QUALIFIERS + 1) + "height 30 ft"
check("a height behind more qualifying words than any real label has is no longer read (stated bound)",
      values(PREVIOUS_CALLOUTS["building_height"], chain) and not values(NEW_CALLOUTS["building_height"], chain)
      and values(NEW_CALLOUTS["building_height"], "maximum " + "allowable " * ef.MAX_HEIGHT_QUALIFIERS + "height 30 ft"))

print("\n== time is proportional to the text ==")


def timed(fn) -> float:
    t0 = time.perf_counter()
    fn()
    return time.perf_counter() - t0


def scan(rx, text):
    for _ in rx.finditer(text):
        pass


# The reported inputs first. On the patterns as they were: 1.7 s at N=1000 for the first (cubic), 1.5 s for the
# height pattern on 72,000 characters of "building ".
dt = timed(lambda: extract._extract_title_block("sheet" + " " * 1000 + "!", 1))
check(f"title block, 'sheet' + 1,000 spaces + '!': {dt * 1000:.1f} ms (was 1.7 s)", dt < 0.05, dt)
dt = timed(lambda: extract._extract_title_block("sheet" + " " * 300_000 + "!", 1))
check(f"title block, 'sheet' + 300,000 spaces + '!': {dt * 1000:.0f} ms", dt < 1.5, dt)
dt = timed(lambda: scan(NEW_CALLOUTS["building_height"], "building " * 8000))
check(f"height pattern on 72,000 characters of 'building ': {dt * 1000:.1f} ms (was 1.5 s)", dt < 0.15, dt)
dt = timed(lambda: scan(NEW_CALLOUTS["setback"], " " * 100_000 + "x"))
check(f"setback pattern on 100,000 spaces: {dt * 1000:.1f} ms (the old form restarted its whitespace run at every space)",
      dt < 0.15, dt)

# Then every pattern against every hostile shape, at one size and at four times that size. A linear pattern takes
# about four times as long; a quadratic one sixteen, a cubic one sixty-four. The absolute bound catches both.
HEADS = ["sheet", "sheet no", "sheet no.", "sheet title", "project", "project name", "address", "parcel", "parcel no", "apn",
         "date", "rev", "revision", "company", "prepared", "prepared by", "front", "side", "interior", "set", "setback",
         "set back", "building", "max", "maximum", "overall", "height", "building height", "allowable", "occupancy",
         "occupancy group", "parking", "parking spaces", "lot", "coverage", "total", "gross", "floor", "floor area",
         "a", "a1", "1", "sf", ""]
FILLS = [" ", "\t", "\n", " \n", "\xa0", "-", ":", ".", "a", "1", "'"]
TAILS = ["", "!", "x", ":", ":!", "\n!"]
SHAPES = {"head, fill run, tail": lambda h, f, t, n: h + f * n + t,
          "head and fill repeated, tail": lambda h, f, t, n: (h + f) * n + t,
          "fill run, head, fill run, tail": lambda h, f, t, n: f * n + h + f * n + t}
ALL = [(f"label {f} #{i + 1}", re.compile(p, re.I | re.M)) for f, ps in NEW_LABELS.items() for i, p in enumerate(ps)]
ALL += [(f"callout {k}", rx) for k, rx in NEW_CALLOUTS.items()]
ALL += [("room/area line", ef._SPACE_RE), ("sheet-number label", extract._SHEET_NUM_LABEL_RE),
        ("sheet-number token", extract._SHEET_NUM_TOKEN_RE)]
N = 1500


# The total over every shape is a throughput budget, so it depends on how fast this machine runs regular
# expressions. It was set at 20 s on a machine where the calibration below takes 0.06 s; a slower machine gets a
# proportionally larger budget, a faster one never a smaller one. The per-input bound (0.25 s) and the scaling
# check below don't depend on the machine.
def calibration() -> float:
    rx = re.compile(r"(?:(?:front|rear|side|interior\s*side)\s*)?set\s?back", re.I)
    text = "a b\n" * 500_000
    return min(timed(lambda: scan(rx, text)) for _ in range(5))


def per_call(fn) -> float:
    """Seconds per call, from repeated calls lasting at least 10 ms, the best of three: steady at any size."""
    best = float("inf")
    for _ in range(3):
        calls, t0 = 0, time.perf_counter()
        while True:
            fn(); calls += 1
            elapsed = time.perf_counter() - t0
            if elapsed >= 0.01:
                break
        best = min(best, elapsed / calls)
    return best


SPEED = max(1.0, calibration() / 0.06)
BUDGET = 20.0 * SPEED
print(f"  (this machine runs the calibration at {SPEED:.2f}x the reference time; total budget {BUDGET:.0f} s)")
for name, rx in ALL:
    worst, worst_at, total, cases = 0.0, "", 0.0, 0
    slowest: list[tuple[float, str, str, str, str]] = []
    for h in HEADS:
        for f in FILLS:
            for t in TAILS:
                for sname, shape in SHAPES.items():
                    if not h and sname == "head and fill repeated, tail":
                        continue
                    dt = timed(lambda: scan(rx, shape(h, f, t, 4 * N)))
                    total += dt
                    cases += 1
                    if dt > worst:
                        worst, worst_at = dt, f"{sname}: {h!r} {f!r} {t!r}"
                    slowest = sorted(slowest + [(dt, sname, h, f, t)], reverse=True)[:3]
    check(f"{name}: {cases:,} hostile shapes of 6,000 repeats, slowest {worst * 1000:.1f} ms, all together {total:.2f} s",
          worst < 0.25 and total < BUDGET, f"{worst:.3f}s at {worst_at}; total {total:.1f}s of {BUDGET:.0f}s")
    # Time grows with the text, not faster: the three slowest shapes at 1,500 and at 6,000 repeats. Linear is about
    # four times as long, quadratic sixteen.
    ratios = []
    for _, sname, h, f, t in slowest:
        small = per_call(lambda: scan(rx, SHAPES[sname](h, f, t, N)))
        large = per_call(lambda: scan(rx, SHAPES[sname](h, f, t, 4 * N)))
        ratios.append(large / small)
    check(f"{name}: the slowest shapes take {max(ratios):.1f}x as long at four times the length (linear is about 4x)",
          max(ratios) < 8, [round(r, 1) for r in ratios])

print("\n== the callers ==")
page = "\n".join(["sheet" + " " * 2000 + "!", "parcel" + "\t" * 2000 + "!", "rev" + " " * 2000 + "!",
                  "setback" + "\t" * 2000 + "x", "parking spaces" + " \n" * 1000 + "!", "building " * 2000,
                  " " * 20_000, "SHEET NO: A-201", "SHEET TITLE: SECOND FLOOR PLAN", "FRONT SETBACK: 25'-0\"",
                  "BUILDING HEIGHT: 35 FT", "LIVING ROOM      320 SF"])
t0 = time.perf_counter()
limits: list = []
tb, found = extract._extract_title_block(page, 1, limits=limits)
callouts = extract._extract_callouts(page, None, "A-201", 1, method=ExtractionMethod.vision)
spaces = extract._extract_spaces(page, "A-201", 1)
dt = time.perf_counter() - t0
check(f"a page of hostile lines with a real title block, two measures and a room: read in {dt * 1000:.0f} ms, values intact",
      dt < 1.0 and found and tb.sheet_number.value == "A-201" and tb.sheet_title.value == "SECOND FLOOR PLAN"
      and sorted((c.kind.value, c.value.value) for c in callouts) == [("building_height", "35 FT"), ("setback", "25'-0\"")]
      and [(s.name.value, s.area_sqft.value) for s in spaces] == [("LIVING ROOM", 320.0)],
      f"{dt:.2f}s {tb.sheet_number} {[(c.kind.value, c.value.value) for c in callouts]} {spaces}")

total = len(PASSED) + len(FAILED)
print(f"\n{'FAIL' if FAILED else 'PASS'}: test_field_pattern_bounds ({len(PASSED)}/{total} passed, {len(FAILED)} failed)")
sys.exit(1 if FAILED else 0)
