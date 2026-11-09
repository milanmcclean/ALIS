#!/usr/bin/env python3
"""make_sample_document.py — write a small, entirely fictional document set for tests and demos.

Sheets: a cover and index, site data, an area schedule, and general notes with real text layers, plus
one rasterized sheet with no text layer, so the OCR path has something to read. No organization data.

  python scripts/make_sample_document.py out.pdf [--repeat N]
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import fitz

PROJECT = "Project: Sample Project 2026\nAddress: 100 Example Lane, Sampleville\nCompany: Example Studio\nDate: 2026-01-15\n"
SHEETS = [
    ("A0.1", "Cover and Index", "SHEET INDEX\nA1.1 Site Data\nA2.1 Area Schedule\nS1.1 General Notes\nA9.1 Scanned Exhibit\n"),
    ("A1.1", "Site Data", "Front setback: 25\nRear setback: 15\nSide setback: 7\nLot coverage: 38%\nBuilding height: 28\n"
                          "Parking: 2\nThe retaining wall at the north property line is 4 feet tall in reinforced masonry.\n"),
    ("A2.1", "Area Schedule", "LIVING ROOM 420 SF\nKITCHEN 210 SF\nPRIMARY BEDROOM 280 SF\nTotal area: 1450\nOccupancy group: R-3\n"
                           "All bedrooms have egress windows with a 5.7 square foot clear opening.\n"),
    ("S1.1", "General Notes", "Footings bear on undisturbed soil with 1500 psf allowable bearing pressure.\n"
                                 "Shear walls use 15/32 inch plywood with 10d nails at 4 inches on center.\n"),
]
BLIND_TEXT = ["SHEET NO. A9.1", "SHEET TITLE: SCANNED EXHIBIT", "SKYLIGHT CURB DETAIL", "FLASHING WRAPS 6 INCHES UP THE CURB"]


def _text_sheet(doc, number, title, body):
    page = doc.new_page(width=1224, height=792)
    page.insert_text((60, 60), f"Sheet No: {number}\nSheet Title: {title}\n{PROJECT}", fontsize=14)
    page.insert_text((60, 240), body, fontsize=14)
    page.draw_rect(fitz.Rect(20, 20, 1204, 772))


def _blind_sheet(doc):
    """Render a sheet to pixels, then place only the image on a new page: no text layer."""
    src = fitz.open()
    p = src.new_page(width=1224, height=792)
    for i, line in enumerate(BLIND_TEXT):
        p.insert_text((60, 120 + i * 90), line, fontsize=44)
    pix = p.get_pixmap(dpi=150)
    src.close()
    page = doc.new_page(width=1224, height=792)
    page.insert_image(page.rect, pixmap=pix)


def make(path: Path, repeat: int = 1) -> None:
    doc = fitz.open()
    for _ in range(repeat):
        for number, title, body in SHEETS:
            _text_sheet(doc, number, title, body)
    _blind_sheet(doc)
    doc.save(path, deflate=True)
    doc.close()


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("out")
    ap.add_argument("--repeat", type=int, default=1, help="repeat the text sheets, for a larger set")
    a = ap.parse_args()
    make(Path(a.out), a.repeat)
    sys.exit(0)
