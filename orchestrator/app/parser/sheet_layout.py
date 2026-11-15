"""Reading a drawing sheet by where its text sits, not only by what the text says.

The label patterns in example_fields.py find a value written after its label ("SHEET NO: A-201"). Most
drawings don't label their title block that way. The sheet number is simply the largest number-shaped text
in the title-block margin, and the sheet title is the text beside it. A dimension is a separate piece of
text placed against its label, in whatever order the file happens to store them. Reading those from the
order of the text stream guesses; reading them from position doesn't have to.

Everything here takes a page's text lines with their positions and returns plain values, so it can run in
the extraction worker processes. Never-fabricate holds: a sheet number, a title or a paired measure is
returned only when the page's own text and geometry support it, and otherwise the answer is None.

What this does not do: it reads no text that isn't a real text layer (outlined or scanned lettering needs
OCR first), and it looks for a title block on the right or bottom margin of the sheet as shown, or beside
a "SHEET" label anywhere.
"""
from __future__ import annotations

import math
import re
import statistics
from typing import Optional

from schemas.document import CalloutKind

from .example_fields import _CALLOUTS

# ── the page's lines ────────────────────────────────────────────────────────────
MIN_DRAWING_PATHS = 30      # fewer vector paths than this and an unidentified page is described as a page of text
_EDGE_BAND = 0.18           # the title-block margin: this share of the sheet along its right and bottom edges
_NUMBER_MIN_RATIO = 1.6     # a sheet number is at least this much larger than the sheet's ordinary text
_TITLE_MIN_RATIO = 0.35     # a sheet title is at least this share of the sheet number's size

# Bounds. An uploaded PDF is untrusted, and a page can carry any number of text lines, so nothing here may grow
# faster than the page does. Past a bound the work is skipped and the skip is reported in the reading's `limits`;
# a page is never read in part and presented as read in full.
MAX_LAYOUT_LINES = 8000     # text lines on one page; more, and the page's layout isn't read at all
MAX_SHEET_LABELS = 20       # "SHEET" labels considered when looking for a labelled sheet number
MAX_PLACED_LABELS = 400     # labels standing alone on their line that are paired with a dimension by position
MAX_NEAR_VALUES = 64        # dimensions close enough to one label to be weighed; more is not a pairing anyway
MAX_LINE_CHARS = 400        # a longer "line" is not a label, a dimension or a title
# Bounds on what a reading holds, not only on the time it takes: a page can be all labelled values, and every one
# of them would otherwise become a record that is pickled back from the worker, saved with the set and listed.
MAX_SHEET_MEASURES = 400    # labelled measures kept from one page, counting each place one is written
MAX_TITLE_CANDIDATES = 400  # pieces of title-block lettering weighed as the sheet's title; the nearest are kept
_CELL = 96.0                # grid cell, in points, for finding the dimensions near a label


def page_lines(page) -> list[dict]:
    """Each line of the text layer: its text, size, box in page coordinates and as shown, and direction."""
    m = page.rotation_matrix
    out = []
    for block in page.get_text("dict")["blocks"]:
        if block.get("type") != 0:
            continue
        for line in block["lines"]:
            spans = [s for s in line["spans"] if s["text"].strip()]
            if not spans:
                continue
            text = re.sub(r"\s+", " ", "".join(s["text"] for s in line["spans"])).strip()
            x0, y0, x1, y1 = line["bbox"]
            corners = [(x * m.a + y * m.c + m.e, x * m.b + y * m.d + m.f) for x, y in ((x0, y0), (x1, y1))]
            sx0, sx1 = sorted(c[0] for c in corners)
            sy0, sy1 = sorted(c[1] for c in corners)
            dx, dy = line.get("dir") or (1.0, 0.0)
            out.append({"text": text, "size": float(max(s["size"] for s in spans)),
                        "bbox": (float(x0), float(y0), float(x1), float(y1)),
                        "shown": (sx0, sy0, sx1, sy1), "dir": (float(dx), float(dy))})
    return out


def drawing_paths(page) -> int:
    """How much vector linework the page carries. A drawing has a lot; a page of prose has almost none."""
    try:
        return len(page.get_cdrawings())
    except Exception:  # noqa: BLE001 — can't tell, so don't call it a drawing
        return 0


def _median_size(lines: list[dict]) -> float:
    sizes = [l["size"] for l in lines for _ in range(max(1, len(l["text"]) // 4))]
    return statistics.median(sizes) if sizes else 0.0


# ── the sheet number ────────────────────────────────────────────────────────────
SHEET_ID = re.compile(r"^[A-Z]{1,3}[-. ]?\d{1,3}(?:[.\-]\d{1,3})?[A-Z]?$")
_SHEET_LABEL = re.compile(r"^(?:SHEET|DRAWING|DWG\.?)(?:\s*(?:NO\.?|NUMBER|#))?\s*:?$", re.I)


def _center(box) -> tuple[float, float]:
    return (box[0] + box[2]) / 2, (box[1] + box[3]) / 2


def _beside_label(line: dict, labels: list[dict]) -> bool:
    """Directly after or under a "SHEET" label, within a few text heights."""
    cx, cy = _center(line["shown"])
    for lab in labels:
        lx, ly = _center(lab["shown"])
        reach = 4.0 * max(line["size"], lab["size"])
        if abs(cx - lx) <= reach and abs(cy - ly) <= reach:
            return True
    return False


def sheet_number(lines: list[dict], width: float, height: float) -> Optional[dict]:
    """The sheet's own number, or None. `width`/`height` are the sheet as shown.

    Taken only from text that is number-shaped on its own line, and that is either beside a "SHEET" label or
    is in the right or bottom margin and clearly larger than the sheet's ordinary text. A finish tag in the
    middle of a plan ("WD-1"), or an appendix page number in a report's footer ("A-1", at body size), is the
    same shape, and neither is a sheet's number."""
    labels = [l for l in lines if len(l["text"]) <= 24 and _SHEET_LABEL.match(l["text"])][:MAX_SHEET_LABELS]
    median = _median_size(lines)
    found = []
    for line in lines:
        token = line["text"].upper()
        if len(token) > 12 or not SHEET_ID.match(token):
            continue
        cx, cy = _center(line["shown"])
        labelled = _beside_label(line, labels)
        in_margin = cx >= width * (1 - _EDGE_BAND) or cy >= height * (1 - _EDGE_BAND)
        large = median > 0 and line["size"] >= _NUMBER_MIN_RATIO * median
        if labelled or (in_margin and large):
            found.append((labelled, line["size"], cx / max(width, 1) + cy / max(height, 1), line))
    if not found:
        return None
    found.sort(key=lambda f: (f[0], f[1], f[2]), reverse=True)
    labelled, size, _, line = found[0]
    rivals = [f for f in found[1:] if f[3]["text"].upper() != line["text"].upper() and f[0] == labelled and f[1] >= 0.95 * size]
    return {"value": line["text"].upper().replace(" ", ""), "size": size, "bbox": line["bbox"], "shown": line["shown"],
            "confidence": 0.6 if rivals else 0.85,
            "how": "beside a sheet-number label" if labelled else "the largest number-shaped text in the title-block margin"}


# ── the sheet title ─────────────────────────────────────────────────────────────
_TITLE_WORDS = re.compile(
    r"\b(?:PLANS?|ELEVATIONS?|SECTIONS?|DETAILS?|SCHEDULES?|NOTES|EXHIBIT|DIAGRAMS?|SURVEY|INDEX|COVER|SITE|ROOF|FLOOR|"
    r"FOUNDATION|FRAMING|GRADING|DEMOLITION|LANDSCAPE|ELECTRICAL|PLUMBING|MECHANICAL|STRUCTURAL|PERSPECTIVES?|"
    r"RENDERINGS?|TOPOGRAPH\w+|AXONOMETRIC|CALCULATIONS|SPECIFICATIONS|LEGEND|GENERAL|ENLARGED|INTERIOR|EXTERIOR|"
    r"REFLECTED|CEILING|VICINITY|MAP|LAYOUT|ASSEMBL\w+|TITLE SHEET)\b", re.I)
_ADDRESS = re.compile(
    r"\b\d{5}(?:-\d{4})?\b|,\s*[A-Z]{2}\.?\s*$|^\d+\s+\S.*\b(?:AVE(?:NUE)?|ST(?:REET)?|RD|ROAD|BLVD|BOULEVARD|DR(?:IVE)?|"
    r"LN|LANE|WAY|CT|COURT|PL(?:ACE)?|HWY|HIGHWAY)\b\.?", re.I)
_COMPANY = re.compile(r"\b(?:INC|LLC|LLP|LTD|CORP|P\.?C|ASSOCIATES|ARCHITECTS?|ARCHITECTURE|ENGINEERS?|ENGINEERING|"
                      r"CONSULTANTS?)\b\.?", re.I)
_FURNITURE = re.compile(
    r"^(?:SHEET(?:\s+(?:NO|NUMBER|TITLE))?|OF\s+\S+\s+SHEETS?|DATE|SCALE|DRAWN(?:\s+BY)?|CHECKED(?:\s+BY)?|"
    r"PROJECT(?:\s+(?:NO|NUMBER|NAME))?|JOB(?:\s+NO)?|REVISIONS?|ISSUE[DS]?|NO|DESCRIPTION|APPROVED(?:\s+BY)?|LEGEND|"
    r"NORTH|KEY\s+PLAN|NOT\s+FOR\s+CONSTRUCTION|PRELIMINARY)\b[.:#]*$", re.I)
# Whitespace before "SCALE" is taken from the start of its run only, "(?<!\s)", and the optional separator carries
# its own trailing whitespace: the same text is cut, without trying every split of a long run of spaces.
_SCALE_TAIL = re.compile(r"(?<!\s)\s*(?:[-–:,]\s*)?\bSCALE\b.*$", re.I)


def _key(text: str) -> str:
    """Text as compared between sheets: letter-spaced lettering and plain lettering read the same."""
    return re.sub(r"[^A-Z0-9]", "", text.upper())


def title_candidates(lines: list[dict], number: dict, width: float = 0.0, height: float = 0.0) -> list[dict]:
    """Lettering that could be the sheet's title: sizeable text in the title block that holds the sheet's number.

    The title block is taken to be the strip through the number (up the sheet's edge, or along its bottom), which
    is where a title sits in most blocks, and more loosely the margin band the number is in, for a block laid out
    as a box. `in_strip` records which, and a candidate in the strip is preferred."""
    nx0, ny0, nx1, ny1 = number["shown"]
    pad_x, pad_y = max(nx1 - nx0, number["size"]), max(ny1 - ny0, number["size"])
    ncx, ncy = (nx0 + nx1) / 2, (ny0 + ny1) / 2
    right_band = width > 0 and ncx >= width * (1 - _EDGE_BAND)
    bottom_band = height > 0 and ncy >= height * (1 - _EDGE_BAND)
    median = _median_size(lines)
    out = []
    for line in lines:
        if line["shown"] == number["shown"] or line["size"] < _TITLE_MIN_RATIO * number["size"] or line["size"] < 1.2 * median:
            continue
        text = line["text"]
        if len(re.findall(r"[A-Za-z]", text)) < 3 or SHEET_ID.match(text.upper()):
            continue
        cx, cy = _center(line["shown"])
        in_strip = nx0 - pad_x <= cx <= nx1 + pad_x or ny0 - pad_y <= cy <= ny1 + pad_y
        in_band = (right_band and cx >= width * (1 - _EDGE_BAND)) or (bottom_band and cy >= height * (1 - _EDGE_BAND))
        if not (in_strip or in_band):
            continue
        out.append({"text": text, "size": line["size"], "bbox": line["bbox"], "in_strip": bool(in_strip),
                    "dist": math.hypot(cx - ncx, cy - ncy)})
    return out


def set_constants(per_sheet: list[list[dict]]) -> set:
    """Title-block lettering repeated on most sheets of a set (the project's name, its address) is not any one
    sheet's title. Needs three or more sheets to say anything."""
    sheets = [c for c in per_sheet if c]
    if len(sheets) < 3:
        return set()
    counts: dict = {}
    for cands in sheets:
        for key in {_key(c["text"]) for c in cands}:
            counts[key] = counts.get(key, 0) + 1
    return {key for key, n in counts.items() if n >= 3 and n > len(sheets) / 2}


def choose_title(candidates: list[dict], constants: Optional[set] = None) -> Optional[dict]:
    """The sheet's title from its candidates, or None when nothing supports one choice over another.

    A candidate needs evidence: a drawing-title word in it ("PLAN", "ELEVATIONS", "SCHEDULE"), or being the one
    piece of title-block lettering that differs from the rest of the set. A lone candidate with neither is as
    likely the project's name as the sheet's title, so it isn't used."""
    constants = constants or set()
    pool = []
    for c in candidates:
        text = c["text"].strip()
        worded = bool(_TITLE_WORDS.search(text))
        if _key(text) in constants or _FURNITURE.match(text) or re.fullmatch(r"[\d\s./:,\-]+", text):
            continue
        if not worded and (_ADDRESS.search(text) or _COMPANY.search(text)):
            continue
        if _ADDRESS.search(text) and re.search(r"\b\d{5}\b|^\d+\s", text):
            continue
        pool.append((worded, not re.search(r"\bSCALE\b", text, re.I), bool(c.get("in_strip", True)), c["size"], -c["dist"], c))
    if not pool:
        return None
    pool.sort(key=lambda p: p[:5], reverse=True)
    worded = [p for p in pool if p[0]]
    if worded:
        best = worded[0][5]
        confidence = 0.8 if constants or len(worded) == 1 else 0.7
        how = "title-block lettering beside the sheet number"
    elif constants and len({_key(p[5]["text"]) for p in pool}) == 1:
        best, confidence = pool[0][5], 0.7
        how = "the title-block lettering that differs from the rest of the set"
    else:
        return None
    title = re.sub(r"\s+", " ", _SCALE_TAIL.sub("", best["text"])).strip(" -–:,")
    if len(title) < 3:
        return None
    return {"value": title, "confidence": confidence, "how": how, "bbox": best["bbox"]}


def read_sheet(page) -> dict:
    """One page's layout reading, as plain values: its number, its title candidates, its labelled measures, and
    `limits`: anything that was not read, and why. Work is bounded by the constants at the top of this file."""
    paths = drawing_paths(page)
    lines = page_lines(page)
    if len(lines) > MAX_LAYOUT_LINES:
        return {"number": None, "title_candidates": [], "measures": [], "paths": paths, "lines": len(lines),
                "limits": [f"This page has {len(lines)} separate pieces of text, over the {MAX_LAYOUT_LINES} its layout is "
                           "read for, so its title block and labelled measures were not read by position. Its text was "
                           "still read."]}
    limits: list = []
    lines = [l for l in lines if len(l["text"]) <= MAX_LINE_CHARS]
    number = sheet_number(lines, float(page.rect.width), float(page.rect.height))
    candidates = title_candidates(lines, number, float(page.rect.width), float(page.rect.height)) if number else []
    if len(candidates) > MAX_TITLE_CANDIDATES:
        limits.append(f"This page has {len(candidates)} pieces of lettering that could be its title, over the "
                      f"{MAX_TITLE_CANDIDATES} that are weighed, so only the {MAX_TITLE_CANDIDATES} nearest its sheet "
                      "number were considered.")
        nearest = {id(c) for c in sorted(candidates, key=lambda c: c["dist"])[:MAX_TITLE_CANDIDATES]}
        candidates = [c for c in candidates if id(c) in nearest]
    return {"number": number, "title_candidates": candidates,
            "measures": labelled_measures(lines, limits), "paths": paths, "lines": len(lines), "limits": limits}


# ── a measure and the label it belongs to ───────────────────────────────────────
_DIMENSION = re.compile(r"^(?:\d+\s*'(?:\s*-?\s*\d+(?:\s+\d+/\d+)?\s*\")?|\d+(?:\.\d+)?\s*(?:FT\.?|FEET))$", re.I)
# A label that ends its own line, so its value is a separate piece of text placed against it.
_PLACED_LABELS: list[tuple[CalloutKind, re.Pattern]] = [
    (CalloutKind.setback,
     re.compile(r"\b((?:(?:FRONT|REAR|SIDE|INTERIOR\s+SIDE|STREET\s+SIDE)\s+(?:YARD\s+)?)?SET\s?BACK)\s*[:\-]?$", re.I)),
    (CalloutKind.building_height,
     re.compile(r"\b((?:MAX(?:IMUM|\.)?\s+)?(?:BUILDING|OVERALL)\s+HEIGHT)\s*[:\-]?$", re.I)),
]


def _clean(raw: str) -> str:
    return re.sub(r"\s+", " ", raw).strip().strip(":-").strip()


def _frame(line: dict) -> tuple:
    """A line's centre, direction, and half-length along that direction."""
    x0, y0, x1, y1 = line["bbox"]
    dx, dy = line["dir"]
    norm = math.hypot(dx, dy) or 1.0
    dx, dy = dx / norm, dy / norm
    half = (abs(dx) * (x1 - x0) + abs(dy) * (y1 - y0)) / 2
    return ((x0 + x1) / 2, (y0 + y1) / 2), (dx, dy), half


class _Grid:
    """Dimension lines by where they are, so a label looks only at what is near it, not at every dimension on the page."""

    def __init__(self, values: list[dict]):
        self.cells: dict = {}
        for v in values:
            (x, y), _, _ = _frame(v)
            self.cells.setdefault((int(x // _CELL), int(y // _CELL)), []).append(v)

    def near(self, x: float, y: float, reach: float) -> list[dict]:
        span = min(int(reach // _CELL) + 1, 12)  # a label's reach is a few text heights; never sweep the whole sheet
        cx, cy = int(x // _CELL), int(y // _CELL)
        out: list = []
        for i in range(cx - span, cx + span + 1):
            for j in range(cy - span, cy + span + 1):
                out.extend(self.cells.get((i, j), ()))
                if len(out) > MAX_NEAR_VALUES:
                    return out
        return out


def _placed_value(label: dict, grid: "_Grid") -> Optional[dict]:
    """The dimension placed against a label: parallel to it, and either stacked on it or following it on its row.
    Only when exactly one is that close. Two as near as each other is not a pairing, and neither is a crowd."""
    (cx, cy), (dx, dy), half = _frame(label)
    h = max(label["size"], 1.0)
    candidates = grid.near(cx, cy, half + 14 * h)
    if len(candidates) > MAX_NEAR_VALUES:
        return None
    near = []
    for v in candidates:
        (vx, vy), (vdx, vdy), vhalf = _frame(v)
        if abs(dx * vdx + dy * vdy) < 0.97:
            continue
        along = (vx - cx) * dx + (vy - cy) * dy
        across = abs(-(vx - cx) * dy + (vy - cy) * dx)
        gap = abs(along) - half - vhalf
        stacked = gap < 0 and across <= 2.5 * h
        following = across <= 0.6 * h and along > 0 and 0 <= gap <= 12 * h
        if stacked or following:
            near.append((across + max(gap, 0.0), v))
    if not near:
        return None
    near.sort(key=lambda n: n[0])
    if len(near) > 1 and near[1][0] < max(2 * near[0][0], near[0][0] + h):
        return None
    return near[0][1]


def _union(a, b) -> tuple:
    return (min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3]))


def labelled_measures(lines: list[dict], limits: Optional[list] = None) -> list[dict]:
    """Every labelled measure on the sheet, each with where it is: {kind, label, value, bbox, paired}.

    A value written on its label's own line is read by the shared callout patterns. A label alone on its line is
    paired with the dimension placed against it. Nothing is paired by the order the text happens to be stored in.
    One pass over the lines, and each lone label looks only at the dimensions near it. A page with more lone
    labels than MAX_PLACED_LABELS has none of them paired, and `limits` says so. At most MAX_SHEET_MEASURES values
    written on their label's line are kept; the rest are counted, not kept, and `limits` says how many."""
    seen, once = set(), []
    for line in lines:  # an overlaid copy of a line, same words at the same place, is the same line
        if len(line["text"]) > MAX_LINE_CHARS:
            continue
        spot = (line["text"], tuple(round(v / 2) for v in line["bbox"]))
        if spot not in seen:
            seen.add(spot)
            once.append(line)
    lines = once
    out, lone, over = [], [], 0
    for line in lines:
        text = line["text"]
        matched = False
        for kind, rx in _CALLOUTS:
            for m in rx.finditer(text):
                value = _clean(m.group(m.lastindex))
                if not value or not re.search(r"[0-9A-Za-z]", value):
                    continue
                matched = True
                if len(out) >= MAX_SHEET_MEASURES:
                    over += 1
                    continue
                out.append({"kind": kind.value, "label": _clean(text[:m.start(m.lastindex)])[-60:], "value": value,
                            "bbox": line["bbox"], "paired": False})
        if matched:
            continue
        for kind, rx in _PLACED_LABELS:
            if rx.search(text):
                lone.append((kind, line))
                break
    if over and limits is not None:
        limits.append(f"This page has {len(out) + over} labelled measures written on it, over the {MAX_SHEET_MEASURES} "
                      f"that are kept from one page, so {over} of them were not listed or compared.")
    if len(lone) > MAX_PLACED_LABELS:
        if limits is not None:
            limits.append(f"This page has {len(lone)} labels standing apart from their values, over the "
                          f"{MAX_PLACED_LABELS} that are paired by position, so none of them was paired with a dimension.")
        return out
    grid = _Grid([l for l in lines if len(l["text"]) <= 24 and _DIMENSION.match(l["text"])]) if lone else None
    claimed: dict = {}
    for kind, line in lone:
        value = _placed_value(line, grid)
        if value is None:
            continue
        (cx, cy), _, _ = _frame(line)
        (vx, vy), _, _ = _frame(value)
        dist = math.hypot(vx - cx, vy - cy)
        key = value["bbox"]
        if key in claimed and claimed[key][0] <= dist:
            continue  # that dimension belongs to a nearer label
        claimed[key] = (dist, {"kind": kind.value, "label": _clean(line["text"]), "value": _clean(value["text"]),
                               "bbox": _union(line["bbox"], value["bbox"]), "paired": True})
    return out + [entry for _, entry in claimed.values()]


def distinct_measures(measures: list[dict]) -> list[dict]:
    """One entry per kind, label and value on a sheet, with every place it's written.

    The same label and value drawn at several places on a sheet is one fact shown several times: it stays one
    entry that counts and keeps each place. Exact copies at one place (an overlaid duplicate layer) count once.
    A different label, a different value, or another sheet is always a separate entry."""
    grouped: dict = {}
    spots: dict = {}
    for m in measures:
        key = (m["kind"], _key(m["label"]), _key(m["value"]))
        entry = grouped.setdefault(key, {"kind": m["kind"], "label": m["label"], "value": m["value"],
                                         "paired": m["paired"], "locations": []})
        spot = tuple(round(v / 2) for v in m["bbox"])
        if spot not in spots.setdefault(key, set()):
            spots[key].add(spot)
            entry["locations"].append(tuple(m["bbox"]))
    return list(grouped.values())
