"""Part C test: submit Jobs of several ApplicationTypes through the orchestrator (in-memory queue,
PC brain) and confirm correct agent routing, ModelTier policy, status transitions, review flagging,
and the health surface. Run under ALIS_CONFIG=local.
"""
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# Synthetic fixtures are written to a writable scratch dir, NOT data/incoming — that path is a
# READ-ONLY mount in production (the corpus drive), so a write there dies with EROFS before any
# app code runs. cfg["source_root"] is pointed here in main() so the read-only source-confinement
# guard (commit 911878a) is still EXERCISED (the fixture IS under source_root), not bypassed.
_WORKDIR = Path(tempfile.mkdtemp(prefix="alis_orch_test_"))

import fitz  # PyMuPDF

from config.loader import load_config
from schemas.common import ModelTier
from schemas.jobs import ApplicationType, Job, JobInput, JobStatus
from schemas.checklist import (ChecklistItem, ComplianceReport, Checklist,
                            RequirementCategory)
from schemas.document import DocumentSet, Sheet, SheetType
from training.rag.ingestion import Point, StubVectorStore

from app.agents.core import Retriever
from app.orchestrator import InMemoryJobQueue, Orchestrator, health

results: dict[str, bool] = {}


def _now():
    return datetime.now(timezone.utc)


def _job(app, *, tier=ModelTier.everyday, files=None, instruction=None, params=None):
    return Job(job_id=f"job-{app.value}", application=app, model_tier=tier,
               input=JobInput(files=files or [], instruction=instruction, parameters=params or {}),
               created_at=_now(), updated_at=_now())


def _retriever():
    s = StubVectorStore()
    s.upsert([Point(id="z::0", vector=[0.0]*768, payload={
        "text": "R-1 zoning requires a 20 foot front yard setback.",
        "source": "sample_notes_R1.txt", "chunk_index": 0, "method": "rag_ingest"})])
    return Retriever(s)


def _synthetic_pdf():
    p = _WORKDIR / "_orch_test.pdf"
    doc = fitz.open(); pg = doc.new_page(width=612, height=792)
    pg.insert_text((54, 60), "PROJECT NAME: Orch House\nSHEET NUMBER: A-101\nLIVING ROOM 250 SF\n",
                   fontsize=11)
    doc.save(str(p)); doc.close()
    return str(p)


def main() -> None:
    cfg = load_config()
    cfg["source_root"] = str(_WORKDIR)  # confine the document_read source to the fixture dir (guard exercised)
    print(f"Environment: {cfg['_environment']}  brain: {cfg['model_name']}")
    orch = Orchestrator(cfg, queue=InMemoryJobQueue(), retriever=_retriever())

    document_set = DocumentSet(project_id="orchproj",
                   sheets=[Sheet(sheet_number="A-101", sheet_type=SheetType.building)],
                   extraction_timestamp=_now())
    checklist = Checklist(
        authority_name="Springfield", authority_id="spr", checklist_type="addition",
        items=[ChecklistItem(requirement_id="R1", description="Arch dwgs",
                             category=RequirementCategory.sheet_required,
                             satisfied_by_sheet_types=[SheetType.civil], mandatory=True)])

    # submit with deliberately "everyday" tiers to prove the orchestrator applies its policy
    jobs = {
        "qa": _job(ApplicationType.general_assist, instruction="What is the R-1 front setback?",
                   params={"mode": "knowledge_qa"}),
        "checklist": _job(ApplicationType.checklist_check,
                       params={"document_set": document_set, "checklist": checklist}),
        "document": _job(ApplicationType.document_read, files=[_synthetic_pdf()]),
    }
    for j in jobs.values():
        orch.submit(j)
    assert orch.queue.pending() == 3
    orch.process_all()

    # 1. routing — result types match the application
    qa_res = orch.get_result(jobs["qa"].job_id)
    checklist_res = orch.get_result(jobs["checklist"].job_id)
    document_res = orch.get_result(jobs["document"].job_id)
    routing_ok = (isinstance(qa_res.output, dict) and isinstance(checklist_res.output, ComplianceReport)
                  and isinstance(document_res.output, DocumentSet))
    results["routes each job to the right agent"] = routing_ok

    # 2. ModelTier policy applied (overrode the submitted 'everyday')
    results["applies ModelTier policy"] = (
        jobs["checklist"].model_tier == ModelTier.heavy
        and jobs["document"].model_tier == ModelTier.vision
        and jobs["qa"].model_tier == ModelTier.everyday)
    print("tiers:", {k: v.model_tier.value for k, v in jobs.items()})

    # 3. status transitions: queued -> running -> terminal; review-flag for a checklist
    statuses = {k: j.status for k, j in jobs.items()}
    print("statuses:", {k: s.value for k, s in statuses.items()})
    transitions_ok = all("running" in j.log and any(s.startswith("status ->") for s in j.log)
                         for j in jobs.values())
    results["status transitions logged"] = transitions_ok
    results["checklist flagged needs_review"] = (
        statuses["checklist"] == JobStatus.needs_review and jobs["checklist"].requires_human_review)
    results["grounded qa completed"] = statuses["qa"] == JobStatus.completed
    results["document_read completed"] = statuses["document"] == JobStatus.completed

    # 4. health surface
    h = health(orch)
    print("health:", h)
    results["health surface sane"] = (
        h["status"] in ("ok", "degraded") and h["queue"]["processed"] == 3
        and h["last_job"] is not None and h["models"]["configured"])

    _summary()
    sys.exit(0 if all(results.values()) else 1)


def _summary():
    print("\n=== test_orchestrator summary ===")
    for k, v in results.items():
        print(f"  [{'PASS' if v else 'FAIL'}] {k}")


if __name__ == "__main__":
    main()
