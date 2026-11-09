"""Part B test: task agents + registry. Confirms the registry resolves every ApplicationType, runs
the PC-runnable agents end to end, and verifies never-fabricate holds.

Most paths are deterministic (no model). One real grounded knowledge-Q&A runs against qwen3-14b;
the never-fabricate no-grounding path uses an injected fake solve so it is deterministic and cheap.
Run under ALIS_CONFIG=local.
"""
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# Synthetic fixtures go to a writable scratch dir, NOT data/incoming (a READ-ONLY mount in
# production — a write there dies with EROFS before any app code). cfg["source_root"] is pointed
# here in main() so the read-only source-confinement guard is still EXERCISED, not bypassed.
_WORKDIR = Path(tempfile.mkdtemp(prefix="alis_task_test_"))

import fitz  # PyMuPDF

from config.loader import load_config
from schemas.common import ModelTier
from schemas.jobs import ApplicationType, Job, JobInput
from schemas.checklist import (
    ChecklistItem, ComplianceReport, Checklist, ItemStatus, RequirementCategory,
)
from schemas.document import DocumentSet, Sheet, SheetType
from training.rag.ingestion import Point, StubVectorStore

from app.agents.core import Retriever
from app.agents.tasks import resolve, supported_applications
from app.agents.tasks.knowledge_qa import KnowledgeQAAgent as _KQA

results: dict[str, bool] = {}


def _now():
    return datetime.now(timezone.utc)


def _job(app: ApplicationType, *, tier=ModelTier.everyday, files=None, instruction=None, params=None):
    return Job(job_id=f"test-{app.value}", application=app, model_tier=tier,
               input=JobInput(files=files or [], instruction=instruction, parameters=params or {}),
               created_at=_now(), updated_at=_now())


def _seeded_retriever():
    store = StubVectorStore()
    store.upsert([Point(id="z::0", vector=[0.0]*768, payload={
        "text": "R-1 zoning requires a 20 foot front yard setback and 28 foot max height.",
        "source": "sample_notes_R1.txt", "chunk_index": 0, "method": "rag_ingest"})])
    return Retriever(store)


def _synthetic_pdf() -> Path:
    p = _WORKDIR / "_task_test.pdf"
    doc = fitz.open()
    page = doc.new_page(width=612, height=792)
    page.insert_text((54, 60),
                     "PROJECT NAME: Task Test House\nSHEET NUMBER: A-101\n"
                     "SHEET TITLE: Floor Plan\nLIVING ROOM 300 SF\nFRONT SETBACK: 20'-0\"\n",
                     fontsize=11)
    doc.save(str(p)); doc.close()
    return p


def main() -> None:
    cfg = load_config()
    cfg["source_root"] = str(_WORKDIR)  # confine the document_read source to the fixture dir (guard exercised)
    print(f"Environment: {cfg['_environment']}  brain: {cfg['model_name']}")

    # 1. registry resolves EVERY ApplicationType
    unresolved = []
    for app in ApplicationType:
        try:
            agent = resolve(app, cfg)
            assert agent is not None
        except Exception as e:  # noqa: BLE001
            unresolved.append((app.value, repr(e)))
    results["registry resolves every ApplicationType"] = not unresolved
    print(f"\nregistry: {len(list(ApplicationType))} application types, "
          f"{len(supported_applications())} mapped, unresolved={unresolved}")

    # 2. checklist_check (deterministic) — satisfied/missing/needs_review, no fabricated evidence
    document_set = DocumentSet(project_id="taskproj",
                   sheets=[Sheet(sheet_number="A-101", sheet_type=SheetType.building),
                           Sheet(sheet_number="S-101", sheet_type=SheetType.structural)],
                   extraction_timestamp=_now())
    checklist = Checklist(
        authority_name="Springfield", authority_id="spr", checklist_type="residential_addition",
        items=[
            ChecklistItem(requirement_id="R1", description="Building drawings",
                          category=RequirementCategory.sheet_required,
                          satisfied_by_sheet_types=[SheetType.building], mandatory=True),
            ChecklistItem(requirement_id="R2", description="Civil/grading plan",
                          category=RequirementCategory.sheet_required,
                          satisfied_by_sheet_types=[SheetType.civil], mandatory=True),
            ChecklistItem(requirement_id="R3", description="Landscape plan",
                          category=RequirementCategory.sheet_required,
                          satisfied_by_sheet_types=[SheetType.landscape], mandatory=False),
        ])
    pc = resolve(ApplicationType.checklist_check, cfg).handle(
        _job(ApplicationType.checklist_check, params={"document_set": document_set, "checklist": checklist}))
    report: ComplianceReport = pc.output
    by_id = {i.requirement_id: i for i in report.items}
    permit_ok = (isinstance(report, ComplianceReport) and pc.requires_human_review
                 and by_id["R1"].status == ItemStatus.satisfied and by_id["R1"].satisfied_by
                 and by_id["R2"].status == ItemStatus.missing and not by_id["R2"].satisfied_by
                 and by_id["R3"].status == ItemStatus.needs_review and not by_id["R3"].satisfied_by)
    results["checklist_check: real evidence, missing not fabricated"] = permit_ok
    print(f"\nchecklist_check summary={report.summary} review={pc.requires_human_review}")

    # 3. document_read (deterministic, vision stub) on a synthetic PDF
    pr = resolve(ApplicationType.document_read, cfg, ).handle(
        _job(ApplicationType.document_read, tier=ModelTier.vision, files=[str(_synthetic_pdf())]))
    plan_out = pr.output
    results["document_read produces a DocumentSet"] = isinstance(plan_out, DocumentSet) and plan_out.sheets != []
    print(f"document_read: {pr.provenance_summary}")

    # 4. knowledge_qa grounded (REAL solve, qwen3-14b) — answer carries sources
    kqa = resolve(ApplicationType.general_assist, cfg, retriever=_seeded_retriever())
    kres = kqa.handle(_job(ApplicationType.general_assist,
                           instruction="What is the R-1 front setback?",
                           params={"mode": "knowledge_qa"}))
    grounded_ok = (isinstance(kres.output, dict) and kres.output.get("sources")
                   and "sample_notes_R1.txt" in str(kres.output["sources"]))
    results["knowledge_qa grounded answer cites source"] = bool(grounded_ok)
    print(f"\nknowledge_qa: {str(kres.output)[:160]}")

    # 5. never-fabricate: no grounding => 'Retrieval found nothing' (deterministic; empty retriever, no LLM)
    kqa_empty = _KQA(cfg, retriever=Retriever(StubVectorStore()))
    decline = kqa_empty.handle(_job(ApplicationType.general_assist,
                                    instruction="What colour is the mayor's car?",
                                    params={"mode": "knowledge_qa"}))
    results["never-fabricate: declines when ungrounded"] = (
        decline.output["answer"].startswith("Retrieval found nothing") and decline.requires_human_review)
    print(f"ungrounded -> {decline.output!r}")

    # 6. rendering_refiner (stub) — contract staged, output pending, flagged
    rr = resolve(ApplicationType.rendering_refinement, cfg).handle(
        _job(ApplicationType.rendering_refinement, tier=ModelTier.image,
             files=["render_src.png"], instruction="photoreal relight",
             params={"refinement_type": "relight"}))
    results["rendering_refiner stages contract, no fabricated output"] = (
        rr.output is not None and rr.output.output_image_ref is None and rr.requires_human_review)
    print(f"rendering: {rr.provenance_summary}")

    # 7. document_markup (stub) — empty MarkupSet, no invented annotations
    pm = resolve(ApplicationType.document_markup, cfg).handle(
        _job(ApplicationType.document_markup, files=["sample.pdf"], params={"project_id": "taskproj"}))
    results["document_markup stages empty contract"] = (
        pm.output is not None and pm.output.annotations == [] and pm.requires_human_review)

    _summary()
    sys.exit(0 if all(results.values()) else 1)


def _summary() -> None:
    print("\n=== test_task_agents summary ===")
    for k, v in results.items():
        print(f"  [{'PASS' if v else 'FAIL'}] {k}")


if __name__ == "__main__":
    main()
