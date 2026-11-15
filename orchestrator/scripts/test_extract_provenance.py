"""Regression (parser provenance): a sheet number DERIVED FROM THE FILENAME must be labelled
method=generated, never method=vision.

The case: for a single-page PDF whose title block yields no sheet number, the parser falls back to
the discipline-prefixed token in the filename (`_sheet_number_from_stem`). That value is produced
by a string rule over the filename — NO vision model ran. The pre-fix code stamped it
method=ExtractionMethod.vision on BOTH the vector path and the OCR/vision-recovered path, which
misrepresents a filename-derived value as something a vision model read from the image. The audit
trail (ProvenancedValue.provenance.method) is the never-fabricate contract: a reviewer, a filter,
or an export that trusts method=vision to mean "a model read this off the sheet" was being misled.

The fix labels the filename fallback method=ExtractionMethod.generated ("produced by a rule, not
read from the image") at both call sites, leaving the value, confidence, note and downstream sheet
typing unchanged.

This test drives the REAL parser (fitz-synthesised single-page PDF, no sheet-number label in the
page text, so the filename fallback is the only source of the number) down the vector path and
asserts the provenance is `generated`, not `vision`. Synthetic, content-agnostic.

Red-before-green: run against a tree whose two fallback lines still say method=vision and the
`method is generated` / `method is not vision` assertions FAIL. See the companion evidence note.
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import fitz  # noqa: E402  (PyMuPDF — same dependency the parser itself uses)

from app.parser.extract import extract_document_set  # noqa: E402
from schemas.common import ExtractionMethod  # noqa: E402

PASSED, FAILED = [], []


def check(cond, label):
    (PASSED if cond else FAILED).append(label)
    print(f"  [{'PASS' if cond else 'FAIL'}] {label}")


# --- A single-page PDF with a REAL text layer (-> vector path, never the vision fallback) whose
#     page text carries NO 'SHEET NO.' label, so the title block yields no sheet number and the
#     ONLY possible source of a sheet number is the filename stem. ---
src_root = Path(tempfile.mkdtemp(prefix="alis-extract-prov-"))
pdf_path = src_root / "A101.pdf"  # stem 'A101' -> _sheet_number_from_stem -> 'A101' (discipline A)

doc = fitz.open()
page = doc.new_page()
page.insert_text(
    (72, 72),
    "GENERAL CONSTRUCTION NOTES\n"
    "ALL WORK SHALL CONFORM TO APPLICABLE BUILDING CODES.\n"
    "CONTRACTOR TO VERIFY ALL DIMENSIONS IN FIELD.",
    fontsize=11,
)
doc.save(str(pdf_path))
doc.close()

cfg = {"source_root": str(src_root)}  # fail-closed source confinement; PDF is inside the root
ds = extract_document_set(str(pdf_path), project_id="prov-test", cfg=cfg)

check(len(ds.sheets) == 1, "exactly one sheet parsed from the single-page PDF")
sheet = ds.sheets[0]
sn = sheet.title_block.sheet_number

check(sn is not None, "filename fallback produced a title-block sheet number")
if sn is not None:
    prov = sn.provenance
    check(sn.value == "A101", f"the value is the filename-derived number (got {sn.value!r})")
    # The provenance method.
    check(prov.method == ExtractionMethod.generated,
          f"filename-derived sheet number is method=generated (got {prov.method.value!r})")
    check(prov.method != ExtractionMethod.vision,
          "filename-derived sheet number is NOT labelled method=vision")
    # The value stays usable: note states the real source, typing still follows the number.
    check(prov.note is not None and "filename" in (prov.note or "").lower(),
          "provenance note states the value came from the filename")
    check(sheet.sheet_number == "A101",
          "the sheet's structural id still reflects the recovered number (fix is provenance-only)")

print(f"\n{len(PASSED)} passed, {len(FAILED)} failed")
if FAILED:
    print("FAILED:", "; ".join(FAILED))
    sys.exit(1)
print("[PASS] filename-derived sheet numbers carry method=generated, not vision")
