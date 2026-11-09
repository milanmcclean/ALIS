"""Synthetic technical-document fixtures with known ground truth.

No customer plans. Files are generated at runtime under a temp directory.
"""
from __future__ import annotations

import json
from pathlib import Path


def _fitz():
    try:
        import fitz
    except ImportError as exc:
        raise RuntimeError("pymupdf is required to generate synthetic PDFs") from exc
    return fitz


def _ready(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def write_vector_pdf(path: Path, title: str, body: str) -> Path:
    fitz = _fitz()
    doc = fitz.open()
    page = doc.new_page(width=612, height=792)
    page.insert_text((72, 72), title, fontsize=18)
    page.insert_text((72, 108), body, fontsize=11)
    _ready(path)
    doc.save(path)
    doc.close()
    return path


def write_corrupt_pdf(path: Path) -> Path:
    _ready(path).write_bytes(b"%PDF-1.4\n1 0 obj\n<< /not a pdf")
    return path


def write_unreadable_pdf(path: Path) -> Path:
    """A valid PDF whose page has no extractable text (blank / image-only stand-in)."""
    fitz = _fitz()
    doc = fitz.open()
    page = doc.new_page(width=612, height=792)
    pix = fitz.Pixmap(fitz.csGRAY, fitz.IRect(0, 0, 50, 50), 1)
    pix.clear_with(128)
    page.insert_image(page.rect, pixmap=pix)
    _ready(path)
    doc.save(path)
    doc.close()
    return path


def write_dxf(path: Path, line_length: float = 24.0) -> Path:
    _ready(path).write_text(
        "0\nSECTION\n2\nENTITIES\n0\nLINE\n8\n0\n10\n0.0\n20\n0.0\n11\n"
        f"{line_length}\n21\n0.0\n0\nENDSEC\n0\nEOF\n",
        encoding="ascii",
    )
    return path


def write_unsupported_dwg(path: Path) -> Path:
    _ready(path).write_bytes(b"AC1032" + b"\x00" * 32)
    return path


def write_curve_letter_pdf(path: Path) -> Path:
    """Glyphs drawn as vectors with no text layer. OCR/vision required to read; unverified here."""
    fitz = _fitz()
    _ready(path)
    doc = fitz.open()
    page = doc.new_page(width=612, height=792)
    page.draw_circle(fitz.Point(120, 200), 40, color=(0, 0, 0), width=3)
    page.draw_line(fitz.Point(180, 160), fitz.Point(180, 240), color=(0, 0, 0), width=3)
    page.insert_text((72, 72), "A104", fontsize=10)  # sheet id only; the 'letter' itself is outlines
    doc.save(path)
    doc.close()
    return path


def write_multipage_report(path: Path, pages: int = 5) -> Path:
    fitz = _fitz()
    _ready(path)
    doc = fitz.open()
    for i in range(pages):
        page = doc.new_page(width=612, height=792)
        page.insert_text((72, 72), "PROJECT MANUAL", fontsize=18)
        page.insert_text((72, 108), f"Page {i + 1} of {pages}. Synthetic specification excerpt.", fontsize=11)
        if i == 2:
            page.insert_text((72, 140), "Roof assembly: 6,100 SF on A101 revision 4.", fontsize=11)
    doc.save(path)
    doc.close()
    return path


def write_architectural_sheet(path: Path, number: str, notes: list[str], *, rotation: int = 0,
                              extra: list[str] | None = None) -> Path:
    """Landscape sheet with a title block and numbered notes. Rules run on this text; no OCR claim."""
    fitz = _fitz()
    _ready(path)
    doc = fitz.open()
    page = doc.new_page(width=1728, height=1152)
    y = 90
    for line in notes:
        continued = line.startswith(" ")
        page.insert_text((1150 + (30 if continued else 0), y), line.strip(), fontsize=11)
        y += 15 if continued else 26
    page.draw_rect(fitz.Rect(60, 60, 1100, 1080))
    page.insert_text((300, 400), "LIVING ROOM", fontsize=16)
    for i, line in enumerate(extra or []):
        page.insert_text((80, 80 + i * 22), line, fontsize=12)
    page.insert_text((1500, 1100), number, fontsize=34)
    page.set_rotation(rotation)
    doc.save(path)
    doc.close()
    return path


# Planted conflicts used by plan-review rules. These are the answer key, not model output.
PLAN_SET_NOTES_A201 = [
    "GENERAL NOTES",
    "15. MIN. 5'-0\" HIGH POOL SECURITY FENCE PER DETAIL- PROVIDE SELF-CLOSING GATE",
    "      PER CODE REQUIREMENTS",
    "18. CHIMNEY TERMINATION WITH APPROVED SPARK ARRESTOR PER UBC 3102.8",
    "34. CLASS \"A\" BUILT-UP FLAT ROOF PER DETAIL - I.C.B.O. #ER 4418",
    "52. STAIR 1 - 22 RISERS AT +/- 6 9/16\", 19 TREADS AT 12\", 2 LANDINGS.",
    "53. EXTERIOR STAIRS, NOT TO EXCEED 7.75\" RISE OR 10\" MIN. TREAD",
    "59. STAIR 2 - 6 RISERS AT +/- 6\", 5 TREADS AT 12\".",
    "60. STAIR 3 - 19 RISERS AT +/- 7 3/16\", 14 TREADS AT 12\", 1 LANDING.",
    "61. CEILING HEIGHT TRANSITION - SEE INTERIOR ELEVATIONS",
    "62. GUARDRAIL BALUSTERS SPACED SO A 4\" SPHERE CANNOT PASS",
    "65. SEE SHEET A501 FOR ADDITIONAL STAIR INFORMATION",
    "76. MIN 3'-0\" HIGH POOL SECURITY FENCE PER DETAIL - PROVIDE SELF CLOSING, SELF LATCHING GATE",
    "81. EXTERIOR STAIR AT TERRACE - 9\" RISE, 9\" TREAD. SEE NOTE 53.",
]
PLAN_SET_NOTES_A202 = [
    "GENERAL NOTES",
    "32. GLASS GUARDRAIL PER DETAIL AT 42\" ABOVE ADJACENT FINISH SURFACE",
    "50. HANDRAIL AT 54-58\" ABOVE NOSE OF FINISHED TREAD",
    "70. STAIR 4 - 15 RISERS AT 7\", 13 TREADS AT 11\", 1 LANDING.",
]
PLAN_SET_NOTES_CLEAN = [
    "GENERAL NOTES",
    "15. MIN. 5'-0\" HIGH POOL SECURITY FENCE PER DETAIL- PROVIDE SELF-CLOSING GATE",
    "32. GLASS GUARDRAIL PER DETAIL AT 42\" ABOVE ADJACENT FINISH SURFACE",
    "50. HANDRAIL AT 34-38\" ABOVE NOSE OF FINISHED TREAD",
    "52. STAIR 1 - 22 RISERS AT +/- 6 9/16\", 19 TREADS AT 12\", 2 LANDINGS.",
    "53. EXTERIOR STAIRS, NOT TO EXCEED 7.75\" RISE OR 10\" MIN. TREAD",
    "60. STAIR 3 - 19 RISERS AT +/- 7 3/16\", 17 TREADS AT 12\", 1 LANDING.",
    "76. MIN 5'-0\" HIGH POOL SECURITY FENCE PER DETAIL - PROVIDE SELF CLOSING, SELF LATCHING GATE",
    "81. EXTERIOR STAIR AT TERRACE - 7\" RISE, 11\" TREAD. SEE NOTE 53.",
]


GROUND_TRUTH = {
    "alpha-roof.pdf": {"roof_sf": 6100, "sheet": "A101", "revision": 4, "extractable_text": True},
    "beta-roof.pdf": {"roof_sf": 4200, "sheet": "A101", "revision": 1, "extractable_text": True},
    "blank.pdf": {"extractable_text": False},
    "corrupt.pdf": {"valid_pdf": False},
    "beam.dxf": {"line_length": 24.0},
    "legacy.dwg": {"supported": False},
}

# Explicit answer key for the multi-sheet architectural set. Vision/OCR accuracy is unverified.
GROUND_TRUTH_PLAN_SET = {
    "project": "synthetic-alpha-residence",
    "sheets": {
        "A000-cover.pdf": {
            "sheet": "A000", "kind": "vector", "extractable_text": True,
            "lists": ["A101", "A102", "A201", "A202", "A301", "S001", "A501"],
        },
        "A101-R3.pdf": {
            "sheet": "A101", "revision": 3, "kind": "vector", "roof_sf": 5800,
            "extractable_text": True, "duplicate_of": "A101",
        },
        "A101-R4.pdf": {
            "sheet": "A101", "revision": 4, "kind": "vector", "roof_sf": 6100,
            "extractable_text": True, "duplicate_of": "A101", "supersedes": "A101-R3.pdf",
        },
        "A102-dims.pdf": {
            "sheet": "A102", "kind": "vector", "extractable_text": True,
            "conflicts": ["living room 18'-0\" vs 16'-6\""],
        },
        "A201-notes.pdf": {
            "sheet": "A201", "kind": "vector", "extractable_text": True,
            "planted_rule_errors": ["60. stair count", "76. pool fence height", "18. UBC",
                                    "34. ICBO", "81. rise/tread vs note 53"],
        },
        "A202-rotated.pdf": {
            "sheet": "A202", "kind": "vector", "rotation": 270, "extractable_text": True,
            "planted_rule_errors": ["50. handrail height range"],
        },
        "A301-clean.pdf": {
            "sheet": "A301", "kind": "vector", "extractable_text": True, "planted_rule_errors": [],
        },
        "A104-scan.pdf": {
            "sheet": "A104", "kind": "raster", "extractable_text": False,
            "ocr_unverified": True,
        },
        "S001-schedule.pdf": {
            "sheet": "S001", "kind": "vector", "extractable_text": True,
            "schedule": {"D1": "3'-0\" x 6'-8\"", "W1": "4'-0\" x 5'-0\""},
        },
        "A103-rcp.pdf": {
            "sheet": "A103", "kind": "vector", "extractable_text": True,
            "ceiling": "GYP BD + 2x4 ACT",
        },
        "E101-power.pdf": {
            "sheet": "E101", "kind": "vector", "extractable_text": True,
            "panel": "LP-1 225A",
        },
        "E201-lighting.pdf": {
            "sheet": "E201", "kind": "vector", "extractable_text": True,
            "fixture": "TYPE A 2x4 LED 3500K",
        },
        "G001-equipment.pdf": {
            "sheet": "G001", "kind": "vector", "extractable_text": True,
            "notes": ["AHU-1 2000 CFM", "conflicting 1800 CFM"],
        },
        "C001-site.pdf": {
            "sheet": "C001", "kind": "vector", "extractable_text": True,
            "setback": "25'-0\" FRONT",
        },
        "curves.pdf": {"kind": "outlines", "extractable_text": False, "ocr_unverified": True},
        "spec-report.pdf": {"kind": "vector", "pages": 5, "extractable_text": True, "title": "PROJECT MANUAL"},
        "beam.dxf": {"kind": "dxf", "line_length": 24.0, "label": "W8x31"},
        "legacy.dwg": {"kind": "dwg", "supported": False},
        "corrupt.pdf": {"kind": "corrupt", "valid_pdf": False},
    },
    "expected_rule_findings_min": 6,
    "expected_duplicate_sheet": "A101",
    "expected_missing_ref": "A501",
    "ocr_and_vision": "unverified",
}


def materialize(root: Path) -> dict[str, Path]:
    files = {
        "alpha-roof.pdf": write_vector_pdf(
            root / "alpha-roof.pdf", "A101 R4", "Building Alpha main roof area is 6,100 SF."),
        "beta-roof.pdf": write_vector_pdf(
            root / "beta-roof.pdf", "A101", "Building Beta main roof area is 4,200 SF."),
        "blank.pdf": write_unreadable_pdf(root / "blank.pdf"),
        "corrupt.pdf": write_corrupt_pdf(root / "corrupt.pdf"),
        "beam.dxf": write_dxf(root / "beam.dxf", 24.0),
        "legacy.dwg": write_unsupported_dwg(root / "legacy.dwg"),
    }
    return files


def materialize_plan_set(root: Path) -> dict[str, Path]:
    """Realistic synthetic architectural set with an explicit ground-truth key."""
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)

    def sheet(name: str, number: str, notes: list[str], **kwargs) -> Path:
        return write_architectural_sheet(root / name, number, notes, **kwargs)

    files = {
        "A000-cover.pdf": sheet(
            "A000-cover.pdf", "A000",
            ["SHEET INDEX", "A000 COVER", "A101 FLOOR PLAN", "A102 DIMENSIONS",
             "A201 GENERAL NOTES", "A202 INTERIOR ELEVATIONS", "A301 CLEAN NOTES",
             "S001 DOOR AND WINDOW SCHEDULE", "A501 STAIR DETAILS (NOT IN THIS SET)"],
            extra=["PROJECT ALPHA RESIDENCE — SYNTHETIC QUALITY CORPUS"],
        ),
        "A101-R3.pdf": sheet(
            "A101-R3.pdf", "A101",
            ["1. BUILDING ALPHA MAIN ROOF AREA IS 5,800 SF.",
             "2. SHEET A101 REVISION 3."],
            extra=["ROOF AREA 5,800 SF", "REV 3"],
        ),
        "A101-R4.pdf": sheet(
            "A101-R4.pdf", "A101",
            ["1. BUILDING ALPHA MAIN ROOF AREA IS 6,100 SF.",
             "2. SHEET A101 REVISION 4 SUPERSEDES REVISION 3."],
            extra=["ROOF AREA 6,100 SF", "REV 4"],
        ),
        "A102-dims.pdf": sheet(
            "A102-dims.pdf", "A102",
            ["10. LIVING ROOM IS 18'-0\" CLEAR IN THE EAST-WEST DIRECTION.",
             "11. LIVING ROOM IS 16'-6\" CLEAR IN THE EAST-WEST DIRECTION.",
             "12. SEE SHEET A201 FOR NOTES."],
            extra=["CONFLICTING DIMENSIONS PLANTED FOR RULES"],
        ),
        "A201-notes.pdf": sheet("A201-notes.pdf", "A201", PLAN_SET_NOTES_A201),
        "A202-rotated.pdf": sheet("A202-rotated.pdf", "A202", PLAN_SET_NOTES_A202, rotation=270),
        "A301-clean.pdf": sheet("A301-clean.pdf", "A301", PLAN_SET_NOTES_CLEAN),
        "A104-scan.pdf": write_unreadable_pdf(root / "A104-scan.pdf"),
        "S001-schedule.pdf": write_vector_pdf(
            root / "S001-schedule.pdf", "S001 DOOR AND WINDOW SCHEDULE",
            "MARK D1 3'-0\" x 6'-8\" HM DOOR. MARK W1 4'-0\" x 5'-0\" ALUM WINDOW. "
            "SCHEDULE IS SYNTHETIC. SHEET S001.",
        ),
        "A103-rcp.pdf": sheet(
            "A103-rcp.pdf", "A103",
            ["1. REFLECTED CEILING PLAN. FINISH GYP BD + 2x4 ACT.",
             "2. SEE E201 FOR LIGHTING TYPES."],
            extra=["RCP"],
        ),
        "E101-power.pdf": sheet(
            "E101-power.pdf", "E101",
            ["1. PANEL LP-1 225A 208Y/120V.",
             "2. SEE G001 FOR EQUIPMENT NOTES."],
            extra=["ELECTRICAL POWER"],
        ),
        "E201-lighting.pdf": write_vector_pdf(
            root / "E201-lighting.pdf", "E201 LIGHTING SCHEDULE",
            "TYPE A 2x4 LED 3500K 4000 LM. TYPE B 6\" DOWNLIGHT 2700K. SHEET E201.",
        ),
        "G001-equipment.pdf": sheet(
            "G001-equipment.pdf", "G001",
            ["20. AHU-1 SUPPLIES 2000 CFM TO THE LIVING ROOM.",
             "21. AHU-1 SUPPLIES 1800 CFM TO THE LIVING ROOM."],
            extra=["EQUIPMENT NOTES — PLANTED CFM CONFLICT"],
        ),
        "C001-site.pdf": sheet(
            "C001-site.pdf", "C001",
            ["1. FRONT SETBACK 25'-0\".",
             "2. SEE A101 FOR BUILDING OUTLINE."],
            extra=["SITE NOTES"],
        ),
        "curves.pdf": write_curve_letter_pdf(root / "curves.pdf"),
        "spec-report.pdf": write_multipage_report(root / "spec-report.pdf"),
        "beam.dxf": write_dxf(root / "beam.dxf", 24.0),
        "legacy.dwg": write_unsupported_dwg(root / "legacy.dwg"),
        "corrupt.pdf": write_corrupt_pdf(root / "corrupt.pdf"),
    }
    (root / "GROUND_TRUTH.json").write_text(
        json.dumps(GROUND_TRUTH_PLAN_SET, indent=2), encoding="utf-8")
    return files
