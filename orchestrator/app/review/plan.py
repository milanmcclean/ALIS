"""Plan review: read a drawing set, flag what might be wrong, and mark exactly where.

This is the highest-liability thing the system does, so it's built to say little and be right:
- Rules do most of the finding. Counts that don't add up, a stair that breaks a limit written on the same sheet, two
  notes giving one element different heights, a height outside the usual range, a superseded code named. Each points
  at the words it read.
- The vision model reads each sheet as well. What it raises is kept only when the words it quotes are on the sheet
  and a second, separate look at just those words agrees. Anything that names a code it can't show is dropped.
- The firm's own records are quoted beside a finding when they bear on it, word for word, for comparison only.
- Nothing is a ruling. It's a list for a person to check, and it doesn't check against building codes.
"""
from __future__ import annotations

import base64
import bisect
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

import fitz

from app.parser import sheet_layout

# ── reading notes off a sheet ────────────────────────────────────────────────
_NUMBERED = re.compile(r"^\d{1,3}\.\s")
_SHEET_ID = re.compile(r"^[A-Z]{1,3}[-. ]?\d{1,3}(?:\.\d{1,2})?[A-Z]?$")
_NUMBER_ONLY = re.compile(r"^\d{1,3}\.$")
MIN_WORDS_FOR_TEXT = 5  # fewer, and the sheet is a scan whose text comes from the upload's OCR, when there is some


@dataclass
class Note:
    page: int               # index into the review's pages
    text: str
    rect: fitz.Rect         # page coordinates, as text and annotations use them
    placed: bool = True     # False when only the sheet is known (a scan's OCR text)


# Bounds on the notes a sheet hands to the checks. A note is text from an uploaded file, and every check below
# reads every note, so neither a note's length nor the number of notes on a page may be whatever the file says.
# They are set far above real drawings (the densest sheet of a real 13-sheet set measured 1,290 notes, the longest
# note 108 characters, 10,598 characters of notes on one page). What is over a bound is left out of the checks and
# said in the sheet's limitations, so the sheet is reported as partly checked, never as checked in full.
MAX_NOTE_CHARS = 4_000          # a longer "note" is a run of text, not a note
MAX_PAGE_NOTES = 8_000          # notes read from one page
MAX_PAGE_NOTE_CHARS = 400_000   # characters of notes read from one page
MAX_CONFLICT_NOTES = 2_000      # notes across the set giving one element a height, compared with each other


def bounded_notes(notes: list["Note"]) -> tuple[list["Note"], list[str]]:
    """The notes the checks will read, and what was left out and why (empty when nothing was)."""
    limits = []
    fit = [n for n in notes if len(n.text) <= MAX_NOTE_CHARS]
    if len(fit) < len(notes):
        limits.append(f"{len(notes) - len(fit)} piece(s) of text on this sheet run past {MAX_NOTE_CHARS} characters, which "
                      "is not a note, and were not checked.")
    kept, chars = [], 0
    for note in fit:
        if len(kept) >= MAX_PAGE_NOTES or chars + len(note.text) > MAX_PAGE_NOTE_CHARS:
            limits.append(f"This sheet has {len(fit)} notes, more than is read from one sheet ({MAX_PAGE_NOTES} notes or "
                          f"{MAX_PAGE_NOTE_CHARS} characters). The first {len(kept)} were checked; the other "
                          f"{len(fit) - len(kept)} were not.")
            break
        kept.append(note)
        chars += len(note.text)
    return kept, limits


def _norm(text: str) -> str:
    text = text.upper().replace("“", '"').replace("”", '"').replace("’", "'").replace("''", '"')
    return re.sub(r"\s+", " ", text).strip()


def page_notes(page: fitz.Page, index: int) -> list[Note]:
    """Each note as one piece of text: a numbered note keeps the lines that wrap under it."""
    lines = []
    for block in page.get_text("dict")["blocks"]:
        if block.get("type") != 0:
            continue
        for line in block["lines"]:
            text = "".join(s["text"] for s in line["spans"]).strip()
            if text:
                rect = fitz.Rect(line["bbox"])
                lines.append((rect, rect * page.rotation_matrix, text))  # grouped as a reader sees the sheet
    lines.sort(key=lambda l: (round(l[1].y0, 1), l[1].x0))
    lines = _numbers_joined(lines)
    notes: list[list] = []  # [first shown rect, last shown rect, [page rects], [texts], numbered]
    for rect, shown, text in lines:
        height = max(shown.height, 1.0)
        joined = None
        if not _NUMBERED.match(text):
            for n in reversed(notes[-40:]):
                gap = shown.y0 - n[1].y1
                # only a numbered note wraps onto the lines under it; a stack of labels stays a stack
                if n[4] and len(n[3]) < 8 and -0.2 * height <= gap <= 0.9 * height and n[0].x0 - 2 <= shown.x0 <= n[0].x0 + 4 * height:
                    joined = n
                    break
        if joined:
            joined[1] = shown
            joined[2].append(rect)
            joined[3].append(text)
        else:
            notes.append([shown, shown, [rect], [text], bool(_NUMBERED.match(text))])
    out = []
    for _, _, rects, texts, _ in notes:
        union = fitz.Rect(rects[0])
        for r in rects[1:]:
            union |= r
        out.append(Note(index, " ".join(texts), union))
    return out


def _numbers_joined(lines: list) -> list:
    """A note's number is often its own piece of text beside the note. Put it back in front."""
    out, used = [], set()
    for i, (rect, shown, text) in enumerate(lines):
        if i in used:
            continue
        if _NUMBER_ONLY.match(text):
            h = max(shown.height, 1.0)
            j = next((j for j in range(i + 1, min(i + 12, len(lines))) if j not in used
                      and abs(lines[j][1].y0 - shown.y0) < 0.5 * h and 0 <= lines[j][1].x0 - shown.x1 < 4 * h), None)
            if j is not None:
                used.add(j)
                out.append((rect | lines[j][0], shown | lines[j][1], f"{text} {lines[j][2]}"))
                continue
        out.append((rect, shown, text))
    return out


def text_notes(text: str, index: int, page_rect: fitz.Rect) -> list[Note]:
    """A scan's OCR text, one note per line. Only the sheet is known, not the spot."""
    return [Note(index, line.strip(), fitz.Rect(page_rect), placed=False) for line in text.splitlines() if len(line.strip()) > 3]


def sheet_id(page: fitz.Page) -> tuple[Optional[str], Optional[fitz.Rect]]:
    """The sheet's number and where it is, read from the title block (app/parser/sheet_layout.py), or (None, None).

    It used to be the largest number-shaped text anywhere on the sheet. On a sheet whose title block has no text
    layer, that is a finish tag or a detail bubble, and the "sheet number" it gave was wrong."""
    number = sheet_layout.read_sheet(page)["number"]
    return (number["value"], fitz.Rect(number["bbox"])) if number else (None, None)


def _sid(token: str) -> str:
    return re.sub(r"[-.\s]", "", token.upper())


# ── one thing followed by another on the same line ───────────────────────────
def _first_pair(first: re.Pattern, second: re.Pattern, text: str) -> Optional[tuple]:
    """(a, b): the leftmost match of `first` that a match of `second` follows on the same line, and the first such
    `second`. It is what `first.*?second` finds, without that pattern's cost: there, every match of `first` rescans
    the rest of its line, which is quadratic in a line that repeats it. Here each pattern is run over the text
    once, each line is looked through once, and the lookup between them is a bisection. Neither pattern's matches
    may overlap one another (each starts with its own word or number)."""
    seconds = list(second.finditer(text))
    starts = [b.start() for b in seconds]
    dead = -1                                   # no `second` follows on its line anything ending at or before this
    for a in first.finditer(text):
        end = a.end()
        if end <= dead:
            continue
        line_end = text.find("\n", end)
        if line_end < 0:
            line_end = len(text)
        i = bisect.bisect_left(starts, end)
        if i < len(seconds) and starts[i] < line_end:
            return a, seconds[i]
        dead = line_end
    return None


class _InOrder:
    """`.search(text)` is truthy when, for one of the (first, second) pairs, a `first` is followed on its line by a
    `second`, or when `also` matches. Stands where a "first.*second" pattern stood; only ever asked yes or no."""

    def __init__(self, *pairs: tuple, also: Optional[re.Pattern] = None):
        self.pairs, self.also = pairs, also

    def search(self, text: str):
        for first, second in self.pairs:
            found = _first_pair(first, second, text)
            if found:
                return found
        return self.also.search(text) if self.also else None


# ── measures ─────────────────────────────────────────────────────────────────
# A pattern that begins with a number is never tried from the middle of a digit run, "(?<!\d)": from there it can
# only match what it would have matched from the run's start, and trying each digit in turn made a long run of
# digits cost time quadratic in its length. Note text is untrusted.
_NUM = r"\d+(?:\.\d+)?(?:\s+\d+/\d+)?"


def _value(text: str) -> float:
    parts = text.split()
    whole = float(parts[0])
    if len(parts) > 1:
        a, b = parts[1].split("/")
        whole += float(a) / float(b)
    return whole


_HEIGHT = re.compile(
    rf"(?:(?P<pre>\bAT|@|HEIGHT(?:\s+OF)?|MIN(?:IMUM|\.)?)\s*)?(?<!\d)"
    rf"(?:(?P<lo>{_NUM})\s*(?:-|TO|–)\s*(?P<hi>{_NUM})\s*\"|(?P<ft>\d+)\s*'\s*-?\s*(?:(?P<inch>{_NUM})\s*\")?|(?P<in>{_NUM})\s*\")"
    rf"(?P<post>\s*(?:MIN(?:IMUM|\.)?\s*)?(?:HIGH|HT\b|HEIGHT|ABOVE|A\.?F\.?F))?", re.I)


def heights(text: str) -> list[tuple[float, float]]:
    """Heights the note gives, in inches, as (low, high). Only a value said to be a height counts, so a 4" sphere doesn't."""
    out = []
    for m in _HEIGHT.finditer(text):
        if not (m.group("pre") or m.group("post")):
            continue
        if m.group("lo"):
            out.append((_value(m.group("lo")), _value(m.group("hi"))))
        elif m.group("ft"):
            v = float(m.group("ft")) * 12 + (_value(m.group("inch")) if m.group("inch") else 0.0)
            out.append((v, v))
        else:
            v = _value(m.group("in"))
            out.append((v, v))
    return out


def _say(v: tuple) -> str:
    def one(x):
        return f"{int(x // 12)}'-0\"" if x >= 24 and x % 12 == 0 else f'{x:g}"'
    return one(v[0]) if v[0] == v[1] else f"{one(v[0])} to {one(v[1])}"


ELEMENTS = {
    "guardrail": (re.compile(r"\bGUARD\s*RAIL", re.I), (36.0, 48.0), "about 42\""),
    "handrail": (re.compile(r"\bHAND\s*RAIL", re.I), (30.0, 42.0), "usually 34\" to 38\""),
    # POOL then FENCE, or FENCE then POOL, on one line: what r"\bPOOL\b.*\bFENCE|\bFENCE\b.*\bPOOL\b" matched.
    "pool fence": (_InOrder((re.compile(r"\bPOOL\b", re.I), re.compile(r"\bFENCE", re.I)),
                            (re.compile(r"\bFENCE\b", re.I), re.compile(r"\bPOOL\b", re.I))),
                   (48.0, 120.0), "at least 4'-0\", often 5'-0\""),
}

# ── findings ─────────────────────────────────────────────────────────────────


@dataclass
class Finding:
    page: int
    notes: list           # the note(s) it's about; the first is where it's marked
    issue: str
    basis: str            # "rule" or "vision, confirmed on a second look"
    element: Optional[str] = None
    records: list = field(default_factory=list)
    also: list = field(default_factory=list)  # other sources that raised the same thing
    checks: list = field(default_factory=list)  # the id(s) in CHECKS of what raised it

    @property
    def rect(self) -> fitz.Rect:
        return self.notes[0].rect

    @property
    def placed(self) -> bool:
        return self.notes[0].placed


# A stair's counts: "<n> RISERS ... <n> TREADS" on one line, then optionally "... <n> LANDINGS". It was one pattern,
# r"(?P<r>\d+)\s*RISERS?\b.*?(?P<t>\d+)\s*TREADS?\b(?:.*?\b(?P<l>\d+|ONE|TWO|THREE|FOUR|NO)\s+LANDINGS?\b)?";
# stair_counts() below reads the same thing from its three parts.
_RISERS = re.compile(r"(?<!\d)(?P<r>\d+)\s*RISERS?\b", re.I)
_TREADS = re.compile(r"(?<!\d)(?P<t>\d+)\s*TREADS?\b", re.I)
_LANDINGS = re.compile(r"\b(?P<l>\d+|ONE|TWO|THREE|FOUR|NO)\s+LANDINGS?\b", re.I)
_WORDS = {"NO": 0, "ONE": 1, "TWO": 2, "THREE": 3, "FOUR": 4}
_RISE = re.compile(rf"(?:RISERS?\s*(?:AT|@)\s*(?:(?:\+/-|±)\s*)?(?P<a>{_NUM})\s*\"|(?<!\d)(?P<b>{_NUM})\s*\"\s*RISE\b)", re.I)
_TREAD = re.compile(rf"(?:TREADS?\s*(?:AT|@)\s*(?P<a>{_NUM})\s*\"|(?<!\d)(?P<b>{_NUM})\s*\"\s*TREAD\b)", re.I)
_MAX_RISE = re.compile(rf"(?:NOT\s+(?:TO\s+)?EXCEED|MAX(?:IMUM|\.)?)\s*(?P<v>{_NUM})\s*\"\s*(?:RISE|RISER)", re.I)
_MIN_TREAD = re.compile(rf"(?<!\d)(?P<v>{_NUM})\s*\"\s*MIN(?:IMUM|\.)?\s*TREAD|MIN(?:IMUM|\.)?\s*TREAD\s*(?:OF\s*)?(?P<w>{_NUM})\s*\"", re.I)
_SUPERSEDED = [
    (re.compile(r"\bU\.?\s?B\.?\s?C\b|UNIFORM BUILDING CODE", re.I),
     "It names the Uniform Building Code, which the International Building Code replaced in 2000 (and the CBC in "
     "California). Check that the citation is current."),
    (re.compile(r"\bI\s?\.\s?C\s?\.\s?B\s?\.\s?O\b|\bICBO\b", re.I),
     "It names ICBO, which merged into the International Code Council in 2003. Check that the evaluation report it "
     "points to is still current."),
]
_REFS = [re.compile(p, re.I) for p in (
    r"\b(?:SEE|ON|REFER TO)\s+SHEET\s+(?P<s>[A-Z]{1,3}[-.]?\d{1,3}(?:\.\d{1,2})?)\b",
    r"\bDETAIL\s*#?\s*\d+\s*(?:ON|/)\s*(?:SHEET\s+)?(?P<s>[A-Z]{1,3}[-.]?\d{1,3}(?:\.\d{1,2})?)\b",
    r"\b\d{1,2}\s*/\s*(?P<s>[A-Z]{1,2}-?\d{2,3}(?:\.\d{1,2})?)\b",
)]


def stair_counts(text: str) -> Optional[tuple]:
    """(risers, treads, landings or None) as written, from the first riser count that a tread count follows on its
    line; the landings are the first given after the treads on that line. None when there is no such pair."""
    pair = _first_pair(_RISERS, _TREADS, text)
    if not pair:
        return None
    risers, treads = pair
    landings = _LANDINGS.search(text, treads.end())
    if landings and "\n" in text[treads.end():landings.start()]:
        landings = None
    return risers.group("r"), treads.group("t"), landings.group("l") if landings else None


def _stair(note: Note, counts: Optional[tuple] = None) -> Optional[str]:
    counts = counts or stair_counts(note.text)
    if not counts:
        return None
    risers, treads = int(counts[0]), int(counts[1])
    landings = _WORDS.get((counts[2] or "NO").upper(), None)
    if landings is None:
        landings = int(counts[2])
    expected = risers - (landings + 1)
    if treads in (expected, expected + landings) or risers <= 1:
        return None
    flights = f"{landings + 1} flights" if landings else "one flight"
    return (f"The counts don't add up: {risers} risers in {flights} gives {expected} treads, and the note says {treads}.")


def _first(m) -> Optional[float]:
    if not m:
        return None
    v = next((g for g in m.groupdict().values() if g), None)
    return _value(v) if v else None


# Every check the review runs: (id, basis, scope, what it is). "sheet" checks look at one sheet alone; "set" checks
# compare a sheet against the rest. The coverage record reports each of these for each sheet.
CHECKS = [
    ("stair_counts", "rule", "sheet", "Stair notes: risers, treads and landings add up"),
    ("stair_limits", "rule", "sheet", "Stair notes: rise and tread against a limit written on the same sheet, and the usual range"),
    ("element_heights", "rule", "sheet", "Guardrail, handrail and pool-fence heights within the usual range"),
    ("superseded_codes", "rule", "sheet", "Notes naming a superseded code body (UBC, ICBO)"),
    ("element_height_conflicts", "rule", "set", "One element given different heights in different notes"),
    ("sheet_references", "rule", "set", "References to sheets that aren't in the set or its sheet index"),
    ("sheet_numbers", "rule", "set", "Sheet numbers: one used twice in the set"),
    ("level_elevations", "rule", "set", "A named floor level given different finished-floor elevations"),
    ("labelled_measures", "rule", "set", "A front or rear setback, or the building height, labelled with different values on different sheets"),
    ("stated_totals", "rule", "set", "A stated total given different values on different sheets"),
    ("vision_read", "vision", "sheet", "The vision model's read of the sheet, each suggestion kept only if a second look confirms it"),
]
# What no check here does. Said in every result, so nothing found is never read as everything checked.
NOT_CHECKED = [
    "Building codes, zoning rules and accessibility standards.",
    "Dimensions measured off the linework, and whether strings of dimensions add up.",
    "Whether a detail or section a note points to exists on the sheet it names (only the sheet itself is checked).",
    "Schedules read as tables (doors, windows, finishes), and counts of drawn items against them.",
    "Revision clouds, revision dates, and whether sheets are at matching revisions.",
    "Earthwork quantities between sheets: sheets can measure different scopes, so differing cut and fill totals are not compared.",
    "Coordination between disciplines beyond the checks listed.",
    "Anything drawn but not written as text, except what the vision read happens to raise.",
]


def _count(examined: Optional[dict], page: int, check: str, n: int = 1) -> None:
    if examined is not None and n:
        examined[(page, check)] = examined.get((page, check), 0) + n


def rule_findings(pages: list[list[Note]], ids: dict, rects: Optional[dict] = None, *, measures: Optional[dict] = None,
                  page_rects: Optional[dict] = None, examined: Optional[dict] = None) -> tuple[list[Finding], list[str]]:
    """Every rule, over every sheet. Returns the findings and what couldn't be checked.

    `examined`, when given, is filled with {(sheet index, check id): how many notes or values that check had to
    work on there}, so a check that ran over nothing is told apart from a check that examined something."""
    found: list[Finding] = []
    limits: list[str] = []
    for notes in pages:
        # Each note is read once for what it is; nothing below re-reads one note for every other note on the sheet.
        caps = [(n, _first(_MAX_RISE.search(n.text)), _first(_MIN_TREAD.search(n.text))) for n in notes]
        caps = [(n, r, t, re.search(r"\b(EXTERIOR|INTERIOR)\b", n.text, re.I)) for n, r, t in caps if r is not None or t is not None]
        caps = [(n, r, t, scope.group(1)[:3] if scope else None) for n, r, t, scope in caps]
        for note in notes:
            issues, checks = [], []
            is_stair = bool(re.search(r"\bSTAIR", note.text, re.I))
            counts = stair_counts(note.text) if is_stair else None
            if counts:
                _count(examined, note.page, "stair_counts")
            stair = _stair(note, counts) if counts else None
            if stair:
                issues.append(stair)
                checks.append("stair_counts")
            rise, tread = (_first(_RISE.search(note.text)), _first(_TREAD.search(note.text))) if is_stair else (None, None)
            if rise is not None or tread is not None:
                _count(examined, note.page, "stair_limits")
            second = None
            scoped: dict = {}  # whether this note names the scope ("EXT", "INT") a limit is written for
            for cap, max_rise, min_tread, scope in (caps if rise is not None or tread is not None else ()):
                if cap is note:
                    continue
                if scope:
                    if scope not in scoped:
                        scoped[scope] = bool(re.search(rf"\b{scope}", note.text, re.I))
                    if not scoped[scope]:
                        continue
                broken = []
                if rise is not None and max_rise is not None and rise > max_rise:
                    broken.append(f'a {rise:g}" rise, over the {max_rise:g}" limit')
                if tread is not None and min_tread is not None and tread < min_tread:
                    broken.append(f'a {tread:g}" tread, under the {min_tread:g}" minimum')
                if broken:
                    issues.append(f"It gives {' and '.join(broken)} that another note on this sheet sets.")
                    checks.append("stair_limits")
                    second = cap
                    break
            if rise is not None and not 4.0 <= rise <= 8.25 and not second:
                issues.append(f'A {rise:g}" riser is outside the usual range (about 4" to 7 3/4").')
                checks.append("stair_limits")
            if tread is not None and not 9.0 <= tread <= 18.0 and not second:
                issues.append(f'A {tread:g}" tread is outside the usual range (about 10" to 14").')
                checks.append("stair_limits")
            element = None
            for name, (pattern, (low, high), usual) in ELEMENTS.items():
                if pattern.search(note.text):
                    element = name
                    hs = heights(note.text)
                    if hs:
                        _count(examined, note.page, "element_heights")
                    if hs and (hs[0][0] < low or hs[0][1] > high):
                        issues.append(f"{_say(hs[0])} is outside the usual range for a {name} ({usual}).")
                        checks.append("element_heights")
                    break
            for pattern, why in _SUPERSEDED:
                if pattern.search(note.text):
                    issues.append(why)
                    checks.append("superseded_codes")
                    _count(examined, note.page, "superseded_codes")
            if issues:
                found.append(Finding(note.page, [note] + ([second] if second else []), " ".join(issues), "rule", element,
                                     checks=list(dict.fromkeys(checks))))
    found += _conflicts(pages, examined, limits)
    more, missing = _references(pages, ids, examined)
    found += more
    limits += missing
    found += _duplicate_sheets(ids, rects or {})
    limits += _unnumbered_sheets(pages, ids, examined)
    found += _level_conflicts(pages, examined)
    found += _total_conflicts(pages, examined)
    found += _measure_conflicts(measures or {}, examined)
    return _merged(found), limits


def _merged(found: list[Finding]) -> list[Finding]:
    """Two rules about the same note are one finding, so it's boxed once."""
    out: dict = {}
    for f in found:
        key = (f.page, id(f.notes[0]))
        if key not in out:
            out[key] = f
            continue
        kept = out[key]
        kept.issue = f"{kept.issue} {f.issue}"
        kept.notes += [n for n in f.notes[1:] if n not in kept.notes]
        kept.element = kept.element or f.element
        kept.checks += [c for c in f.checks if c not in kept.checks]
    return list(out.values())


def _conflicts(pages: list[list[Note]], examined: Optional[dict] = None, limits: Optional[list] = None) -> list[Finding]:
    """Notes anywhere in the set that give one element different heights. Each such note is compared with the
    groups before it, so at most MAX_CONFLICT_NOTES of them are compared for one element; past that the element is
    not compared across the set at all, and `limits` says so."""
    out = []
    for name, (pattern, _, _) in ELEMENTS.items():
        said = [(n, hs[0]) for notes in pages for n in notes if pattern.search(n.text) for hs in [heights(n.text)] if hs]
        if len(said) > MAX_CONFLICT_NOTES:
            if limits is not None:
                limits.append(f"{len(said)} notes in this set give a {name} height, more than the {MAX_CONFLICT_NOTES} that "
                              "are compared with each other, so they were not checked against one another.")
            continue
        for n, _v in said:
            _count(examined, n.page, "element_height_conflicts")
        groups: list[list] = []
        for note, v in said:
            g = next((g for g in groups if not (v[1] < g[0][1][0] or v[0] > g[0][1][1])), None)
            (g.append((note, v)) if g else groups.append([(note, v)]))
        if len(groups) < 2:
            continue
        groups.sort(key=len, reverse=True)
        main_note, main_v = groups[0][0]
        for g in groups[1:]:
            for note, v in g:
                out.append(Finding(note.page, [note, main_note],
                                   f"This gives the {name} as {_say(v)}, and another note gives {_say(main_v)}. Check which is right.",
                                   "rule", name, checks=["element_height_conflicts"]))
    return out


def _references(pages: list[list[Note]], ids: dict, examined: Optional[dict] = None) -> tuple[list[Finding], list[str]]:
    present = {_sid(s) for s in ids.values() if s}
    index = set()
    for i, notes in enumerate(pages):
        if any(re.search(r"\b(SHEET|DRAWING)\s+(INDEX|LIST)\b|\bINDEX OF (SHEETS|DRAWINGS)\b", n.text, re.I) for n in notes):
            for n in notes:
                for token in re.findall(r"\b[A-Z]{1,3}[-.]?\d{1,3}(?:\.\d{1,2})?\b", n.text.upper()):
                    if _SHEET_ID.match(token):
                        index.add(_sid(token))
    found, elsewhere = [], set()
    for notes in pages:
        for note in notes:
            for pattern in _REFS:
                for m in pattern.finditer(note.text):
                    ref = _sid(m.group("s"))
                    _count(examined, note.page, "sheet_references")
                    if ref in present:
                        continue
                    if index and ref not in index:
                        found.append(Finding(note.page, [note], f"It refers to sheet {m.group('s').upper()}, which isn't in this "
                                                                "set or in its sheet index.", "rule", checks=["sheet_references"]))
                    else:
                        elsewhere.add(m.group("s").upper())
    limits = [f"Notes refer to sheets that aren't in this upload, so those references weren't checked: "
              f"{', '.join(sorted(elsewhere))}."] if elsewhere else []
    return found, limits


def _duplicate_sheets(ids: dict, rects: dict) -> list[Finding]:
    seen, out = {}, []
    for i in sorted(ids):
        sid, rect = ids[i], rects.get(i)
        if not sid:
            continue
        if _sid(sid) in seen and rect is not None:
            out.append(Finding(i, [Note(i, sid, rect)], f"Sheet number {sid} is also used on an earlier page.", "rule",
                               checks=["sheet_numbers"]))
        seen.setdefault(_sid(sid), i)
    return out


def _unnumbered_sheets(pages: list[list[Note]], ids: dict, examined: Optional[dict] = None) -> list[str]:
    """Sheets with a text layer and no readable sheet number, in a set where most sheets have one: said as a limit.

    Not a finding. A number that can't be read is as often lettering with no text layer as a sheet left
    unnumbered, and this can't tell which, so it says what it saw and leaves the judgement to a person. Nothing is
    said for a scan (its OCR may have missed the number), or for a set that isn't numbered at all, which is what a
    written document looks like."""
    readable = [i for i, notes in enumerate(pages) if notes and all(n.placed for n in notes)]
    numbered = [i for i in readable if ids.get(i)]
    for i in numbered:
        _count(examined, i, "sheet_numbers")
    missing = [i for i in readable if not ids.get(i)]
    if not missing or len(numbered) < 2 or len(numbered) * 2 < len(readable):
        return []
    return [f"No sheet number could be read on {len(missing)} sheet(s) (position {', '.join(str(i + 1) for i in missing[:20])} "
            f"in the set), and {len(numbered)} others have one. Either the sheet isn't numbered or its number has no "
            "text to read; check it by eye. Its references and duplicates weren't checked."]


# ── the same thing said twice, differently ───────────────────────────────────
_LEVEL = re.compile(r"\b((?:LOWER|MAIN|UPPER|BASEMENT|GROUND|FIRST|SECOND|THIRD|FOURTH|ROOF|MEZZANINE|GARAGE|\d(?:ST|ND|RD|TH))"
                    r"\s+(?:LEVEL|FLOOR))\b", re.I)
_FINISHED_FLOOR = re.compile(r"\bF\.?\s?F\.?(?:\s?E\.?)?(?![A-Z])|\bFIN(?:ISH(?:ED)?)?\.?\s+FL(?:OO)?R\b", re.I)
# The lookahead keeps feet-and-inches ("12' - 6") from being read as an elevation. Its optional dash carries its
# own trailing whitespace, "(?:-\s*)?", so a long run of spaces after the foot mark is crossed once; written as
# "\s*-?\s*" the run was split between the two in every possible way (note text is untrusted and not length-capped).
_ELEVATION = re.compile(r"(?<![\d.'\-/])\+?(\d{1,4}(?:\.\d{1,2})?)\s*'(?!\s*(?:-\s*)?\d)")
_TOTAL = re.compile(r"\b(?P<label>TOTAL\s+[A-Z][A-Z0-9 /&\-]{2,40}?)\s*[:=]\s*(?P<v>\d[\d,]*(?:\.\d+)?)(?![\d'\"/])\s*"
                    r"(?P<u>S\.?F\.?|SQ\.?\s?FT\.?|SQUARE\s+FEET|SPACES|STALLS|UNITS|EA\.?)?(?![A-Z])", re.I)
_EARTHWORK = re.compile(r"\b(?:CUT|FILL|EARTHWORK|EXPORT|IMPORT|GRADING|EXCAVATION)\b", re.I)
# FRONT or REAR and then SETBACK on one line, or a building/overall height: what
# r"\b(?:FRONT|REAR)\b.*\bSET\s?BACK\b|\b(?:BUILDING|OVERALL)\s+HEIGHT\b" matched.
_SINGULAR_MEASURE = _InOrder((re.compile(r"\b(?:FRONT|REAR)\b", re.I), re.compile(r"\bSET\s?BACK\b", re.I)),
                             also=re.compile(r"\b(?:BUILDING|OVERALL)\s+HEIGHT\b", re.I))
_FEET_INCHES = re.compile(rf"^(\d+)\s*'(?:\s*(?:-\s*)?({_NUM})\s*\")?$")


def _differing(said: dict, what, check: str) -> list[Finding]:
    """`said` is {key: [(note, value, shown), ...]}. Where one key has more than one value, the notes holding the
    less common value are raised, each pointing at a note holding the usual one. Both sides are quoted, or nothing is."""
    out = []
    for key, entries in said.items():
        groups: dict = {}
        for note, value, shown in entries:
            groups.setdefault(value, []).append((note, shown))
        if len(groups) < 2:
            continue
        ordered = sorted(groups.items(), key=lambda g: len(g[1]), reverse=True)
        main_value, main = ordered[0]
        main_note, main_shown = main[0]
        for value, members in ordered[1:]:
            for note, shown in members:
                out.append(Finding(note.page, [note, main_note], what(key, shown, main_shown), "rule", checks=[check]))
    return out


def _level_conflicts(pages: list[list[Note]], examined: Optional[dict] = None) -> list[Finding]:
    """One named level given two finished-floor elevations ("LOWER LEVEL: 456.00' F.F." here, 457.00' there).

    Only a note that names exactly one level, says it is a finished floor, and gives exactly one elevation counts.
    A bare "456.00' F.F." spot elevation names no level, so it is never compared: slabs step and slope."""
    said: dict = {}
    for notes in pages:
        for note in notes:
            names = {re.sub(r"\s+", " ", m.upper()) for m in _LEVEL.findall(note.text)}
            values = _ELEVATION.findall(note.text)
            if len(names) != 1 or len(values) != 1 or not _FINISHED_FLOOR.search(note.text):
                continue
            _count(examined, note.page, "level_elevations")
            said.setdefault(names.pop(), []).append((note, round(float(values[0]), 2), f"{float(values[0]):.2f}'"))
    return _differing(said, lambda name, v, main: f"This gives the {name.lower()} finished floor as {v}, and another note "
                                                  f"gives {main}. Check which is right.", "level_elevations")


def _total_conflicts(pages: list[list[Note]], examined: Optional[dict] = None) -> list[Finding]:
    """One stated total given two values on two sheets ("TOTAL FLOOR AREA: 4,250 SF" and "TOTAL FLOOR AREA: 4,520 SF").

    The label has to start with TOTAL and match word for word, with the same unit. A sheet that itself gives the
    label two values is left out, and so are earthwork totals, which different sheets measure over different scopes."""
    per_sheet: dict = {}
    for notes in pages:
        for note in notes:
            for m in _TOTAL.finditer(note.text):
                if _EARTHWORK.search(m.group("label")):
                    continue
                _count(examined, note.page, "stated_totals")
                unit = re.sub(r"[^A-Z]", "", (m.group("u") or "").upper()).replace("SQUAREFEET", "SF").replace("SQFT", "SF")
                key = (re.sub(r"\s+", " ", m.group("label").upper()), unit)
                value = float(m.group("v").replace(",", ""))
                per_sheet.setdefault(key, {}).setdefault(note.page, []).append(
                    (note, value, m.group("v") + (f" {unit}" if unit else "")))
    said = {key: [entries[0] for entries in sheets.values()] for key, sheets in per_sheet.items()
            if len(sheets) > 1 and all(len({e[1] for e in entries}) == 1 for entries in sheets.values())}
    return _differing(said, lambda key, v, main: f"This gives the {key[0].lower()} as {v}, and another sheet gives {main}. "
                                                 "Check which is right.", "stated_totals")


def _measure_conflicts(measures: dict, examined: Optional[dict] = None) -> list[Finding]:
    """A front or rear setback, or the building height, labelled with one value on one sheet and another elsewhere.

    `measures` is {sheet index: sheet_layout.labelled_measures(...)}: each value sits on its label's line or is the
    dimension placed against it. Side setbacks are left out (a lot has two, and they can differ), and so is any
    label a sheet itself gives two values."""
    per_sheet: dict = {}
    for page, found in measures.items():
        for m in found:
            if not _SINGULAR_MEASURE.search(m["label"]):
                continue
            feet = _FEET_INCHES.match(m["value"].strip())
            if not feet:
                continue
            _count(examined, page, "labelled_measures")
            inches = float(feet.group(1)) * 12 + (_value(feet.group(2)) if feet.group(2) else 0.0)
            key = re.sub(r"[^A-Z ]", "", re.sub(r"\s+", " ", m["label"].upper())).strip()
            note = Note(page, f"{m['label']} {m['value']}", fitz.Rect(m["bbox"]))
            per_sheet.setdefault(key, {}).setdefault(page, []).append((note, inches, m["value"]))
    said = {key: [entries[0] for entries in sheets.values()] for key, sheets in per_sheet.items()
            if len(sheets) > 1 and all(len({e[1] for e in entries}) == 1 for entries in sheets.values())}
    return _differing(said, lambda key, v, main: f"This sheet labels the {key.lower()} as {v}, and another sheet labels it "
                                                 f"{main}. Check which is right.", "labelled_measures")


# ── the vision read ──────────────────────────────────────────────────────────
_ASK_SHEET = """You are checking one sheet of an architectural drawing set for possible errors a reviewer should look at. You assist; you never certify.
Report only a problem you can point at on this sheet: two notes or dimensions that contradict each other, a note that refers to something not shown, a label left blank, or an obvious typo in a dimension or note.
For each problem give the exact words from the sheet in "quote", copied character for character from the sheet's text below; if it conflicts with another note, put that note's exact words in "second_quote".
Do not report general advice, things that merely should be checked, or code requirements. Do not cite any code.
Return ONLY JSON: {"problems":[{"quote":"...","second_quote":null,"problem":"one sentence"}]}. If you find nothing, return {"problems":[]}. Finding nothing is a good answer.

The sheet's text:
"""
_ASK_CONFIRM = """These are notes cropped from one architectural drawing sheet. Someone claims there is a problem with them:
"{claim}"
Using only what these notes say, is the claim correct? If you're not sure, or it depends on things not shown, answer false.
Return ONLY JSON: {{"correct": true or false, "why": "one sentence"}}"""
_CODE_NAMED = re.compile(r"\b(?:IBC|CBC|CRC|IRC|UBC|ADA|NFPA|ASCE|TITLE\s*24|SECTION\s*\d|§)", re.I)


def _png(page: fitz.Page, long_edge: int, clip: Optional[fitz.Rect] = None) -> bytes:
    """A render of the sheet as it's shown. A crop is given in page coordinates, and rendering wants it as shown."""
    if clip is not None:
        clip = fitz.Rect(clip * page.rotation_matrix)
        clip.normalize()
    area = clip or page.rect
    zoom = min(6.0, long_edge / max(area.width, area.height, 1.0))
    return page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), clip=clip, alpha=False).tobytes("png")


def _image(png: bytes) -> dict:
    return {"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(png).decode()}}


def _json(text: str) -> dict:
    text = re.sub(r"^```(?:json)?|```$", "", (text or "").strip(), flags=re.M).strip()
    start, end = text.find("{"), text.rfind("}")
    return json.loads(text[start:end + 1]) if start >= 0 and end > start else {}


def locate(quote: str, notes: list[Note]) -> Optional[Note]:
    """The note a quote is from: it has to be on the sheet, nearly word for word."""
    q = _norm(quote or "").strip(" .\"")
    if len(q) < 8:
        return None
    words = set(re.findall(r"[A-Z0-9/\"'.-]+", q))
    best, score = None, 0.0
    for n in notes:
        t = _norm(n.text)
        if q in t or (len(t) >= 15 and t in q):
            return n
        have = set(re.findall(r"[A-Z0-9/\"'.-]+", t))
        s = len(words & have) / max(len(words), 1)
        if s > score:
            best, score = n, s
    return best if score >= 0.9 and len(words) >= 4 else None


_DROP_REASONS = {
    "not_on_sheet": "The words it quoted could not be found on the sheet, so there was nothing to point at.",
    "named_a_code": "It cited a code that the quoted words don't name. The review does not check against codes.",
    "not_confirmed": "A second, separate look at only the quoted notes did not agree that the claim is correct.",
}


def vision_findings(page: fitz.Page, notes: list[Note], ask: Callable[[list, int], str],
                    rejected: Optional[list] = None) -> tuple[list[Finding], dict]:
    """What the vision model raises on a sheet, kept only when it's on the sheet and a second look agrees.

    `rejected`, when given, receives one record per suggestion that was NOT kept: the model's claim and quotes as
    it gave them, why it was dropped, the second look's own reason when there was one, and the note it pointed at
    when that was found. These are diagnostics for a reviewer. They are not findings and nothing promotes them."""
    tally = {"raised": 0, "not_on_sheet": 0, "named_a_code": 0, "not_confirmed": 0}
    sheet_text = "\n".join(n.text for n in notes)[:14000]
    raised = _json(ask([{"type": "text", "text": _ASK_SHEET + sheet_text}, _image(_png(page, 2000))], 1500)).get("problems") or []
    kept = []

    def drop(reason: str, p: dict, claim: str, note: Optional[Note] = None, why: Optional[str] = None) -> None:
        tally[reason] += 1
        if rejected is not None:
            rejected.append({"claim": claim[:600], "quote": str(p.get("quote") or "")[:400] or None,
                             "second_quote": str(p.get("second_quote") or "")[:400] or None, "reason": reason,
                             "reason_text": _DROP_REASONS[reason], "verifier_note": (why or "")[:400] or None,
                             "rect": fitz.Rect(note.rect) if note is not None and note.placed else None})

    for p in raised[:12]:
        if not isinstance(p, dict) or not str(p.get("problem") or "").strip():
            continue
        tally["raised"] += 1
        claim = str(p["problem"]).strip()
        first, second = locate(str(p.get("quote") or ""), notes), None
        if p.get("second_quote"):
            second = locate(str(p["second_quote"]), notes)
            if second is None:
                first = None
        if first is None:
            drop("not_on_sheet", p, claim)
            continue
        quoted = first.text + " " + (second.text if second else "")
        if any(m.group(0).upper() not in quoted.upper() for m in _CODE_NAMED.finditer(claim)):
            drop("named_a_code", p, claim, first)
            continue
        crops = [_image(_png(page, 1400, fitz.Rect(n.rect) + (-18, -18, 18, 18))) for n in ([first, second] if second and second is not first else [first])]
        verdict = _json(ask([{"type": "text", "text": _ASK_CONFIRM.format(claim=claim.replace('"', "'"))}] + crops, 300))
        if verdict.get("correct") is not True:
            drop("not_confirmed", p, claim, first, str(verdict.get("why") or "") or "The second look gave no usable answer.")
            continue
        kept.append(Finding(first.page, [first] + ([second] if second and second is not first else []), claim,
                            "vision, confirmed on a second look", checks=["vision_read"]))
    return kept, tally


# ── the firm's records, for comparison ───────────────────────────────────────
def records_for(finding: Finding, retriever, exclude: set) -> list[dict]:
    """A line from the firm's own documents about the same element, word for word, for comparison. Never a requirement."""
    if retriever is None or not finding.element:
        return []
    pattern = ELEMENTS[finding.element][0]
    try:
        passages = retriever.search(f"{finding.element} height", k=8)
    except Exception:  # noqa: BLE001 — a comparison is optional
        return []
    for p in passages:
        prov = p.value.provenance
        if (prov.source_scope or "curated") != "curated" or (prov.source_filename or "") in exclude:
            continue
        for line in re.split(r"(?<=[.;])\s+|\n", str(p.value.value)):
            if pattern.search(line) and heights(line):
                return [{"filename": prov.source_filename, "page": prov.source_page, "quote": line.strip()[:300]}]
    return []


# ── the review ───────────────────────────────────────────────────────────────
@dataclass
class Sheet:
    file: str
    path: Path
    page: int              # 0-based in its file
    ocr_text: str = ""     # from the upload's read, for a scan
    indexed: Optional[bool] = None  # whether the upload's read made this page searchable, when that is known


_CATEGORY = {"A": "architectural", "S": "structural", "M": "mechanical", "E": "electrical", "P": "plumbing", "C": "civil",
             "L": "landscape", "V": "survey", "T": "title", "D": "detail", "G": "general", "I": "interiors"}


def _coverage(sheets: list[Sheet], pages: list, kinds: list, ids: dict, titles: dict, examined: dict, findings: list,
              vision: dict, layout_limits: Optional[dict] = None) -> list[dict]:
    """What the review did with each sheet: one record per sheet, one line per check.

    Three states are kept apart. Indexed: the upload's read made the page searchable (known only to the caller).
    Examined: the review had the sheet's text in front of it. Checked: every check ran to completion on it. A check
    that ran over a sheet with nothing of its kind on it says so, rather than counting as a check that passed."""
    out = []
    for i, s in enumerate(sheets):
        notes = pages[i]
        has_text = bool(notes)
        mine = [f for f in findings if f.page == i]
        checks = []
        for check, basis, scope, label in CHECKS:
            hits = sum(1 for f in mine if check in f.checks)
            if check == "vision_read":
                state = vision.get(i) or {"status": "skipped", "reason": "The vision model wasn't available for this review."}
                checks.append({"check": check, "label": label, "basis": basis, "scope": scope, "status": state["status"],
                               "examined": 1 if state["status"] == "completed" else 0, "findings": hits,
                               "reason": state.get("reason")})
                continue
            n = examined.get((i, check), 0)
            if not has_text:
                status, reason = "skipped", "No text could be read on this sheet, so there was nothing for the rules to read."
            elif n:
                status, reason = "completed", None
            else:
                status, reason = "nothing_to_check", "Nothing on this sheet is the kind of note or value this check examines."
            checks.append({"check": check, "label": label, "basis": basis, "scope": scope, "status": status, "examined": n,
                           "findings": hits, "reason": reason})
        counts = {k: sum(1 for c in checks if c["status"] == k) for k in ("completed", "nothing_to_check", "skipped", "failed")}
        limitations = []
        if not has_text:
            limitations.append("No text could be read on this sheet. If it is a scan, its OCR text wasn't available.")
        elif kinds[i] == "scan":
            limitations.append("This sheet is a scan. The checks ran on its OCR text, so nothing found here can be marked at a spot.")
        limitations += (layout_limits or {}).get(i) or []
        if ids.get(i) is None:
            limitations.append("The sheet's own number couldn't be read, so it is referred to by its page.")
        for c in checks:
            if c["status"] in ("skipped", "failed") and c["check"] == "vision_read":
                limitations.append(c["reason"])
        # A sheet whose layout wasn't read was not fully checked: the checks that depend on it had nothing to see.
        ran_all = has_text and not counts["skipped"] and not counts["failed"] and not (layout_limits or {}).get(i)
        result = ("findings" if mine else "not_examined" if not has_text else "no_findings" if ran_all else "partly_checked")
        sid = ids.get(i)
        out.append({
            "sheet_index": i, "file": s.file, "page": s.page + 1, "sheet": sid, "sheet_title": titles.get(i),
            "category": _CATEGORY.get(sid[:1].upper(), "other") if sid else "unknown",
            "extraction_method": "none" if not has_text else "ocr_text" if kinds[i] == "scan" else "text_layer",
            "indexed": s.indexed, "examined": has_text, "checked": ran_all, "notes_read": len(notes), "checks": checks,
            "checks_attempted": counts["completed"] + counts["nothing_to_check"] + counts["failed"],
            "checks_completed": counts["completed"], "checks_nothing_to_check": counts["nothing_to_check"],
            "checks_skipped": counts["skipped"], "checks_failed": counts["failed"], "limitations": limitations,
            "result": result})
    return out


def review(sheets: list[Sheet], *, ask: Optional[Callable[[list, int], str]] = None, retriever=None,
           progress: Callable[[str], None] = lambda note: None) -> dict:
    """Run every rule and the vision read over the sheets. Returns findings with their places, the limits, a
    coverage record per sheet, and the vision suggestions that were not kept."""
    docs: dict = {}
    pages, ids, rects, kinds, limits = [], {}, {}, [], []
    measures, page_rects, candidates, layout_limits = {}, {}, {}, {}
    tally = {"raised": 0, "not_on_sheet": 0, "named_a_code": 0, "not_confirmed": 0}
    for i, s in enumerate(sheets):
        doc = docs.setdefault(s.path, fitz.open(s.path))
        page = doc[s.page]
        page_rects[i] = fitz.Rect(page.rect)
        words = len(page.get_text("words"))
        if words >= MIN_WORDS_FOR_TEXT or not s.ocr_text.strip():
            notes, note_limits = bounded_notes(page_notes(page, i))
            pages.append(notes)
            kinds.append("text")
            layout = sheet_layout.read_sheet(page)  # bounded: see the limits at the top of sheet_layout.py
            number = layout["number"]
            ids[i], rects[i] = (number["value"], fitz.Rect(number["bbox"])) if number else (None, None)
            candidates[i] = layout["title_candidates"]
            measures[i] = layout["measures"]
            layout_limits[i] = list(layout["limits"]) + note_limits
        else:
            notes, note_limits = bounded_notes(text_notes(s.ocr_text, i, page.rect))
            pages.append(notes)
            kinds.append("scan")
            if note_limits:
                layout_limits[i] = note_limits
            found = re.search(r"\b([A-Z]{1,3}[-.]?\d{1,3}(?:\.\d{1,2})?)\s*$", s.ocr_text.strip())
            ids[i] = found.group(1) if found else None
    constants = sheet_layout.set_constants(list(candidates.values()))
    titles = {i: (sheet_layout.choose_title(c, constants) or {}).get("value") for i, c in candidates.items()}
    examined: dict = {}
    findings, missing = rule_findings(pages, ids, rects, measures=measures, page_rects=page_rects, examined=examined)
    limits += missing
    vision: dict = {}
    rejected: list = []
    if ask is not None:
        for i, s in enumerate(sheets):
            progress(f"Reading sheet {i + 1} of {len(sheets)}")
            dropped: list = []
            try:
                seen, t = vision_findings(docs[s.path][s.page], pages[i], ask, dropped)
            except Exception as e:  # noqa: BLE001 — the rules' findings stand without it
                limits.append(f"The vision read of {s.file} page {s.page + 1} failed ({type(e).__name__}), so only the rules ran there.")
                vision[i] = {"status": "failed", "reason": f"The vision read of this sheet failed ({type(e).__name__}), so only the rules ran here."}
                continue
            vision[i] = {"status": "completed", "raised": t["raised"], "kept": len(seen)}
            for d in dropped:
                rejected.append({**d, "page": i})
            for k in tally:
                tally[k] += t[k]
            for f in seen:
                same = next((g for g in findings if g.page == f.page and g.rect.intersects(f.rect)), None)
                (same.also.append("the vision read raised it too") if same else findings.append(f))
    else:
        limits.append("The vision model wasn't available, so only the rules ran.")
    scans = [sheets[i] for i, k in enumerate(kinds) if k == "scan"]
    if scans:
        if ask is None:
            limits.append(f"{len(scans)} sheet(s) are scans. The rules ran on their OCR text, so findings there are marked on "
                          "the sheet but not at a spot, and the vision read didn't run on them.")
        else:
            limits.append(f"{len(scans)} sheet(s) are scans. Rules and vision ran on their OCR text and rendered sheet; "
                          "findings there are marked on the sheet but not at a precise spot.")
    exclude = {s.file for s in sheets}
    for f in findings:
        f.records = records_for(f, retriever, exclude)
    for d in docs.values():
        d.close()
    findings.sort(key=lambda f: (f.page, f.rect.y0, f.rect.x0))
    return {"findings": findings, "limits": limits, "ids": {i: ids.get(i) for i in range(len(sheets))}, "kinds": kinds,
            "vision": tally, "titles": {i: titles.get(i) for i in range(len(sheets))},
            "coverage": _coverage(sheets, pages, kinds, ids, titles, examined, findings, vision, layout_limits),
            "rejected": rejected}


# ── the annotated plan ───────────────────────────────────────────────────────
RED = (0.82, 0.1, 0.1)
STAMP = "PLAN REVIEW DRAFT: possible issues for a person to check. Not a ruling."


def _shown_to_page(page: fitz.Page, rect: fitz.Rect) -> fitz.Rect:
    r = rect * page.derotation_matrix
    r.normalize()
    return r


def _label(page: fitz.Page, text: str, near: fitz.Rect, size: float, fill=None) -> None:
    """Text beside a box, as the sheet is shown: in the margin to its left, else above it. No fill, so it hides nothing."""
    shown = near * page.rotation_matrix
    shown.normalize()
    w, h = fitz.get_text_length(text, fontname="helv", fontsize=size) + size, size * 1.5
    bounds = page.rect  # already the sheet as shown
    box = fitz.Rect(shown.x0 - w - 3, shown.y0, shown.x0 - 3, shown.y0 + h)
    if box.x0 < bounds.x0:
        box = fitz.Rect(shown.x0, shown.y0 - h - 2, shown.x0 + w, shown.y0 - 2)
        if box.y0 < bounds.y0:
            box = fitz.Rect(shown.x0, shown.y1 + 2, shown.x0 + w, shown.y1 + h + 2)
    a = page.add_freetext_annot(_shown_to_page(page, box), text, fontsize=size, text_color=RED, fill_color=fill,
                                rotate=page.rotation, align=0)
    a.set_border(width=0)
    a.update()


def _write(doc: fitz.Document, lines: list[tuple[str, float, bool]], at: int) -> int:
    """Wrapped text on new letter pages, from page index `at`. Returns how many pages it took."""
    width, height, margin = 792, 612, 48
    made, page, y = 0, None, 0.0
    for text, size, bold in lines:
        font = "hebo" if bold else "helv"
        words, line, wrapped = text.split(" "), "", []
        for w in words:
            trial = (line + " " + w).strip()
            if fitz.get_text_length(trial, fontname=font, fontsize=size) > width - 2 * margin and line:
                wrapped.append(line)
                line = w
            else:
                line = trial
        wrapped.append(line)
        for piece in wrapped:
            if page is None or y + size * 1.4 > height - margin:
                page = doc.new_page(pno=at + made, width=width, height=height)
                made += 1
                y = margin
            page.insert_text((margin, y + size), piece, fontname=font, fontsize=size)
            y += size * 1.45
        y += size * 0.5
    return made


def _insert_sheets(doc: fitz.Document, sheets: list[Sheet]) -> None:
    """Copy the reviewed sheets into `doc`, in order, with their own annotations.

    Sheets of one file share fonts, images and form objects. Copied a page at a time, each call forgot what the
    last one had already copied and copied those shared objects again, once per page: a 13-sheet, 9.9 MB set
    came out at 27 MB with nothing added. So each run of consecutive pages goes in as one call, and the record of
    what has been copied from a file is kept (final=0) until that file's last call."""
    runs = []
    for s in sheets:
        if runs and runs[-1][0] == s.path and runs[-1][2] + 1 == s.page:
            runs[-1][2] = s.page
        else:
            runs.append([s.path, s.page, s.page])
    last = {path: n for n, (path, _, _) in enumerate(runs)}
    sources: dict = {}
    try:
        for n, (path, first, to) in enumerate(runs):
            src = sources.get(path) or sources.setdefault(path, fitz.open(path))
            doc.insert_pdf(src, from_page=first, to_page=to, final=1 if last[path] == n else 0)
    finally:
        for src in sources.values():
            src.close()


def _short(text: str, limit: int) -> str:
    text = re.sub(r"\s+", " ", text).strip()
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def annotate(sheets: list[Sheet], findings: list[dict], summary: list[tuple[str, float, bool]], out: Path, *,
             with_sheets: bool = True) -> int:
    """One PDF: the written report first, then every reviewed sheet with each finding boxed and numbered where it is.

    Each marked sheet also carries the draft stamp and a line per finding saying what it is, so the sheet can be
    read without the report beside it. The other note a finding compares against is labelled too, on whichever
    sheet it is. The sheets' own content and annotations are copied as they are; nothing is rasterised.
    `with_sheets=False` writes the report alone, for a review that marked nothing. Returns the report's page count."""
    doc = fitz.open()
    if with_sheets:
        _insert_sheets(doc, sheets)
    legends: dict = {}
    for f in findings if with_sheets else []:
        page = doc[f["sheet_index"]]
        size = max(7.0, min(page.rect.width, page.rect.height) / 110)
        loc = f["location"]
        rect = fitz.Rect(loc["x"], loc["y"], loc["x"] + loc["width"], loc["y"] + loc["height"])
        where = f"sheet {f['sheet']}, p.{f['page']}" if f.get("sheet") else f"p.{f['page']}"
        if f["placed"]:
            box = page.add_rect_annot(rect + (-3, -3, 3, 3))
            box.set_colors(stroke=RED)
            box.set_border(width=max(1.5, size / 6))
            box.set_info(title="Plan review", content=f"{f['finding_id']}: {f['issue']}")
            box.update()
            _label(page, f["finding_id"], rect, size)
        else:
            shown = page.rect
            spot = fitz.Rect(shown.x0 + size * 30, shown.y0 + size * 5 + size * 2 * f["sheet_index"], shown.x0 + size * 31, shown.y0 + size * 6)
            _label(page, f"{f['finding_id']} (on this sheet, spot not known)", _shown_to_page(page, spot), size)
        legends.setdefault(f["sheet_index"], []).append(f"{f['finding_id']} ({where}): {_short(f['issue'], 150)}")
        for other in f.get("related") or []:
            if not other.get("placed", True):
                continue
            there = doc[other["sheet_index"]]
            o = other["location"]
            _label(there, f"{f['finding_id']} (compare)", fitz.Rect(o["x"], o["y"], o["x"] + o["width"], o["y"] + o["height"]),
                   max(7.0, min(there.rect.width, there.rect.height) / 110))
            if other["sheet_index"] != f["sheet_index"]:
                legends.setdefault(other["sheet_index"], []).append(
                    f"{f['finding_id']} (compare): the note that {f['finding_id']} on {where} is compared against")
    for index, lines in legends.items():
        page = doc[index]
        size = max(7.0, min(page.rect.width, page.rect.height) / 110)
        shown = page.rect
        corner = fitz.Rect(shown.x0 + size * 2, shown.y0 + size * 2.2, shown.x0 + size * 3, shown.y0 + size * 3)
        _label(page, STAMP, _shown_to_page(page, corner), size * 1.2, fill=(1, 1, 0.85))
        for k, line in enumerate(lines[:12]):
            y = shown.y0 + size * (4.4 + 1.7 * k)
            _label(page, line, _shown_to_page(page, fitz.Rect(shown.x0 + size * 2, y, shown.x0 + size * 3, y + size * 0.8)), size)
    front = _write(doc, summary, 0)
    out.parent.mkdir(parents=True, exist_ok=True)
    doc.save(out, garbage=4, deflate=True)
    doc.close()
    return front
