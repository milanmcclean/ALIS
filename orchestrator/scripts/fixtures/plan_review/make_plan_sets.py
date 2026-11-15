"""Synthetic drawing sets for testing sheet recognition and Plan Review, with known seeded discrepancies.

Everything here is fictional: the project, the address, the firms, every number. No real drawing was copied.
Each set is a multi-sheet PDF laid out the way a plotted set is: a title strip down the right edge with the
project name, address and sheet title lettered sideways, the sheet number in a box at the bottom right, a view
title at the bottom left, linework, notes, and dimensions placed against their labels as separate pieces of
text. One sheet is a consultant's, with a different title block that labels its number "SHEET".

`build(out_dir)` writes every set and returns the manifest: for each set, the truth about every sheet (its
number and title, or None where the sheet deliberately has none), and each seeded discrepancy with the check
expected to raise it, the page it is on, and the words that mark the spot. A seed marked `supported: False`
is a kind of discrepancy the review has no check for; it is planted so that the miss is measured, not assumed.

Run directly to write the sets somewhere and print the manifest:
    python scripts/fixtures/plan_review/make_plan_sets.py /some/output/dir
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import fitz

W, H = 2592, 1728  # a 36x24 sheet, landscape
PROJECT = "H A R B O R L I G H T  R E S I D E N C E"
ADDRESS = "400 EXAMPLE LANE,  SAMPLETOWN,  ZZ  00000"
FIRM = "NORTHFIELD STUDIO (FICTIONAL)"

# The base set, clean. (number, title, discipline word for the view title)
SHEETS = [
    ("A001", "COVER SHEET AND SHEET INDEX"),
    ("A100", "SITE PLAN"),
    ("A201", "LOWER LEVEL PLAN"),
    ("A202", "MAIN LEVEL PLAN"),
    ("A301", "ELEVATIONS"),
    ("A401", "SECTIONS"),
    ("C1", "GRADING EXHIBIT"),
]


def _linework(page: fitz.Page, seed: int) -> None:
    """Walls, grid lines and a boundary: enough vector paths that the page is plainly a drawing."""
    page.draw_rect(fitz.Rect(40, 40, W - 40, H - 40), width=2)
    page.draw_rect(fitz.Rect(2380, 40, W - 40, H - 40), width=1.5)
    for k in range(14):
        x = 200 + k * 110 + (seed * 7) % 30
        page.draw_line((x, 220), (x, 1380), width=0.4)
    for k in range(10):
        y = 260 + k * 110
        page.draw_line((180, y), (1640, y), width=0.4)
    for k in range(6):
        x0 = 320 + k * 190
        page.draw_rect(fitz.Rect(x0, 520 + (k % 2) * 60, x0 + 170, 820 + (k % 3) * 40), width=1.2)
    page.draw_polyline([(150, 180), (1700, 150), (1740, 1420), (120, 1450), (150, 180)], width=0.8, dashes="[6 4] 0")


def _title_strip(page: fitz.Page, number: str | None, title: str | None, *, raster_block: bool = False) -> None:
    """The architect's title block: lettering sideways up the right-hand strip, the sheet number boxed at the bottom."""
    page.insert_text((2400, 120), FIRM, fontsize=10)
    page.insert_text((2400, 140), "12 SAMPLE STREET, SAMPLETOWN, ZZ 00000", fontsize=8)
    page.insert_text((2400, 190), "ISSUE: PERMIT SET", fontsize=8)
    page.insert_text((2445, 1480), PROJECT, fontsize=34, rotate=90)
    page.insert_text((2480, 1480), ADDRESS, fontsize=22, rotate=90)
    page.draw_rect(fitz.Rect(2392, 1560, 2545, 1680), width=1.5)
    if raster_block:
        # The number and title exist only as pixels: lettering a PDF with no text layer for them can't give up.
        scratch = fitz.open()
        p = scratch.new_page(width=150, height=110)
        p.insert_text((12, 78), number or "", fontsize=48)
        pix = p.get_pixmap(matrix=fitz.Matrix(2, 2), alpha=False)
        page.insert_image(fitz.Rect(2394, 1565, 2544, 1675), pixmap=pix)
        scratch.close()
        return
    if title:
        page.insert_text((2518, 1480), title, fontsize=24, rotate=90)
    if number:
        page.insert_text((2402, 1642), number, fontsize=48)


def _view_title(page: fitz.Page, title: str | None, scale: str = '1/8" = 1\'-0"') -> None:
    if title:
        page.insert_text((60, 1672), f"{title} - SCALE:  {scale}", fontsize=24)


def _notes(page: fitz.Page, lines: list[str], x: float = 1790, y: float = 240) -> None:
    page.insert_text((x, y - 30), "GENERAL NOTES", fontsize=12)
    for line in lines:
        page.insert_text((x, y), line, fontsize=10)
        y += 24


def _placed(page: fitz.Page, pairs: list[tuple[str, str, float, float]]) -> None:
    """Labels with their dimension placed above them as separate text.

    They are written to the file out of step on purpose: each dimension is stored just AFTER the label before it,
    the way a CAD export interleaves them. Read in stored order, the first label is followed by the second label's
    dimension. Only position says which dimension belongs to which label."""
    for n, (label, _value, x, y) in enumerate(pairs):
        if n == 0:
            page.insert_text((x + 18, y - 9), pairs[0][1], fontsize=7)
        page.insert_text((x, y), label, fontsize=7)
        if n + 1 < len(pairs):
            nxt = pairs[n + 1]
            page.insert_text((nxt[2] + 18, nxt[3] - 9), nxt[1], fontsize=7)


def _rooms(page: fitz.Page, level: str) -> None:
    for k, name in enumerate(("ENTRY", "KITCHEN", "DINING", "STUDY", "GALLERY", "PANTRY")):
        x = 340 + k * 190
        page.insert_text((x, 600), name, fontsize=8)
        page.insert_text((x, 612), "WD-1", fontsize=6)
        page.insert_text((x, 622), f"{level}' F.F.", fontsize=6)


def _civil_block(page: fitz.Page, number: str | None, title: str) -> None:
    """A consultant's title block: its own lettering, and a number no bigger than the rest, labelled SHEET."""
    page.draw_rect(fitz.Rect(1900, 1500, 2370, 1680), width=1.5)
    page.insert_text((1915, 1535), title, fontsize=26)
    page.insert_text((1915, 1568), "400 EXAMPLE LANE", fontsize=26)
    page.insert_text((1915, 1600), "SAMPLETOWN, ZZ.", fontsize=26)
    page.insert_text((1915, 1630), "RIVERBEND ENGINEERING GROUP, INC. (FICTIONAL)", fontsize=12)
    page.insert_text((2400, 1590), "SHEET", fontsize=14)
    if number:
        page.insert_text((2420, 1640), number, fontsize=30)
    page.insert_text((2400, 1670), "OF 1 SHEETS", fontsize=10)


def _sheet(doc: fitz.Document, number: str | None, title: str | None, opts: dict) -> fitz.Page:
    """One sheet of the base set, with whatever `opts` changes. `number`/`title` are what is lettered on it."""
    base = opts["base"]  # the sheet's role in the set, whatever number it ends up lettered with
    page = doc.new_page(width=W, height=H)
    _linework(page, len(doc))
    if base == "C1":
        _civil_block(page, number, title or "")
        page.insert_text((200, 300), "AREA OF CUT", fontsize=12)
        page.insert_text((200, 330), "AREA OF FILL", fontsize=12)
        _notes(page, ["1. EARTHWORK QUANTITIES ARE FOR THE PAD ONLY.", "TOTAL EXPORT: 3,195"])
        return page
    _title_strip(page, number, title, raster_block=opts.get("raster_block") == base)
    _view_title(page, title)
    if base == "A001":
        _notes(page, ["SHEET INDEX"] + [f"{n} {t}" for n, t in SHEETS] + ["",
               "TOTAL FLOOR AREA: 4,250 SF", "PARKING SPACES PROVIDED: 3"])
    elif base == "A100":
        if opts.get("repeated_callouts"):
            # One side-yard value lettered at three places, and the rear-yard pair stored twice at one place, the
            # way an overlaid duplicate layer stores it.
            pairs = [("REAR YARD SETBACK", "25'-0\"", 240, 800), ("SIDE YARD SETBACK", "10'-0\"", 900, 210),
                     ("SIDE YARD SETBACK", "10'-0\"", 900, 1400), ("SIDE YARD SETBACK", "10'-0\"", 1500, 800)]
            _placed(page, pairs)
            _placed(page, pairs[:1])
        else:
            _placed(page, [("REAR YARD SETBACK", "25'-0\"", 240, 800), ("SIDE YARD SETBACK", "10'-0\"", 900, 210),
                           ("SIDE YARD SETBACK", "5'-0\"", 900, 1400)])
        page.insert_text((700, 900), "LOWER LEVEL: 456.00' F.F.", fontsize=8)
        page.insert_text((700, 912), "MAIN LEVEL: 470.00' F.F.", fontsize=8)
        _notes(page, ["1. SEE SHEET A201 FOR THE LOWER LEVEL PLAN.", "TOTAL EXPORT: 3,198"])
    elif base == "A201":
        _rooms(page, "456.00")
        page.insert_text((1300, 640), "455.92' F.F.", fontsize=6)
        _placed(page, [("REAR YARD SETBACK", opts.get("rear_setback", "25'-0\""), 240, 800),
                       ("SIDE YARD SETBACK", "10'-0\"", 900, 210)])
        _notes(page, ["12. SEE SHEET A401 FOR BUILDING SECTIONS.",
                      f"13. SEE SHEET {opts.get('reference', 'A301')} FOR EXTERIOR ELEVATIONS.",
                      "14. SEE DETAIL 5/A401 FOR THE STAIR GUARD.",
                      "32. GLASS GUARDRAIL AT 42\" ABOVE ADJACENT FINISH SURFACE.",
                      "CEILING HEIGHT 9'-0\"",
                      f"TOTAL FLOOR AREA: {opts.get('floor_area', '4,250')} SF"])
        if opts.get("schedule_mismatch"):
            _notes(page, ["DOOR SCHEDULE", "D1  3'-0\" x 8'-0\"  QTY 4", "D2  2'-8\" x 8'-0\"  QTY 6", "DOORS SHOWN ON PLAN: 12"],
                   x=1790, y=700)
    elif base == "A202":
        _rooms(page, "470.00")
        _notes(page, ["12. SEE SHEET A401 FOR BUILDING SECTIONS.",
                      f"32. GLASS GUARDRAIL AT {opts.get('guardrail', '42')}\" ABOVE ADJACENT FINISH SURFACE.",
                      "CEILING HEIGHT 10'-0\""])
    elif base == "A301":
        page.insert_text((300, 480), "NORTH ELEVATION", fontsize=18)
        page.insert_text((300, 1000), "SOUTH ELEVATION", fontsize=18)
        if not opts.get("bare_elevations"):
            _notes(page, ["MAX BUILDING HEIGHT: 28'-0\""])
    elif base == "A401":
        page.insert_text((300, 480), "SECTION A", fontsize=18)
        page.insert_text((700, 900), f"LOWER LEVEL: {opts.get('lower_level', '456.00')}' F.F.", fontsize=8)
        page.insert_text((700, 700), "MAIN LEVEL: 470.00' F.F.", fontsize=8)
        _notes(page, ["MAX BUILDING HEIGHT: 28'-0\""])
    if opts.get("revision_mismatch") == base:
        page.insert_text((2400, 215), "REV 2", fontsize=8)
    elif opts.get("revision_mismatch"):
        page.insert_text((2400, 215), "REV 3", fontsize=8)
    return page


def _set(path: Path, **opts) -> list[dict]:
    """Write one set. Returns each sheet's truth: page, the number and title lettered on it, and whether a text
    layer carries them."""
    doc = fitz.open()
    truth = []
    renumber = opts.get("renumber") or {}       # base number -> the number lettered instead (None = left off)
    for base, title in SHEETS:
        number = renumber.get(base, base) if base in renumber else base
        _sheet(doc, number, title, {**opts, "base": base})
        readable = opts.get("raster_block") != base
        truth.append({"page": len(doc), "number": number if readable else None, "title": title if readable else None,
                      "base": base})
    if opts.get("rotated"):
        # The same sheets stored the way many plotters store them: a portrait page, rotated a quarter turn to be read.
        turned = fitz.open()
        for i in range(len(doc)):
            page = turned.new_page(width=H, height=W)
            page.show_pdf_page(page.rect, doc, i, rotate=90)
            page.set_rotation(90)
        doc.close()
        doc = turned
    doc.save(path, garbage=3, deflate=True)
    doc.close()
    return truth


def _narrative(path: Path) -> list[dict]:
    """A written estimate: prose, a costs table, and appendix page numbers shaped like sheet numbers. Not drawings."""
    doc = fitz.open()
    for n in range(1, 4):
        page = doc.new_page(width=612, height=792)
        page.insert_text((72, 80), "ROUGH ORDER OF MAGNITUDE ESTIMATE" if n == 1 else "ESTIMATE, CONTINUED", fontsize=16)
        y = 120
        for k in range(22):
            page.insert_text((72, y), f"This paragraph {k + 1} of page {n} describes scope, allowances and exclusions in ordinary "
                                      "prose for a fictional project.", fontsize=11)
            y += 22
        page.draw_rect(fitz.Rect(72, 620, 540, 700), width=0.5)
        page.draw_line((72, 645), (540, 645), width=0.5)
        page.insert_text((80, 638), "Division 03 Concrete        12,500", fontsize=11)
        page.insert_text((80, 665), "Division 06 Carpentry       48,000", fontsize=11)
        page.insert_text((500, 760), f"A-{n}", fontsize=11)  # an appendix page number, at body size, in the footer
    doc.save(path, garbage=3, deflate=True)
    doc.close()
    return [{"page": n, "number": None, "title": None, "base": None} for n in range(1, 4)]


# name -> (options, seeds). A seed: the check that should raise it, the 1-based page it is on, and words at the spot.
CASES: dict = {
    "clean": ({}, []),
    "clean_rotated": ({"rotated": True}, []),
    "dimension_conflict": ({"rear_setback": "20'-0\""}, [
        {"category": "conflicting dimension between sheets", "check": "labelled_measures", "page": 3, "needle": "20'-0\"",
         "supported": True}]),
    "level_conflict": ({"lower_level": "457.50"}, [
        {"category": "floor-level inconsistency", "check": "level_elevations", "page": 6, "needle": "LOWER LEVEL: 457.50' F.F.",
         "supported": True}]),
    "missing_sheet_reference": ({"reference": "A901"}, [
        {"category": "reference to a missing sheet", "check": "sheet_references", "page": 3, "needle": "SEE SHEET A901",
         "supported": True}]),
    "duplicate_sheet_number": ({"renumber": {"A202": "A201"}}, [
        {"category": "duplicated sheet identifier", "check": "sheet_numbers", "page": 4, "needle": "A201", "supported": True}]),
    "missing_sheet_number": ({"renumber": {"A202": None}}, [
        # Reported as a limit of the review, not as a finding: an unreadable number is not proof of an unnumbered sheet.
        {"category": "missing sheet identifier", "check": "sheet_numbers", "page": 4, "needle": None, "supported": True,
         "reported_as": "limit"}]),
    "total_conflict": ({"floor_area": "4,520"}, [
        {"category": "conflicting stated quantity", "check": "stated_totals", "page": 3, "needle": "TOTAL FLOOR AREA: 4,520 SF",
         "supported": True}]),
    "note_conflict": ({"guardrail": "36"}, [
        {"category": "conflicting notes (one element, two heights)", "check": "element_height_conflicts", "page": 4,
         "needle": "GLASS GUARDRAIL AT 36\"", "supported": True}]),
    # Planted so the miss is measured: no check reads schedules as tables, tracks revisions, or looks for a detail number.
    "schedule_quantity_conflict": ({"schedule_mismatch": True}, [
        {"category": "scheduled quantity against a count", "check": None, "page": 3, "needle": "DOORS SHOWN ON PLAN: 12",
         "supported": False}]),
    "revision_mismatch": ({"revision_mismatch": "A301"}, [
        {"category": "revision mismatch", "check": None, "page": 5, "needle": "REV 2", "supported": False}]),
    # A sheet whose number and title are pixels, not text. With its one labelled measure left, and without it.
    "raster_title_block": ({"raster_block": "A301"}, []),
    "raster_title_block_bare": ({"raster_block": "A301", "bare_elevations": True}, []),
    "repeated_callouts": ({"repeated_callouts": True}, []),
}
# A detail that doesn't exist on the sheet it names is planted in every set ("SEE DETAIL 5/A401": A401 has no detail
# 5). No check looks for detail numbers, so no set expects a finding for it; it is counted as an unsupported seed.
UNSUPPORTED_IN_EVERY_SET = {"category": "reference to a missing detail on an existing sheet", "check": None, "page": 3,
                            "needle": "SEE DETAIL 5/A401", "supported": False}


def with_shared_image(src: Path, dst: Path) -> Path:
    """A copy of a set in which every sheet shows one incompressible image stored once, the way a firm's logo or a
    key plan is. Copying such a set a page at a time used to store that image once per page."""
    import random
    doc = fitz.open(src)
    noise = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 700, 700), False)
    noise.set_rect(noise.irect, (255, 255, 255))
    rng = random.Random(7)
    for _ in range(60000):
        noise.set_pixel(rng.randrange(700), rng.randrange(700), (rng.randrange(256), rng.randrange(256), rng.randrange(256)))
    xref = doc[0].insert_image(fitz.Rect(2400, 300, 2540, 440), pixmap=noise)
    for i in range(1, len(doc)):
        doc[i].insert_image(fitz.Rect(2400, 300, 2540, 440), xref=xref)
    doc.save(dst, garbage=3, deflate=True)
    doc.close()
    return dst


def raster_only_sheet(dst: Path) -> Path:
    """One sheet of the clean set as a scan: a single image, no text layer. Reading it takes OCR."""
    scratch = fitz.open()
    _sheet(scratch, "A201", "LOWER LEVEL PLAN", {"base": "A201"})
    pix = scratch[0].get_pixmap(matrix=fitz.Matrix(1.5, 1.5), alpha=False)
    scratch.close()
    doc = fitz.open()
    doc.new_page(width=W, height=H).insert_image(fitz.Rect(0, 0, W, H), pixmap=pix)
    doc.save(dst, garbage=3, deflate=True)
    doc.close()
    return dst


def build(out_dir: Path) -> dict:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    manifest: dict = {}
    for name, (opts, seeds) in CASES.items():
        path = out_dir / f"{name}.pdf"
        manifest[name] = {"file": path.name, "kind": "drawing_set", "sheets": _set(path, **opts), "seeds": seeds}
    path = out_dir / "narrative_estimate.pdf"
    manifest["narrative_estimate"] = {"file": path.name, "kind": "written_document", "sheets": _narrative(path), "seeds": []}
    return manifest


if __name__ == "__main__":
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("plan_sets_out")
    print(json.dumps(build(target), indent=1))
