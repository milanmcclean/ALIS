"""Prove the document-reading parser runs end-to-end and never fabricates.

If sample PDFs exist under data/incoming/, the parser runs on the first of them. Otherwise a
2-page PDF is synthesized — a vector title-block/spaces/callouts page plus an image-only
"blind" page — so BOTH the vector path and the vision-fallback routing are exercised. The
resulting DocumentSet is validated and audited for never-fabricate (no placeholder values; every
value carries provenance; unreadable pages flagged, not guessed).

Run: ALIS_CONFIG=local .venv/bin/python scripts/test_parser.py
"""
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import fitz  # PyMuPDF

from app.parser.extract import extract_document_set
from config.loader import load_config
from schemas.document import DocumentSet

results: dict[str, bool] = {}

_TB_FIELDS = [
    "project_name", "project_address", "parcel_apn", "sheet_number", "sheet_title",
    "document_date", "revision_id", "stamp_present", "designer_org",
]
_PLACEHOLDERS = {"", "n/a", "na", "none", "null", "tbd", "tbc", "xxx", "placeholder", "unknown", "?"}


def _make_synthetic(path: Path) -> None:
    """A 2-page test set: page 1 is a real vector text page; page 2 is image-only (blind)."""
    doc = fitz.open()
    # Page 1 — vector text: title block + spaces + code callouts.
    p1 = doc.new_page(width=612, height=792)
    p1.insert_text(
        (54, 60),
        "PROJECT NAME: Sample Project\n"
        "PROJECT ADDRESS: 100 Example Lane, Sampletown\n"
        "APN: 000-000-000\n"
        "SHEET NUMBER: A-101\n"
        "SHEET TITLE: Area Schedule\n"
        "DATE: 2026-06-01\n"
        "REVISION: 3\n"
        "PREPARED BY: ALIS\n"
        "\n"
        "LIVING ROOM      320 SF\n"
        "KITCHEN          180 SF\n"
        "GARAGE           440 SF\n"
        "\n"
        "FRONT SETBACK: 20'-0\"\n"
        "REAR SETBACK: 15'-0\"\n"
        "BUILDING HEIGHT: 28'-0\"\n"
        "OCCUPANCY: R-3\n"
        "PARKING: 2\n"
        "LOT COVERAGE: 38%\n"
        "STAMP\n",
        fontsize=11,
    )
    # Page 2 — image-only raster, no text layer => detected as blind, routed to vision stub.
    p2 = doc.new_page(width=612, height=792)
    pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 256, 256))
    pix.clear_with(180)
    p2.insert_image(fitz.Rect(80, 80, 520, 520), pixmap=pix)
    doc.save(str(path))
    doc.close()


def _check_pv(pv, where: str) -> bool:
    """A single ProvenancedValue must carry provenance and must not be a placeholder."""
    if pv is None:
        return True
    ok = True
    if getattr(pv, "provenance", None) is None:
        print(f"  [FABRICATION] missing provenance at {where}")
        ok = False
    v = getattr(pv, "value", None)
    if isinstance(v, str) and v.strip().lower() in _PLACEHOLDERS:
        print(f"  [FABRICATION] placeholder value at {where}: {v!r}")
        ok = False
    return ok


def main() -> None:
    incoming = ROOT / "data" / "incoming"
    pdfs = sorted(incoming.glob("*.pdf")) if incoming.exists() else []
    synthetic = not pdfs
    if synthetic:
        # data/incoming is a READ-ONLY mount in production; synthesize into a writable scratch dir.
        # cfg["source_root"] is set to pdfs[0].parent below, so the confinement guard still resolves it.
        sample = Path(tempfile.mkdtemp(prefix="alis_parser_test_")) / "_synthetic_test.pdf"
        _make_synthetic(sample)
        pdfs = [sample]
        print(f"No sample PDFs found; generated synthetic test set: {sample.name}")
    else:
        print(f"Using sample PDF: {pdfs[0].name}")

    # 1. parser imports (reached here => import succeeded)
    results["parser imports"] = True

    # 2. runs on input
    # extract_document_set now REQUIRES cfg for read-only source confinement (commit 911878a). Build a
    # cfg whose source_root is the fixture's own directory so the confinement guard is EXERCISED
    # (not bypassed) and resolves the test PDF. config.local has no source_root (fails closed), so
    # we set it explicitly here — mirroring how production points source_root at the RO corpus.
    cfg = load_config()
    cfg["source_root"] = str(pdfs[0].resolve().parent)
    try:
        ps = extract_document_set(pdfs[0], project_id="brief1-test", cfg=cfg)
        results["runs on input"] = True
    except Exception as e:  # noqa: BLE001
        results["runs on input"] = False
        print(f"parse FAILED: {e}")
        import traceback
        traceback.print_exc()
        _summary()
        sys.exit(1)

    # 3. produces a valid DocumentSet (round-trip through Pydantic)
    try:
        DocumentSet.model_validate(ps.model_dump())
        results["produces valid DocumentSet"] = True
    except Exception as e:  # noqa: BLE001
        results["produces valid DocumentSet"] = False
        print(f"DocumentSet validation FAILED: {e}")

    # 4. never-fabricate respected
    nf_ok = True
    for sh in ps.sheets:
        for f in _TB_FIELDS:
            nf_ok &= _check_pv(getattr(sh.title_block, f), f"{sh.sheet_number}.title_block.{f}")
        for sp in sh.spaces:
            nf_ok &= _check_pv(sp.name, f"{sh.sheet_number}.space.name")
            nf_ok &= _check_pv(sp.area_sqft, f"{sh.sheet_number}.space.area_sqft")
        for c in sh.callouts:
            nf_ok &= _check_pv(c.value, f"{sh.sheet_number}.callout.{c.kind.value}")
    # A blind page must carry NO invented content.
    for sh in ps.sheets:
        if sheet_is_blind(ps, sh.sheet_number):
            if sh.spaces or sh.callouts or any(getattr(sh.title_block, f) for f in _TB_FIELDS):
                print(f"  [FABRICATION] blind page {sh.sheet_number} carries invented content")
                nf_ok = False
    results["never-fabricate respected"] = nf_ok

    # ---- report ----
    s = ps.extraction_summary
    print("\n--- DocumentSet summary ---")
    print(f"project_id          : {ps.project_id}")
    print(f"sheets parsed       : {s.sheets_parsed}")
    print(f"routed to vision    : {s.sheets_via_vision}")
    print(f"flagged unverified  : {s.values_flagged_unverified}")
    for sh in ps.sheets:
        tb_n = sum(1 for f in _TB_FIELDS if getattr(sh.title_block, f))
        print(f"  {sh.sheet_number:>6} [{sh.sheet_type.value:<13}] "
              f"tb_fields={tb_n} spaces={len(sh.spaces)} callouts={len(sh.callouts)} "
              f"{'<vision>' if sheet_is_blind(ps, sh.sheet_number) else ''}")

    # When synthetic, both paths must have fired.
    if synthetic:
        assert s.sheets_via_vision >= 1, "expected a blind page routed to the vision fallback"
        assert s.sheets_parsed >= 2, "expected both pages parsed"

    _summary()
    sys.exit(0 if all(results.values()) else 1)


def sheet_is_blind(ps: DocumentSet, sheet_number: str) -> bool:
    return ps.sheet_index.get(sheet_number) == "requires_vision"


def _summary() -> None:
    print("\n=== test_parser summary ===")
    for k, v in results.items():
        print(f"  [{'PASS' if v else 'FAIL'}] {k}")


if __name__ == "__main__":
    main()
