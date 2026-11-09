#!/usr/bin/env python3
"""Architectural plan-set benchmark with an explicit ground-truth answer key.

Exercises extraction, synthetic-vector indexing, plan-review *rules*, citation
mapping, finding locations, annotated PDF bytes, and the written report.

Vision model and OCR accuracy are explicitly unverified. The vision adapter used
here is a synthetic empty-problems callback, not a model.
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))
os.environ["PYTHONDONTWRITEBYTECODE"] = "1"

from quality.documents import GROUND_TRUTH_PLAN_SET, materialize_plan_set  # noqa: E402
from quality.ephemeral import (  # noqa: E402
    IsolationError,
    PrerequisiteMissing,
    assert_safe_collection,
    refuse_inherited_live_urls,
    skip_or_fail,
    start_qdrant,
)
from app.agents.tasks.plan_review import PlanReviewAgent, review_path  # noqa: E402
from app.review import plan  # noqa: E402
from app.uploads import sessions  # noqa: E402
from schemas.common import ModelTier  # noqa: E402
from schemas.jobs import Job, JobInput  # noqa: E402
from training.rag.ingestion import Point, QdrantVectorStore  # noqa: E402

FAILED: list[str] = []
DIM = 768


def check(label: str, ok: bool, detail: str = "") -> None:
    if ok:
        print(f"  [PASS] {label}" + (f": {detail}" if detail else ""))
        return
    FAILED.append(label)
    print(f"  [FAIL] {label}" + (f": {detail}" if detail else ""))


def synthetic_vector(text: str, dim: int = DIM) -> list[float]:
    digest = hashlib.sha256(text.encode()).digest()
    values: list[float] = []
    seed = digest
    while len(values) < dim:
        seed = hashlib.sha256(seed).digest()
        values.extend(b / 255.0 for b in seed)
    vec = values[:dim]
    norm = sum(x * x for x in vec) ** 0.5 or 1.0
    return [x / norm for x in vec]


def empty_vision(content, max_tokens):
    """Synthetic adapter. Not a vision model. Returns no suggested problems."""
    return json.dumps({"problems": []})


def extract_text(path: Path) -> str:
    import fitz
    with fitz.open(path) as doc:
        return " ".join(page.get_text() for page in doc)


def main() -> int:
    print("plan-set benchmark — rules + artifact bytes; OCR/vision accuracy unverified")
    with tempfile.TemporaryDirectory(prefix="alis-plan-set-") as tmp:
        tmp = Path(tmp)
        files = materialize_plan_set(tmp / "corpus")
        key = json.loads((tmp / "corpus" / "GROUND_TRUTH.json").read_text())
        check("ground-truth key was written beside the corpus",
              key["project"] == GROUND_TRUTH_PLAN_SET["project"])

        a101_r4 = extract_text(files["A101-R4.pdf"])
        a101_r3 = extract_text(files["A101-R3.pdf"])
        cover = extract_text(files["A000-cover.pdf"])
        schedule = extract_text(files["S001-schedule.pdf"])
        check("vector R4 extracts 6,100 SF", "6,100" in a101_r4)
        check("vector R3 extracts 5,800 SF (revision conflict is in the bytes)", "5,800" in a101_r3)
        check("cover lists the missing A501 reference", "A501" in cover)
        check("schedule extracts door mark D1", "D1" in schedule and "3'-0\"" in schedule)
        check("RCP extracts ACT ceiling finish", "2x4 ACT" in extract_text(files["A103-rcp.pdf"]))
        check("electrical plan extracts panel LP-1 225A", "LP-1 225A" in extract_text(files["E101-power.pdf"]))
        check("lighting schedule extracts TYPE A LED", "TYPE A" in extract_text(files["E201-lighting.pdf"]))
        check("equipment notes plant 2000 vs 1800 CFM",
              "2000 CFM" in extract_text(files["G001-equipment.pdf"])
              and "1800 CFM" in extract_text(files["G001-equipment.pdf"]))
        check("site notes extract 25'-0\" setback", "25'-0" in extract_text(files["C001-site.pdf"]))
        import fitz as _fitz
        spec = _fitz.open(files["spec-report.pdf"])
        check("multi-page report has 5 pages", spec.page_count == 5)
        spec.close()
        curves = extract_text(files["curves.pdf"])
        check("curve-letter page has no body sentence (OCR unverified)",
              "Roof" not in curves and "AHU" not in curves)

        import fitz
        check("raster stand-in has no extractable text (OCR unverified)",
              extract_text(files["A104-scan.pdf"]).strip() == "")

        try:
            fitz.open(files["corrupt.pdf"])
            corrupt_ok = False
        except Exception:
            corrupt_ok = True
        check("corrupt PDF is refused", corrupt_ok)
        check("DWG is not treated as DXF", files["legacy.dwg"].read_bytes()[:6] == b"AC1032")
        dxf = files["beam.dxf"].read_text()
        check("DXF fixture still holds the 24.0 line", "24.0" in dxf)

        def sheet(name: str) -> plan.Sheet:
            return plan.Sheet(name, files[name], 0)

        # Plan-review rules on the notes sheets (ask=None — no vision).
        rules = plan.review([sheet("A201-notes.pdf"), sheet("A202-rotated.pdf")], ask=None)
        issues = " ".join(f.issue for f in rules["findings"])
        check("rules find at least the planted A201/A202 errors",
              len(rules["findings"]) >= key["expected_rule_findings_min"],
              str(len(rules["findings"])))
        check("stair count mismatch is cited from the sheet's own words",
              "17 treads" in issues)
        check("conflicting pool-fence heights are both cited",
              "3'-0" in issues and "5'-0" in issues)
        check("superseded UBC is flagged", "Uniform Building Code" in issues)
        check("missing sheet A501 is a limit, not a silent drop",
              any("A501" in x for x in rules["limits"]))
        check("rules-only run states that only the rules ran",
              any("only the rules ran" in x for x in rules["limits"]))

        dup = plan.review([sheet("A101-R3.pdf"), sheet("A101-R4.pdf")], ask=None)
        check("duplicate sheet identifier A101 is flagged",
              any("also used on an earlier page" in f.issue for f in dup["findings"]),
              str([f.issue for f in dup["findings"]]))

        clean = plan.review([sheet("A301-clean.pdf")], ask=None)
        check("clean sheet produces no rule findings", clean["findings"] == [])

        # Agent path writes the annotated PDF and the written report (synthetic empty vision).
        cfg = {"paths": {"uploads": str(tmp / "uploads")}, "agent_modules": []}
        sid = "conv-plan-set-01"
        pdf_names = ["A000-cover.pdf", "A101-R3.pdf", "A101-R4.pdf", "A102-dims.pdf",
                     "A201-notes.pdf", "A202-rotated.pdf", "A301-clean.pdf", "S001-schedule.pdf"]
        for i, name in enumerate(pdf_names):
            uid = f"up-{i:016d}"
            dest = tmp / "uploads" / sid / uid
            dest.mkdir(parents=True)
            (dest / name).write_bytes(files[name].read_bytes())
            sessions.add_upload(
                cfg,
                SimpleNamespace(session_id=sid, upload_id=uid, filename=name, kind="pdf",
                                size=files[name].stat().st_size, sha256="synthetic"),
                "doc-plan-set",
            )
            sessions.update_upload(cfg, sid, uid, state="indexed")

        now = datetime.now(timezone.utc)
        job = Job(
            job_id="plan-set-job-1", created_at=now, updated_at=now,
            application="plan_review", model_tier=ModelTier.vision,
            input=JobInput(instruction="Review this conversation's plan.",
                           parameters={"session_id": sid}),
        )
        result = PlanReviewAgent(cfg).handle(job, ask=empty_vision)
        out = result.output
        check("agent produces a review report, not a fabricated clean bill",
              result.requires_human_review and out.get("completion_state") in {"complete", "partial"})
        check("report lists every submitted vector sheet",
              out.get("sheets_reviewed", 0) == len(pdf_names), str(out.get("sheets_reviewed")))
        check("findings carry file, sheet, page, and a box",
              all("file" in f and "location" in f and "finding_id" in f for f in out.get("findings", [])))
        check("each finding quotes sheet text or is explicitly unplaced",
              all(f.get("quotes") or not f.get("placed") for f in out.get("findings", [])))

        pdf_path = review_path(cfg, sid, "plan-set-job-1")
        check("annotated PDF exists on disk", pdf_path.is_file())
        raw = pdf_path.read_bytes()
        check("annotated artifact is a PDF by magic bytes", raw[:4] == b"%PDF")
        check("annotated artifact is not an empty stub", len(raw) > 2000)
        with fitz.open(pdf_path) as doc:
            text0 = doc[0].get_text()
            check("written list is the first pages of the artifact",
                  "Plan review" in text0 and "F1." in text0)
            boxes = [a for p in doc for a in (p.annots() or []) if a.type[1] == "Square"]
            placed = [f for f in out["findings"] if f.get("placed")]
            check("one box per placed finding in the actual PDF",
                  len(boxes) == len(placed), f"boxes={len(boxes)} placed={len(placed)}")
            check("each box content names a finding id",
                  all((a.info.get("content") or "").startswith("F") for a in boxes))
            check("page count is list + reviewed sheets",
                  doc.page_count >= len(pdf_names), str(doc.page_count))

        # Index extractable text into disposable Qdrant with synthetic vectors.
        try:
            refuse_inherited_live_urls()
            qdrant = start_qdrant()
        except PrerequisiteMissing as exc:
            skip_or_fail(exc)
            qdrant = None
        except IsolationError as exc:
            check("qdrant isolation", False, str(exc))
            qdrant = None
        if qdrant is not None:
            try:
                assert_safe_collection(qdrant.collection)
                store = QdrantVectorStore(qdrant.url, qdrant.collection, dim=DIM)
                store.ensure_collection(DIM)
                points = []
                for name in pdf_names:
                    text = extract_text(files[name])
                    if not text.strip():
                        continue
                    points.append(Point(
                        id=f"plan-set/{name}",
                        vector=synthetic_vector(text[:400]),
                        payload={"text": text[:800], "source": name, "kind": "synthetic-hash"},
                    ))
                store.upsert(points)
                r4 = extract_text(files["A101-R4.pdf"])
                hits = store.search(synthetic_vector(r4[:400]), k=1)
                payload = (hits[0].payload or {}) if hits else {}
                hit_src = payload.get("source", "")
                hit_text = payload.get("text", "")
                check("exact-hash retrieval returns the R4 sheet, not a neighbor",
                      hit_src == "A101-R4.pdf" and "6,100" in hit_text, f"{hit_src}: {hit_text[:80]}")
                print("[INFO] retrieval used synthetic hash vectors, not Nomic embeddings")
                check("index never opened mcclean_kb",
                      qdrant.collection not in {"mcclean_kb", "alis_kb"})
            finally:
                qdrant.stop()

        print("[INFO] OCR of A104-scan.pdf: unverified (no parse/vision model invoked)")
        print("[INFO] vision suggestions: unverified (synthetic empty adapter)")

    if FAILED:
        print(f"\n{len(FAILED)} plan-set check(s) failed")
        return 1
    print("\n[PASS] architectural plan-set benchmark (rules + artifact bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
