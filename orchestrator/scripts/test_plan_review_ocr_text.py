"""Regression: a scanned/image-only sheet's OCR'd text must survive the save->load round-trip so plan
review can read it. The parser stores the recovered text as Sheet.raw_text; save_document_set keeps it OUT of
the stored document_set (so the merged set stays lean) but preserves it in a side-map that upload_texts reads.

Before the fix, save_document_set stripped raw_text and upload_texts read the stripped document_set, so it
always returned {} — plan review then ran a scanned plan's rule checks on an empty text layer and silently
flagged nothing. Synthetic, content-agnostic.
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.uploads import sessions as S  # noqa: E402
from schemas.document import DocumentSet, Sheet, SheetType  # noqa: E402

PASSED, FAILED = [], []


def check(cond, label):
    (PASSED if cond else FAILED).append(label)
    if not cond:
        print(f"  [FAIL] {label}")


tmp = tempfile.mkdtemp(prefix="alis-planocr-")
cfg = {"vector_store_backend": "stub", "paths": {"uploads": tmp}}
SID = "conv-planocrtest001"
S._update(cfg, SID, lambda rec: rec["uploads"].__setitem__(
    "up-1", {"kind": "pdf", "filename": "plan.pdf", "state": "done"}))

doc = DocumentSet(project_id=SID, extraction_timestamp="2026-11-12T00:00:00Z", sheets=[
    Sheet(sheet_number="A1.0", sheet_type=SheetType.other, raw_text="STAIR 1: 7 RISERS AT 7.5 IN, 11 IN TREADS"),
    Sheet(sheet_number="A2.0", sheet_type=SheetType.other, raw_text="GENERAL NOTE 4 SUPERSEDES NOTE 2 ON A1.0"),
])
ok = S.save_document_set(cfg, SID, "up-1", doc, unread=[])
check(ok is True, "save_document_set persisted the upload")

# the stored document_set stays lean (raw_text excluded) ...
parts = S._read_parts(cfg, SID)
stored = DocumentSet.model_validate(parts["up-1"]["document_set"])
check(all(s.raw_text is None for s in stored.sheets), "stored document_set stays lean (raw_text excluded)")

# ... but the OCR'd text is recoverable for plan review
texts = S.upload_texts(cfg, SID)
check("up-1" in texts, "upload_texts recovers the upload's sheet text (was {} before the fix)")
check(texts.get("up-1", {}).get(1, "").startswith("STAIR 1"), "sheet 1 OCR text present and page-keyed")
check("SUPERSEDES" in texts.get("up-1", {}).get(2, ""), "sheet 2 OCR text present")

total = len(PASSED) + len(FAILED)
print(f"{'FAIL' if FAILED else 'PASS'}: test_plan_review_ocr_text ({len(PASSED)}/{total} passed, {len(FAILED)} failed)")
sys.exit(1 if FAILED else 0)
