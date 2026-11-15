"""Plan Review's level-elevation and feet-and-inches patterns on untrusted note text: linear, and unchanged.

A note's text comes from the uploaded sheet and has no length cap. The elevation pattern's lookahead used to hold
two whitespace runs either side of an optional dash, which took time quadratic in a run of spaces after a foot
mark (2.4 s on 32,000 spaces). The patterns as they were are kept below only as the reference for the comparison.
Synthetic text only. Deterministic.
"""
from __future__ import annotations

import random
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import fitz  # noqa: E402

from app.review import plan  # noqa: E402

PASSED: list[str] = []
FAILED: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    (PASSED if ok else FAILED).append(name)
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + ("" if ok else f"  -- {str(detail)[:300]}"))


OLD_ELEVATION = re.compile(r"(?<![\d.'\-/])\+?(\d{1,4}(?:\.\d{1,2})?)\s*'(?!\s*-?\s*\d)")
OLD_FEET_INCHES = re.compile(rf"^(\d+)\s*'(?:\s*-?\s*({plan._NUM})\s*\")?$")

print("== the same readings ==")
rnd = random.Random(20261113)
BITS = ["456.00'", "457'", "+12.5'", "12'", "6\"", "1/2\"", "12' - 6\"", "12'-6\"", "0", "7", "456.00", "'", "\"", "-", " ", " ",
        "  ", "\t", "\n", " - ", "F.F.", "LOWER LEVEL", "MAIN FLOOR", ".", "/", "x", "3 1/2", "EL.", ":"]
texts = ["".join(rnd.choice(BITS) for _ in range(rnd.randint(1, 10))) for _ in range(60_000)]
texts += ["LOWER LEVEL: 456.00' F.F.", "MAIN LEVEL F.F. 468.50'", "T.O. WALL 12' - 6\"", "12'   -   6 1/2\"", "9'-0\" CLG", "1'\t\t-\n4"]
differ = [t for t in texts if OLD_ELEVATION.findall(t) != plan._ELEVATION.findall(t)
          or [m.span() for m in OLD_ELEVATION.finditer(t)] != [m.span() for m in plan._ELEVATION.finditer(t)]]
found = sum(1 for t in texts if OLD_ELEVATION.search(t))
check(f"elevations: same matches on {len(texts):,} texts ({found:,} with one)", not differ and found > 1000, differ[:3])
values = [t.strip() for t in texts]
differ = [v for v in values if (OLD_FEET_INCHES.match(v) and OLD_FEET_INCHES.match(v).groups()) != (plan._FEET_INCHES.match(v) and plan._FEET_INCHES.match(v).groups())]
found = sum(1 for v in values if OLD_FEET_INCHES.match(v))
check(f"feet and inches: same readings on {len(values):,} values ({found:,} read)", not differ and found > 300, differ[:3])

print("\n== time is proportional to the note ==")


def timed(fn) -> float:
    t0 = time.perf_counter()
    fn()
    return time.perf_counter() - t0


for n in (32_000, 320_000):
    dt = timed(lambda: plan._ELEVATION.findall("LOWER LEVEL F.F. 1'" + " " * n + "x"))
    check(f"the reported note, one foot mark then {n:,} spaces: {dt * 1000:.1f} ms" + (" (was 2.4 s)" if n == 32_000 else ""),
          dt < (0.05 if n == 32_000 else 0.5), dt)
for name, text in {"foot marks each followed by 200 spaces": ("1'" + " " * 200) * 400 + "x",
                   "tabs and newlines after a foot mark": "1'" + "\t\n" * 40_000 + "x",
                   "spaces, a dash, spaces, no digit": "1'" + " " * 40_000 + "-" + " " * 40_000 + "x",
                   "80,000 digits": "1" * 80_000, "80,000 foot marks": "'" * 80_000,
                   "digits and spaces": "12 " * 30_000}.items():
    dt = timed(lambda: plan._ELEVATION.findall(text))
    check(f"elevations, {name} ({len(text):,} chars): {dt * 1000:.1f} ms", dt < 0.5, dt)
    dt = timed(lambda: plan._FEET_INCHES.match(text))
    check(f"feet and inches, {name}: {dt * 1000:.1f} ms", dt < 0.5, dt)

# Through the check itself: 60 notes of 32,000 spaces each (2.4 s a note before), beside two real notes that differ.
rect = fitz.Rect(0, 0, 10, 10)
hostile = [plan.Note(0, "LOWER LEVEL F.F. 1'" + " " * 32_000 + "x", rect) for _ in range(60)]
real = [plan.Note(0, "MAIN LEVEL: 456.00' F.F.", rect), plan.Note(1, "MAIN LEVEL: 457.00' F.F.", rect)]
examined: dict = {}
t0 = time.perf_counter()
findings = plan._level_conflicts([hostile + [real[0]], [real[1]]], examined)
dt = time.perf_counter() - t0
check(f"the level check over 60 such notes and a real conflict: {dt * 1000:.0f} ms, the conflict is found",
      dt < 2.0 and len(findings) == 1 and "main level finished floor" in findings[0].issue, f"{dt:.2f}s {findings[:1]}")


# ════════════════════════════════════════════════════════════════════════════════════════════════════════════
# The older rule patterns (stairs, heights, pool fence, singular measures) and the other patterns a doubling-size
# fuzz of every compiled pattern in the shipped modules found super-linear. As above, the previous forms are kept
# here only as the reference for the comparison.
# ════════════════════════════════════════════════════════════════════════════════════════════════════════════
from decimal import Decimal  # noqa: E402

from app.agents.tasks import base as task_base  # noqa: E402
from app.evidence import calc, tables  # noqa: E402
from app.parser import sheet_layout  # noqa: E402

N = plan._NUM
OLD = {
    "_HEIGHT": re.compile(
        rf"(?:(?P<pre>\bAT|@|HEIGHT(?:\s+OF)?|MIN(?:IMUM|\.)?)\s*)?"
        rf"(?:(?P<lo>{N})\s*(?:-|TO|–)\s*(?P<hi>{N})\s*\"|(?P<ft>\d+)\s*'\s*-?\s*(?:(?P<inch>{N})\s*\")?|(?P<in>{N})\s*\")"
        rf"(?P<post>\s*(?:MIN(?:IMUM|\.)?\s*)?(?:HIGH|HT\b|HEIGHT|ABOVE|A\.?F\.?F))?", re.I),
    "_STAIR": re.compile(r"(?P<r>\d+)\s*RISERS?\b.*?(?P<t>\d+)\s*TREADS?\b(?:.*?\b(?P<l>\d+|ONE|TWO|THREE|FOUR|NO)\s+LANDINGS?\b)?", re.I),
    "_RISE": re.compile(rf"(?:RISERS?\s*(?:AT|@)\s*(?:\+/-|±)?\s*(?P<a>{N})\s*\"|(?P<b>{N})\s*\"\s*RISE\b)", re.I),
    "_TREAD": re.compile(rf"(?:TREADS?\s*(?:AT|@)\s*(?P<a>{N})\s*\"|(?P<b>{N})\s*\"\s*TREAD\b)", re.I),
    "_MIN_TREAD": re.compile(rf"(?P<v>{N})\s*\"\s*MIN(?:IMUM|\.)?\s*TREAD|MIN(?:IMUM|\.)?\s*TREAD\s*(?:OF\s*)?(?P<w>{N})\s*\"", re.I),
    "pool fence": re.compile(r"\bPOOL\b.*\bFENCE|\bFENCE\b.*\bPOOL\b", re.I),
    "_SINGULAR_MEASURE": re.compile(r"\b(?:FRONT|REAR)\b.*\bSET\s?BACK\b|\b(?:BUILDING|OVERALL)\s+HEIGHT\b", re.I),
    "_SCALE_TAIL": re.compile(r"\s*[-–:,]?\s*\bSCALE\b.*$", re.I),
    "_FIGURE": re.compile(r"(?P<cur>[$£€])\s?(?P<m>\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)"
                          r"|(?P<p>\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)\s?%"
                          r"|(?P<t>\d{1,3}(?:,\d{3})+(?:\.\d+)?)"),
}

print("\n== the same readings as the patterns they replace ==")
rnd = random.Random(20261114)
WORDS = ["12", "7", "3", "0", "16", "1.5", "7 3/4", "11", "42", "36", "100", "1234", "STAIR", "RISERS", "RISER", "TREADS", "TREAD",
         "RISE", "LANDINGS", "LANDING", "ONE", "TWO", "NO", "AT", "@", "+/-", "±", "MIN", "MIN.", "MINIMUM", "MAX", "OF", "HEIGHT",
         "HIGH", "HT", "A.F.F", "ABOVE", "TO", "-", "–", "\"", "\"", "'", "'", "GUARDRAIL", "HANDRAIL", "POOL", "FENCE", "FENCES",
         "POOLS", "FRONT", "REAR", "SIDE", "YARD", "SETBACK", "SET BACK", "SET\nBACK", "BUILDING", "OVERALL", "SCALE", "SCALES",
         "PLAN", ":", ",", ".", "x", "$", "%", "1,234", "12,345.6", "\n", "\n", "\t"]
GAPS = ["", "", " ", " ", " ", "  ", "\n", "\t"]


def sample(lo: int = 1, hi: int = 12) -> str:
    return "".join(rnd.choice(WORDS) + rnd.choice(GAPS) for _ in range(rnd.randint(lo, hi)))


CORPUS = [sample() for _ in range(120_000)]
CORPUS += ["".join(rnd.choice("0123456789 .'\"-/@$%,\nRISETADNG") for _ in range(rnd.randint(0, 30))) for _ in range(60_000)]
def num() -> str:
    return rnd.choice(["12", "7", "16", "1.5", "7 3/4", "11", "10 1/2", "0", "123456", "7.75", "1.2.3", "42"])


def gap() -> str:
    return rnd.choice(["", " ", " ", "  ", "\n", "\t", " - ", ", ", " x ", " 9 ", " 3 TREADS ", " POOL ", " FENCE "])


FORMS = [lambda: f"{num()}{gap()}RISER{rnd.choice(['', 'S'])}{gap()}{sample(0, 3)}{num()}{gap()}TREAD{rnd.choice(['', 'S'])}{gap()}{sample(0, 2)}"
                 f"{rnd.choice(['', num() + ' LANDINGS', 'ONE LANDING', 'NO  LANDINGS', 'TWO' + gap() + 'LANDINGS'])}",
         lambda: f"RISER{rnd.choice(['', 'S'])}{gap()}{rnd.choice(['AT', '@'])}{gap()}{rnd.choice(['', '+/-', '±'])}{gap()}{num()}{gap()}\"{sample(0, 2)}",
         lambda: f"{sample(0, 2)}{num()}{gap()}\"{gap()}{rnd.choice(['RISE', 'RISER', 'TREAD', 'TREADS', 'MIN TREAD', 'MINIMUM  TREAD', 'MIN. TREAD'])}{sample(0, 2)}",
         lambda: f"TREAD{rnd.choice(['', 'S'])}{gap()}{rnd.choice(['AT', '@'])}{gap()}{num()}{gap()}\"",
         lambda: f"MIN{rnd.choice(['', '.', 'IMUM'])}{gap()}TREAD{gap()}{rnd.choice(['', 'OF', 'OF '])}{num()}{gap()}\"",
         lambda: f"{rnd.choice(['POOL', 'POOLS', 'FENCE', 'FENCES', 'A POOL'])}{gap()}{sample(0, 3)}{rnd.choice(['POOL', 'FENCE', 'FENCED', 'POOLSIDE'])}{gap()}",
         lambda: f"{rnd.choice(['FRONT', 'REAR', 'FRONTS', 'REAR.'])}{gap()}{sample(0, 3)}{rnd.choice(['SETBACK', 'SET BACK', 'SET\nBACK', 'SETBACKS', 'SET  BACK'])}",
         lambda: f"{rnd.choice(['BUILDING', 'OVERALL'])}{gap()}HEIGHT{gap()}{num()}'"]
CORPUS += [rnd.choice(FORMS)() for _ in range(80_000)]
CORPUS += ["STAIR 3: 16 RISERS AT 7 1/2\", 15 TREADS AT 11\", ONE LANDING", "GUARDRAIL AT 42\" HIGH", "HANDRAIL 34\" - 38\" A.F.F",
           "POOL FENCE 5'-0\" HIGH MIN.", "FENCE AT POOL 4' - 6\"", "7 3/4\" MAX RISE, 10\" MIN TREAD", "MINIMUM TREAD OF 11\"",
           "14 RISERS\n13 TREADS", "14 RISERS 13 TREADS NO LANDINGS\n2 LANDINGS", "12RISERS11TREADS", "1 RISER 2 RISERS 3 TREADS 4 TREADS",
           "REAR YARD SETBACK", "FRONT SET\nBACK", "FRONT\nSETBACK", "OVERALL  HEIGHT", "1.2.3\" RISE", "5' 6 7\" HIGH", "@12\"", "AT12'-6\""]


def groups(m):
    return (m.span(), m.groupdict()) if m else None


def same(name: str, old, new, min_hits: int) -> None:
    differ = [t for t in CORPUS if old(t) != new(t)]
    hits = sum(1 for t in CORPUS if old(t))
    check(f"{name}: same result on {len(CORPUS):,} texts ({hits:,} with a match)", not differ and hits >= min_hits,
          [(t, old(t), new(t)) for t in differ[:2]] or hits)


same("heights", lambda t: [groups(m) for m in OLD["_HEIGHT"].finditer(t)], lambda t: [groups(m) for m in plan._HEIGHT.finditer(t)], 20_000)
same("riser height", lambda t: groups(OLD["_RISE"].search(t)), lambda t: groups(plan._RISE.search(t)), 500)
same("tread depth", lambda t: groups(OLD["_TREAD"].search(t)), lambda t: groups(plan._TREAD.search(t)), 1_000)
same("minimum tread", lambda t: groups(OLD["_MIN_TREAD"].search(t)), lambda t: groups(plan._MIN_TREAD.search(t)), 1_500)


def old_stair(t):
    m = OLD["_STAIR"].search(t)
    return (m.group("r"), m.group("t"), m.group("l")) if m else None


same("stair counts (risers, treads, landings)", old_stair, plan.stair_counts, 2_000)
pool = plan.ELEMENTS["pool fence"][0]
same("pool fence", lambda t: bool(OLD["pool fence"].search(t)), lambda t: bool(pool.search(t)), 3_000)
same("front/rear setback or building height", lambda t: bool(OLD["_SINGULAR_MEASURE"].search(t)),
     lambda t: bool(plan._SINGULAR_MEASURE.search(t)), 5_000)
same("scale cut from a title", lambda t: OLD["_SCALE_TAIL"].sub("", t), lambda t: sheet_layout._SCALE_TAIL.sub("", t), 0)
check("  (the scale pattern matched on thousands of those texts)", sum(1 for t in CORPUS if OLD["_SCALE_TAIL"].search(t)) > 3_000)
same("money figures and percentages in an answer", lambda t: [groups(m) for m in OLD["_FIGURE"].finditer(t)],
     lambda t: [groups(m) for m in calc._FIGURE.finditer(t)], 20_000)
same("blank-trimming of a model answer", lambda t: re.sub(r"[ \t]{2,}", " ", re.sub(r"[ \t]*\n[ \t]*", "\n", t)).strip(),
     task_base.strip_marker, 0)
BUDGET = [rnd.choice(["Audio", "Lighting  Control", "x", ""]) + rnd.choice(["", " ", "  \t", "\n", " \n "]) + rnd.choice(["Budget", "budget", "BUDGET", "budgets", "Budget ", ""])
          for _ in range(5_000)]
check("the trailing 'Budget' of a category label is cut as before (5,000 labels)",
      all(re.sub(r"\s+budget$", "", b, flags=re.I) == re.sub(r"(?<!\s)\s+budget$", "", b, flags=re.I) for b in BUDGET))
check("the unused all-numbers pattern is gone from the table parser", not hasattr(tables, "_ALL_NUMS"))

print("\n== time is proportional to the note ==")
# The reported inputs. On 032b324: 0.95-1.17 s at 8,000 digits and 15-19 s at 32,000 for the stair patterns, 3.1 s
# at 8,000 for heights; each four times slower per doubling.
DIGITS = {"stair counts": (lambda n: "STAIR 1 LANDINGS " + "1" * n + "!", plan.stair_counts),
          "riser height": (lambda n: "STAIR RISERS" + "1" * n + "!", plan._RISE.search),
          "tread depth": (lambda n: "STAIR TREADS" + "1" * n + "!", plan._TREAD.search),
          "minimum tread": (lambda n: "OF" + "1" * n + "!", plan._MIN_TREAD.search),
          "heights": (lambda n: "GUARDRAIL OF " + "1" * n + "!", plan.heights)}
for name, (make, fn) in DIGITS.items():
    t8, t32, t256 = (timed(lambda n=n: fn(make(n))) for n in (8_000, 32_000, 256_000))
    check(f"{name}, a run of digits: 8,000 in {t8 * 1000:.1f} ms, 32,000 in {t32 * 1000:.1f} ms, 256,000 in {t256 * 1000:.0f} ms",
          t8 < 0.05 and t32 < 0.2 and t256 < 1.5, (t8, t32, t256))
SHAPES = {"'1 RISER ' repeated, no treads": "1 RISER " * 8_000, "'1 RISER\\n' repeated, treads at the very end": "1 RISER\n" * 8_000 + "5 TREADS",
          "'POOL ' repeated, no fence": "POOL " * 12_000, "'FENCE POOL\\n' lines": "FENCE\nPOOL\n" * 6_000,
          "'REAR. ' repeated": "REAR. " * 10_000, "'1 1/' repeated": "1 1/" * 16_000, "'1\"' repeated": "1\" " * 20_000,
          "'RISERS AT' then 60,000 spaces": "RISERS AT" + " " * 60_000 + "x", "'12 ' then 60,000 tabs": "12" + "\t" * 60_000 + "x",
          "'HEIGHT' then 60,000 spaces": "HEIGHT" + " " * 60_000 + "x", "'1.' repeated": "1." * 30_000, "'1,000' chain": "1" + ",000" * 15_000 + "!"}
READERS = {"stair counts": plan.stair_counts, "riser height": plan._RISE.search, "tread depth": plan._TREAD.search,
           "minimum tread": plan._MIN_TREAD.search, "maximum rise": plan._MAX_RISE.search, "heights": plan.heights,
           "pool fence": pool.search, "singular measure": plan._SINGULAR_MEASURE.search,
           "figures in an answer": calc.figures_in, "blank-trimming": task_base.strip_marker}
for name, fn in READERS.items():
    worst, at = 0.0, ""
    for sname, text in SHAPES.items():
        dt = timed(lambda: fn(text))
        if dt > worst:
            worst, at = dt, sname
    check(f"{name}: {len(SHAPES)} hostile shapes of 40,000 to 64,000 characters, slowest {worst * 1000:.1f} ms", worst < 0.25, f"{worst:.3f}s on {at}")
dt = timed(lambda: task_base.strip_marker(" \t" * 100_000 + "x"))
check(f"blank-trimming, 200,000 blanks and no line break: {dt * 1000:.0f} ms (was quadratic: 0.7 s at 25,600)", dt < 0.5, dt)
dt = timed(lambda: calc.figures_in("1" * 200_000 + " and 12%"))
check(f"figures in an answer, 200,000 digits: {dt * 1000:.0f} ms (was quadratic: 0.44 s at 6,400)", dt < 0.5, dt)
page = "Low\nHigh\nAlpha" + " " * 100_000 + "x\n100\n900\nBravo Budget\n200\n800\nTotal:\n$300 $1,700\n"
t0 = time.perf_counter()
table = tables.parse_columnar_budget(page, source_doc="hostile.pdf")
dt = time.perf_counter() - t0
check(f"budget table with a 100,000-space label line: {dt * 1000:.0f} ms, the real row and total still read",
      dt < 1.0 and "Bravo" in [r.label for r in table.rows] and table.stated_total == Decimal("1700"), f"{dt:.2f}s {[r.label[:10] for r in table.rows]}")

print("\n== patterns left as they are, and the bound on what they are given ==")
# A number token: anchored at the token's start (.match), so one pass; and a token comes from a line of at most 400.
dt = timed(lambda: tables._NUM_TOKEN.match("9" * 500_000 + "a"))
check(f"number token, anchored match on 500,000 digits then a letter: {dt * 1000:.0f} ms", dt < 0.5, dt)
check("a line over the row cap gives the token pattern nothing", tables.split_trailing_numbers("1 " * 300) == ("1 " * 300, []))
# The scale cut and the dimension pattern only ever see a layout line: whitespace-collapsed, at most 400 characters
# (24 for a dimension). Proved on a real page carrying over-long lines.
doc = fitz.open()
pg = doc.new_page(width=2592, height=1728)
pg.insert_text((40, 60), "FLOOR PLAN " + "SCALE " * 400, fontsize=3)
pg.insert_text((40, 90), "1'" + " " * 30 + "- 6\"" + " 7" * 300, fontsize=3)
pg.insert_text((40, 120), "REAR YARD SETBACK", fontsize=6)
pg.insert_text((2400, 1650), "A-101", fontsize=40)
on_page = max(len(l["text"]) for l in sheet_layout.page_lines(pg))
given = {"title": [0], "dimension": [0]}
real_candidates, real_dimension = sheet_layout.title_candidates, sheet_layout._DIMENSION


class _Seen:
    """Stands in for the dimension pattern and records the longest text it was asked to match."""
    def match(self, text):
        given["dimension"].append(len(text))
        return real_dimension.match(text)


def _candidates(lines, *a, **k):
    given["title"].append(max((len(l["text"]) for l in lines), default=0))
    return real_candidates(lines, *a, **k)


sheet_layout.title_candidates, sheet_layout._DIMENSION = _candidates, _Seen()
try:
    layout = sheet_layout.read_sheet(pg)
finally:
    sheet_layout.title_candidates, sheet_layout._DIMENSION = real_candidates, real_dimension
check(f"a page with a {on_page:,}-character line: the title reading is given lines of at most {max(given['title'])} characters "
      f"(cap {sheet_layout.MAX_LINE_CHARS}), the dimension pattern at most {max(given['dimension'])} (cap 24)",
      on_page > 1_000 and layout["number"] and 0 < max(given["title"]) <= sheet_layout.MAX_LINE_CHARS
      and 0 < max(given["dimension"]) <= 24, (on_page, given, layout["number"]))
worst = max(timed(lambda t=t: sheet_layout._SCALE_TAIL.sub("", t)) for t in
            ["SCALE " * 66, " " * 394 + "SCALE", ("- " * 197) + "SCALE!", "x" + " " * 398 + "!", ("SCALE: " * 57)[:400]])
check(f"the scale cut on the worst 400-character lines: {worst * 1000:.2f} ms", worst < 0.02, worst)
dt = timed(lambda: sheet_layout._SCALE_TAIL.sub("", "PLAN" + " " * 100_000 + "x"))
check(f"the scale cut on 100,000 spaces: {dt * 1000:.0f} ms (was cubic: 0.5 s at 800)", dt < 0.5, dt)
worst = max(timed(lambda t=t: sheet_layout._DIMENSION.match(t)) for t in ["1'" + " " * 21 + "x", "1" * 24, "1'" + "\t" * 22, "12' - 6 1/2\""])
check(f"the dimension pattern on 24-character lines (the most it is given): {worst * 1e6:.0f} microseconds", worst < 0.002, worst)

print("\n== a sheet's notes are bounded, and say so ==")
rect = fitz.Rect(0, 0, 10, 10)
ordinary = [plan.Note(0, f"NOTE {i}: PROVIDE BLOCKING AT 42\" HIGH", rect) for i in range(1_290)]
kept, said = plan.bounded_notes(ordinary)
check("a sheet as dense as the densest real one (1,290 notes) is read whole, with nothing recorded", kept == ordinary and said == [])
many = [plan.Note(0, f"N{i}", rect) for i in range(plan.MAX_PAGE_NOTES + 500)]
kept, said = plan.bounded_notes(many)
check(f"over {plan.MAX_PAGE_NOTES:,} notes: the first {plan.MAX_PAGE_NOTES:,} are read and the limitation counts the rest",
      len(kept) == plan.MAX_PAGE_NOTES and len(said) == 1 and "the other 500 were not" in said[0], said)
kept, said = plan.bounded_notes([plan.Note(0, "x" * (plan.MAX_NOTE_CHARS + 1), rect), plan.Note(0, "STAIR 2", rect)])
check(f"a 'note' over {plan.MAX_NOTE_CHARS:,} characters is not read, and that is recorded", [n.text for n in kept] == ["STAIR 2"]
      and len(said) == 1 and "1 piece(s) of text" in said[0], said)
big = [plan.Note(0, "y" * 4_000, rect) for _ in range(150)]
kept, said = plan.bounded_notes(big)
check(f"over {plan.MAX_PAGE_NOTE_CHARS:,} characters of notes: reading stops there, recorded",
      len(kept) == plan.MAX_PAGE_NOTE_CHARS // 4_000 and len(said) == 1, (len(kept), said))
# The rules over the most a sheet can now hold, written to be as slow as possible for them.
worst_page = [plan.Note(0, f"STAIR {i}: 7\" RISE, 11\" TREAD, 16 RISERS 15 TREADS", rect) for i in range(4_000)]
worst_page += [plan.Note(0, f"STAIRS {i}: MAX. 7 3/4\" RISE, 10\" MIN TREAD", rect) for i in range(4_000)]
kept, said = plan.bounded_notes(worst_page)
examined: dict = {}
t0 = time.perf_counter()
found, limits = plan.rule_findings([kept], {0: "A-101"}, {0: rect}, examined=examined)
dt = time.perf_counter() - t0
check(f"every rule over a full sheet: 4,000 stair notes and 4,000 limits, every one compared with the other limits and none broken: {dt:.1f} s",
      len(kept) == 8_000 and dt < 30.0 and examined.get((0, "stair_limits")) == 8_000 and examined.get((0, "stair_counts")) == 4_000,
      (dt, len(found), {k: v for k, v in examined.items()}))
heights_page = [[plan.Note(p, f"GUARDRAIL AT {30 + i}\" HIGH", rect) for i in range(1_000)] for p in range(3)]
limits = []
t0 = time.perf_counter()
out = plan._conflicts(heights_page, {}, limits)
dt = time.perf_counter() - t0
check(f"3,000 notes giving one element 1,000 different heights: not compared pair by pair ({dt * 1000:.0f} ms), and recorded",
      out == [] and dt < 2.0 and len(limits) == 1 and "3000 notes in this set give a guardrail height" in limits[0], (dt, limits))
two = plan._conflicts([[plan.Note(0, "GUARDRAIL AT 42\" HIGH", rect)], [plan.Note(1, "GUARDRAIL AT 36\" HIGH", rect)]], {}, [])
check("an ordinary conflict between two sheets is still found", len(two) == 1 and "guardrail" in two[0].issue, two)

total = len(PASSED) + len(FAILED)
print(f"\n{'FAIL' if FAILED else 'PASS'}: test_review_pattern_bounds ({len(PASSED)}/{total} passed, {len(FAILED)} failed)")
sys.exit(1 if FAILED else 0)
