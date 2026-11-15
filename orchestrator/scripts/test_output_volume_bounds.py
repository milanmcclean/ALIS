"""What one hostile page can make the system hold: bounded, and said so when a bound is reached.

Reading a page was already bounded in time. This test bounds what the reading yields: a page that is nothing but
label-shaped text must not become one record per match (measured before this bound: one page gave 212,465 callouts
and a 19 MB layout). Each cap that is reached is reported in the sheet's `limitations`, never silently applied,
and an ordinary sheet is read exactly as before.

Every fixture is synthetic. Deterministic; no model, no network.
Run: .venv/bin/python scripts/test_output_volume_bounds.py
"""
from __future__ import annotations

import json
import pickle
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.plan_review import harness  # noqa: E402  (puts the app root on sys.path)

import fitz  # noqa: E402

from app.parser import extract, sheet_layout  # noqa: E402
from app.security import SourceAccessError  # noqa: E402,F401
from schemas.common import ExtractionMethod  # noqa: E402


def _line(text: str, x: float, y: float, size: float = 4.0) -> dict:
    w = len(text) * size * 0.5
    return {"text": text, "size": size, "bbox": (x, y, x + w, y + size), "shown": (x, y, x + w, y + size), "dir": (1.0, 0.0)}


def _hostile_pdf(path: Path, pages: int, rows: int, cols: int) -> None:
    """Pages of nothing but distinct labelled values ("PARKING 1201", "PARKING 1202", ...)."""
    doc = fitz.open()
    n = 1000
    for _ in range(pages):
        page = doc.new_page(width=2592, height=1728)
        writer = fitz.TextWriter(page.rect)
        for row in range(rows):
            for col in range(cols):
                n += 1
                writer.append((20 + col * 100, 12 + row * 6.0), f"PARKING {n}", fontsize=4)
        writer.write_text(page)
    doc.save(path)
    doc.close()


def main() -> None:
    check = harness.Checks("test_output_volume_bounds")

    print("[one page of the layout reading]")
    # 8,000 lines, each with 40 different labelled values: the shape that gave 212,465 callouts.
    lines = [_line((f"L{i:05d} " + " ".join(f"parking {i * 50 + j}" for j in range(40)))[:400], 10, 10 + i * 0.2)
             for i in range(sheet_layout.MAX_LAYOUT_LINES)]
    limits: list = []
    t0 = time.perf_counter()
    measures = sheet_layout.labelled_measures(lines, limits)
    callouts = extract._extract_callouts("", None, "p1", 1, measures=measures, limits=limits)
    dt = time.perf_counter() - t0
    blob = len(pickle.dumps({"measures": measures}))
    check(f"8,000 lines of distinct labelled values: {len(measures)} measures kept (the cap is "
          f"{sheet_layout.MAX_SHEET_MEASURES}), {len(callouts)} callouts, {blob / 1000:.0f} kB, {dt:.2f} s",
          len(measures) <= sheet_layout.MAX_SHEET_MEASURES and len(callouts) <= extract.MAX_SHEET_CALLOUTS
          and blob < 200_000 and dt < 20.0, f"{len(measures)} {len(callouts)} {blob} {dt:.1f}")
    check("the limit says how many were on the page and how many were not kept",
          any("labelled measures written on it" in x and "were not listed or compared" in x for x in limits), limits)
    few = [_line("FRONT SETBACK 25'-0\"", 10, 10), _line("SIDE SETBACK 10'-0\"", 10, 30), _line("SIDE SETBACK 10'-0\"", 300, 30)]
    limits = []
    check("an ordinary sheet is read as before, with no limit recorded",
          [(m["kind"], m["label"], m["value"]) for m in sheet_layout.labelled_measures(few, limits)]
          == [("setback", "FRONT SETBACK", "25'-0\""), ("setback", "SIDE SETBACK", "10'-0\""), ("setback", "SIDE SETBACK", "10'-0\"")]
          and limits == [], limits)

    print("[one page of raw text (OCR, or a page whose layout could not be read)]")
    text = "\n".join(f"PARKING SPACES: {n}" for n in range(1, 50_001))
    limits = []
    t0 = time.perf_counter()
    callouts = extract._extract_callouts(text, None, "p1", 1, method=ExtractionMethod.vision, limits=limits)
    dt = time.perf_counter() - t0
    check(f"50,000 different labelled values in text: {len(callouts)} callouts kept, limit recorded, {dt:.2f} s",
          len(callouts) == extract.MAX_SHEET_CALLOUTS and len(limits) == 1 and "49600 further ones were not listed" in limits[0]
          and dt < 10.0, f"{len(callouts)} {limits} {dt:.1f}")
    text = "\n".join("PARKING SPACES: 2" for _ in range(50_000))
    limits = []
    callouts = extract._extract_callouts(text, None, "p1", 1, method=ExtractionMethod.vision, limits=limits)
    check("the same value 50,000 times is still one callout that counts them, and reaches no cap",
          len(callouts) == 1 and callouts[0].occurrences == 50_000 and limits == [], f"{len(callouts)} {limits}")
    limits = []
    callouts = extract._extract_callouts("SETBACK: " + "1" * 300_000 + "\nBUILDING HEIGHT: 35 FT", None, "p1", 1,
                                         method=ExtractionMethod.vision, limits=limits)
    check("a 300,000-character run after a label is not kept as a measure's value; the real measure beside it is",
          [(c.kind.value, c.value.value) for c in callouts] == [("building_height", "35 FT")]
          and any("were not taken as measures" in x for x in limits), f"{[len(c.value.value) for c in callouts]} {limits}")
    text = "\n".join(f"ROOM {n}   {100 + n % 900} SF" for n in range(20_000))
    limits = []
    spaces = extract._extract_spaces(text, "p1", 1, limits=limits)
    check(f"20,000 room/area lines: {len(spaces)} kept, limit recorded",
          len(spaces) == extract.MAX_SHEET_SPACES and len(limits) == 1 and "19600 of them were not listed" in limits[0], limits)
    limits = []
    tb, found = extract._extract_title_block("PROJECT NAME: " + "A" * 300_000 + "\nSHEET TITLE: SITE PLAN", 1, limits=limits)
    check("a 300,000-character run after a title-block label is not kept as the field; the real field beside it is",
          tb.project_name is None and tb.sheet_title.value == "SITE PLAN" and any("was not taken as the field" in x for x in limits),
          f"{tb.project_name is None} {limits}")
    limits = []
    tb, found = extract._extract_title_block("PROJECT NAME: Example House\nSHEET NO: A-101", 1, limits=limits)
    check("ordinary title-block fields are read as before, with no limit recorded",
          tb.project_name.value == "Example House" and tb.sheet_number.value == "A-101" and limits == [], limits)

    print("[a whole upload: the saved set, the rows, and the bounds across sheets]")
    tmp = Path(tempfile.mkdtemp(prefix="volume-bounds-"))
    pdf = tmp / "hostile-measures.pdf"
    _hostile_pdf(pdf, pages=3, rows=60, cols=20)   # 1,200 distinct values a page, 3,600 in the file
    cfg = harness.config(tmp / "uploads")
    real_set_cap = extract.MAX_SET_CALLOUTS
    extract.MAX_SET_CALLOUTS = 900                 # so the across-sheets bound is reached by a small fixture
    try:
        t0 = time.perf_counter()
        out = harness.ingest(cfg, "conv-volume-bounds-01", pdf)
        dt = time.perf_counter() - t0
    finally:
        extract.MAX_SET_CALLOUTS = real_set_cap
    rows = out["sheets"]
    per_sheet = [len(s["callouts"]) for s in out["document_set"]["sheets"]]
    check(f"3 pages of 1,200 distinct values each: callouts kept per sheet {per_sheet} (page cap {extract.MAX_SHEET_CALLOUTS}, "
          f"file cap set to 900 for this test), in {dt:.1f} s",
          sorted(per_sheet) == [100, 400, 400] and [r["callouts"] for r in rows] == per_sheet, f"{per_sheet} {[r['callouts'] for r in rows]}")
    check("every sheet's row says what was not kept",
          all(any("were not listed or compared" in x for x in r["limitations"]) for r in rows)
          and [any("more than 900 labelled measures across its sheets" in x for x in r["limitations"]) for r in rows]
          == [n == 100 for n in per_sheet],  # sheets finish in any order; the one that met the file's bound says so
          [r["limitations"] for r in rows])
    saved = Path(cfg["paths"]["uploads"]) / "conv-volume-bounds-01" / "document_set.json"
    size = saved.stat().st_size if saved.is_file() else -1
    check(f"the saved document_set.json is {size / 1000:.0f} kB", 0 < size < 1_500_000, size)
    stored = json.loads(saved.read_text()) if size > 0 else {}
    def count(node) -> int:
        if isinstance(node, dict):
            return len(node.get("callouts") or []) + sum(count(v) for k, v in node.items() if k != "callouts")
        return sum(count(v) for v in node) if isinstance(node, list) else 0
    kept = count(stored)
    check("and holds only the callouts that were kept", kept == 900, kept)

    check.finish()


if __name__ == "__main__":
    main()
