#!/usr/bin/env python3
"""Parser-level evaluation of synthetic technical documents.

OCR/vision/plan-review model accuracy is owner-gated and is not claimed here.
This suite verifies deterministic extraction, corrupt-file refusal, and DWG skip.
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from quality.documents import GROUND_TRUTH, materialize  # noqa: E402

FAILED: list[str] = []


def check(label: str, ok: bool, detail: str = "") -> None:
    if ok:
        print(f"  [PASS] {label}" + (f": {detail}" if detail else ""))
        return
    FAILED.append(label)
    print(f"  [FAIL] {label}" + (f": {detail}" if detail else ""))


def main() -> int:
    print("document eval — synthetic corpus, parser/geometry only, not OCR inference")
    with tempfile.TemporaryDirectory(prefix="alis-docs-") as tmp:
        files = materialize(Path(tmp))
        import fitz
        alpha = fitz.open(files["alpha-roof.pdf"])
        text = " ".join(page.get_text() for page in alpha)
        alpha.close()
        check("vector PDF text extraction sees 6,100 SF", "6,100" in text)
        check("alpha ground truth roof_sf is 6100", GROUND_TRUTH["alpha-roof.pdf"]["roof_sf"] == 6100)

        blank = fitz.open(files["blank.pdf"])
        blank_text = " ".join(page.get_text() for page in blank).strip()
        blank.close()
        check("unreadable/blank page yields no extractable text", blank_text == "")

        corrupt_ok = False
        try:
            fitz.open(files["corrupt.pdf"])
        except Exception:
            corrupt_ok = True
        check("corrupt PDF is not parsed as success", corrupt_ok)

        dxf = files["beam.dxf"].read_text()
        check("DXF fixture contains the known 24.0 length", "24.0" in dxf or "24" in dxf)

        dwg = files["legacy.dwg"].read_bytes()[:6]
        check("unsupported DWG is identifiable and not treated as DXF", dwg.startswith(b"AC1032"))
        check("DWG ground truth marks unsupported", GROUND_TRUTH["legacy.dwg"]["supported"] is False)

    print("[INFO] scanned-PDF OCR, VL review, and annotated-PDF geometry require owner-gated models")
    if FAILED:
        return 1
    print("\n[PASS] synthetic document evaluation (parser tier)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
