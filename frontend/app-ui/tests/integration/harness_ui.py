"""Disposable BFF for browser-to-BFF tests. Real FastAPI + SQLite; orchestrator transport stubbed.

Start: PYTHONPATH=frontend ALIS_ORCH_TOKEN=test-only-token uv run --project frontend python app-ui/tests/integration/harness.py
Prints READY <port> then serves until SIGTERM.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

os.environ.setdefault("ALIS_ORCH_TOKEN", "test-only-token")
os.environ.setdefault("ALIS_ORCH_URL", "http://127.0.0.1:9")

HERE = Path(__file__).resolve()
SERVER = HERE.parents[2] / "server"
FRONTEND = HERE.parents[3]
WORKFLOW_PROGRESS = json.loads(
    (HERE.parents[1] / "fixtures" / "research-workflow-progress.json").read_text(encoding="utf-8")
)
WORKFLOW_PROGRESS.pop("comment", None)
sys.path.insert(0, str(SERVER))
sys.path.insert(0, str(FRONTEND))

import store  # noqa: E402

store.DB_PATH = Path(tempfile.mkdtemp(prefix="alis-bff-int-")) / "uiapi.db"
store.Store.__init__.__defaults__ = (store.DB_PATH,)

import main  # noqa: E402
import uploads  # noqa: E402
import uvicorn  # noqa: E402

JOBS: dict[str, dict] = {}
RESUMABLE: dict[str, dict] = {}
N = {"n": 0}
U = {"n": 0}
PW = "correct-horse-battery"
CHUNK = 32 * 1024 * 1024


def _submit(application, instruction=None, files=None, parameters=None, tier=None) -> str:
    N["n"] += 1
    job_id = f"job-{N['n']:04d}"
    text = instruction or ""
    if "FAIL_BUSY" in text:
        JOBS[job_id] = {
            "job_id": job_id,
            "status": "failed",
            "requires_human_review": False,
            "provenance_summary": "",
            "failure": {
                "category": "temporary_resource_contention",
                "code": "model_capacity_busy",
                "message": "The shared model capacity is busy. Try again shortly.",
                "retryable": True,
            },
            "result": {"output": None, "detail": None, "log": []},
        }
    elif "FAIL_EXPIRED" in text:
        JOBS[job_id] = {
            "job_id": job_id,
            "status": "completed",
            "requires_human_review": False,
            "provenance_summary": "",
            "failure": None,
            "result": None,
        }
    elif "CITE_SOURCES" in text:
        JOBS[job_id] = {
            "job_id": job_id,
            "status": "completed",
            "requires_human_review": False,
            "provenance_summary": "uploaded document and organization records",
            "failure": None,
            "result": {"output": {
                "answer": "Sheet A1 shows a 25-foot riser run.",
                "citations": [
                    {"scope": "session", "filename": "set.pdf", "page": 1, "sheet": "A1",
                     "note": "uploaded-document: set.pdf p.1 sheet A1"},
                    {"scope": "curated", "filename": "office-notes.md", "relpath": "notes/office-notes.md",
                     "note": "firm record"},
                ],
            }, "detail": None, "log": []},
        }
    elif "PLAN_REVIEW" in text:
        JOBS[job_id] = {
            "job_id": job_id,
            "status": "needs_review",
            "requires_human_review": True,
            "provenance_summary": "rules and vision; for a person to check",
            "failure": None,
            "result": {"output": {
                "files": ["set.pdf"],
                "sheets_submitted": 45,
                "sheets_reviewed": 40,
                "sheets_skipped": 5,
                "completion_state": "partial",
                "coverage_limitations": ["Only the first 40 sheets were reviewed; 5 more weren't."],
                "precise_location_findings": 1,
                "sheet_level_findings": 1,
                "findings": [
                    {"finding_id": "F1", "file": "set.pdf", "page": 1, "sheet": "A1", "placed": True, "issue": "Riser count may not add up."},
                    {"finding_id": "F2", "file": "set.pdf", "page": 3, "sheet": "A3", "placed": False, "issue": "Scanned stair note should be checked."},
                ],
                "limits": ["Only the first 40 sheets were reviewed; 5 more weren't.", "Nothing here was checked against building codes."],
                "summary": "2 possible issue(s) on 40 sheet(s).",
            }, "detail": None, "log": []},
        }
    elif "RACE_FINISH" in text:
        JOBS[job_id] = {
            "job_id": job_id,
            "status": "running",
            "requires_human_review": False,
            "provenance_summary": "",
            "failure": None,
            "result": {"output": None, "detail": None, "log": []},
            "race": True,
            "progress": {"stage": "running", "note": "Calling the model", "goal": "Answer the question"},
        }
    elif "FAIL_ORCH" in text:
        raise RuntimeError("orchestrator unavailable")
    elif "HOLD_OCR" in text:
        JOBS[job_id] = {
            "job_id": job_id,
            "status": "running",
            "requires_human_review": False,
            "provenance_summary": "",
            "failure": None,
            "result": {"output": None, "detail": None, "log": []},
            "progress": {
                "stage": "ocr",
                "note": "Reading scanned sheets",
                "goal": "Make the scans searchable",
                "planning": "Extract text from scans, then index",
                "documents": ["scan.pdf"],
                "steps": [{"label": "Extract", "state": "done"}, {"label": "OCR", "state": "running"}],
                "tools": ["ocr"],
                "human_input": None,
            },
        }
    elif "HOLD_LIFECYCLE" in text:
        JOBS[job_id] = {
            "job_id": job_id,
            "status": "running",
            "requires_human_review": False,
            "provenance_summary": "",
            "failure": None,
            "result": {"output": None, "detail": None, "log": []},
            "progress": {
                "stage": "executing",
                "note": "Running knowledge_qa.",
                "events": [
                    {"stage": "routing", "note": "Selecting the task and model."},
                    {"stage": "executing", "note": "Running knowledge_qa."},
                ],
                "steps": [{"label": "job", "state": "executing"}],
            },
        }
    elif "HOLD_WORKFLOW" in text:
        JOBS[job_id] = {
            "job_id": job_id,
            "status": "running",
            "requires_human_review": False,
            "provenance_summary": "",
            "failure": None,
            "result": {"output": None, "detail": None, "log": []},
            "progress": dict(WORKFLOW_PROGRESS),
        }
    elif "HOLD_LIMITED" in text:
        JOBS[job_id] = {
            "job_id": job_id,
            "status": "running",
            "requires_human_review": False,
            "provenance_summary": "",
            "failure": None,
            "result": {"output": None, "detail": None, "log": []},
            "progress": {"stage": "running", "note": "Calling the model"},
        }
    elif "HOLD" in text:
        JOBS[job_id] = {
            "job_id": job_id,
            "status": "running",
            "requires_human_review": False,
            "provenance_summary": "",
            "failure": None,
            "result": {"output": None, "detail": None, "log": []},
            "progress": {
                "stage": "admission",
                "note": "Waiting for model capacity",
                "goal": "Answer from the uploaded set",
                "documents": ["set.pdf"],
                "steps": [{"label": "Queued", "state": "done"}, {"label": "Waiting for capacity", "state": "running"}],
                "waiting": "Shared model capacity",
            },
        }
    else:
        JOBS[job_id] = {
            "job_id": job_id,
            "status": "completed",
            "requires_human_review": False,
            "provenance_summary": "harness echo",
            "failure": None,
            "result": {"output": f"Heard: {text}", "detail": None, "log": []},
        }
    return job_id


def _status(job_id: str) -> dict:
    job = JOBS.get(job_id) or {"status": "unknown"}
    body = {
        "job_id": job_id,
        "status": job.get("status", "unknown"),
        "requires_human_review": bool(job.get("requires_human_review")),
        "cancel_requested": bool(job.get("cancel_requested")),
    }
    if job.get("progress") is not None:
        body["progress"] = job["progress"]
    return body


def _result(job_id: str) -> dict:
    return JOBS[job_id]


def _cancel(job_id: str) -> dict:
    job = JOBS.get(job_id)
    if not job:
        raise RuntimeError("cancel is not available")
    if job["status"] in ("completed", "needs_review", "failed"):
        return {"job_id": job_id, "state": job["status"], "failure": job.get("failure")}
    if job.get("race"):
        job["cancel_requested"] = True
        job["status"] = "completed"
        job["result"] = {"output": "Finished despite cancellation.", "detail": None, "log": []}
        return {
            "job_id": job_id,
            "state": "requested",
            "interruptible": False,
            "message": "Cancellation was requested. The current step may still finish.",
        }
    job["status"] = "failed"
    job["failure"] = {
        "category": "job_cancelled",
        "code": "job_cancelled",
        "message": "The job was cancelled before it finished.",
        "retryable": False,
    }
    job["result"] = {"output": None, "detail": None, "log": []}
    return {"job_id": job_id, "state": "stopped", "failure": job["failure"]}


# ── Conversation acceptance stubs: realistic long results, all synthetic/fictional ──────────────────────────
# An upload named "<anything>-<N>-sheets.<ext>" is read as an N-sheet drawing set: it reports per-sheet
# progress for a moment, then returns an extraction-shaped result that needs review, as production does.
# Typed instructions: GROUNDED_ANSWER (cited + retrieved-but-unused sources), NOT_FOUND_ANSWER (searched,
# nothing answered), LONG_ANSWER (many paragraphs). A checklist run returns a compliance report.
import re as _re

_SHEET_KINDS = ("floor_plan", "elevation", "section", "detail", "schedule")


def _pv(value):
    return {"value": value, "provenance": {"method": "text_layer", "verification": "verified"}}


def _extraction_rows(filename: str, n: int) -> tuple[list, list]:
    rows, sheets = [], []
    for i in range(1, n + 1):
        number, kind = f"A-{100 + i}", _SHEET_KINDS[i % len(_SHEET_KINDS)]
        title = f"Harbor House level {i} {kind.replace('_', ' ')}"
        unread = n >= 10 and i == n
        rows.append({"page": i, "sheet_number": number, "sheet_title": title, "sheet_type": kind,
                     "method": "ocr" if i % 7 == 0 else "text", "chars": 1200, "chunks": 3,
                     "state": "unread" if unread else "indexed",
                     "note": "This page had no readable text." if unread else None})
        if unread:
            continue
        sheets.append({
            "sheet_number": number,
            "title_block": {"project_name": _pv("Harbor House (fictional)"), "project_address": _pv("1 Example Way"),
                            "revision_id": _pv("Rev 2"), "designer_org": _pv("Example Studio")},
            "spaces": [{"name": _pv(f"Room {i}.{k}"), "area_sqft": _pv(120 + 10 * k)} for k in range(1, 3)],
            "callouts": [{"kind": "keynote", "value": _pv(f"Keynote {i}.{k}: coordinate low-voltage rough-in")}
                         for k in range(1, 4)],
        })
    return rows, sheets


def _extraction_job(job_id: str, filename: str, n: int) -> dict:
    rows, sheets = _extraction_rows(filename, n)
    indexed = sum(1 for r in rows if r["state"] == "indexed")
    progress = {"stage": "complete", "filename": filename, "sheets_total": n, "sheets_done": n,
                "sheets_indexed": indexed, "sheets": rows,
                "summary": f"Read {indexed} of {n} sheets from {filename}."}
    return {
        "job_id": job_id, "status": "needs_review", "requires_human_review": True,
        "provenance_summary": f"extracted from {filename}: {indexed} of {n} sheet(s) indexed; parser: harness",
        "failure": None, "progress": progress, "ready_at": time.time() + 1.2,
        "result": {"output": {"summary": progress["summary"], "filename": filename, "sheets": rows,
                              "document_set": {"filename": filename, "sheets": sheets}},
                   "detail": None, "log": []},
    }


def _compliance_job(job_id: str, checklist_id: str) -> dict:
    statuses = ["satisfied"] * 20 + ["missing"] * 8 + ["needs_review"] * 4
    items = [{"requirement_id": f"LV-{i + 1:02d}", "description": f"Requirement {i + 1} of the coordination checklist",
              "status": st,
              "satisfied_by": ([{"value": f"A-{101 + i % 5}: keynote {i + 1}", "provenance": {"method": "text_layer"}}]
                               if st == "satisfied" else []),
              "reviewer_note": "Not found on any readable sheet." if st == "missing" else None}
             for i, st in enumerate(statuses)]
    return {
        "job_id": job_id, "status": "needs_review", "requires_human_review": True,
        "provenance_summary": f"checklist {checklist_id} against this conversation's documents; rules only",
        "failure": None,
        "result": {"output": {"authority_id": checklist_id, "checklist_title": "Low-Voltage Coordination",
                              "generated_at": "2026-01-01T00:00:00Z", "example": False, "sheets_checked": 5,
                              "items": items, "notes": ["Scanned sheets are matched on OCR text only."]},
                   "detail": None, "log": []},
    }


# Newer-shape results (additive fields from the plan-intelligence work). The older shapes above stay as they
# are, so both are exercised: an upload named "<anything>-<N>-pages-explained.<ext>" is a written document whose
# pages are text pages, each flagged with its reason; PLAN_REVIEW_COVERAGE is a review with per-sheet coverage,
# no findings and a report-only export; PLAN_REVIEW_MARKED has marks added; PLAN_REVIEW_LEGACY_FILE is the old
# shape with an export. The rejected candidate below must never be shown: only its count may be.
_FLAG_MEANING = ("\"Flagged\" counts sheets where the read was limited. It is not a problem found in the document. "
                 "Each flagged sheet carries its reason.")
_FLAG_TEXT = "Text was read, with no title block or labelled measure to list: expected for a written document."


def _explained_job(job_id: str, filename: str, n: int) -> dict:
    flag = {"code": "no_fields_text_page", "message": _FLAG_TEXT}
    rows = [{"page": i, "sheet_number": f"p{i}", "sheet_title": None, "sheet_type": "other", "method": "text",
             "chars": 900, "chunks": 2, "spaces": 0, "callouts": 0, "state": "indexed", "note": None,
             "page_kind": "text", "identified": False, "flags": [flag], "limitations": []} for i in range(1, n + 1)]
    job = _extraction_job(job_id, filename, n)
    summary = f"Read {n} of {n} sheets from {filename}."
    job["progress"].update(sheets=rows, sheets_indexed=n, summary=summary)
    job["result"]["output"] = {
        "summary": summary, "filename": filename, "sheets": rows,
        "document_set": {"filename": filename, "sheets": [{"sheet_number": r["sheet_number"], "flags": [flag]} for r in rows]},
        "flagged": {"count": n, "meaning": _FLAG_MEANING, "by_reason": {"no_fields_text_page": n},
                    "sheets": [{"page": r["page"], "sheet_number": r["sheet_number"], **flag} for r in rows]},
    }
    return job


def _coverage_review(job_id: str, marked: bool) -> dict:
    def check(cid, label, status, examined=0, findings=0, reason=None):
        return {"check": cid, "label": label, "basis": "rule", "scope": "sheet", "status": status,
                "examined": examined, "findings": findings, "reason": reason}
    def sheet(i, number, title, checked, result, checks, limitations=()):
        return {"sheet_index": i, "file": "plan-8-sheets.pdf", "page": i + 1, "sheet": number, "sheet_title": title,
                "category": "architectural", "extraction_method": "text_layer", "indexed": True, "examined": True,
                "checked": checked, "notes_read": 4, "checks": checks, "limitations": list(limitations),
                "result": result, "finding_ids": ["F1"] if result == "findings" else []}
    coverage = [
        sheet(0, "A100", "Site plan", True, "findings" if marked else "no_findings",
              [check("level_elevations", "Level elevations agree", "completed", 2, 1 if marked else 0)]),
        sheet(1, "A201", "Floor plan", True, "no_findings", [check("stair_counts", "Stair counts add up", "nothing_to_check")]),
        sheet(2, "A501", "Details", False, "partly_checked",
              [check("vision_read", "Visual read", "failed", reason="the vision model did not answer")],
              ["The visual read did not complete on this sheet."]),
    ]
    findings = [{"finding_id": "F1", "file": "plan-8-sheets.pdf", "page": 1, "sheet": "A100", "placed": True,
                 "issue": "Lower level elevation differs between two notes."}] if marked else []
    return {
        "job_id": job_id, "status": "needs_review", "requires_human_review": True, "failure": None,
        "provenance_summary": "rules and vision; for a person to check",
        "result": {"output": {
            "files": ["plan-8-sheets.pdf"], "sheets_submitted": 3, "sheets_reviewed": 3, "sheets_skipped": 0,
            "completion_state": "complete", "findings": findings, "limits": ["Nothing here was checked against building codes."],
            "coverage_limitations": [], "precise_location_findings": len(findings), "sheet_level_findings": 0,
            "summary": f"{len(findings)} possible issue(s) on 3 sheet(s) with coverage.",
            "annotated_file": "review.pdf", "export_kind": "annotated_plan" if marked else "report_only",
            "annotations_added": 2 if marked else 0,
            "sheets_indexed": 3, "sheets_examined": 3, "sheets_checked": 2, "sheet_coverage": coverage,
            "not_checked": ["Building-code compliance is not checked.", "Dimensions are not measured from the drawing."],
            "rejected_candidates_count": 3,
            # Three records, to agree with the count above: the orchestrator sends only this list, and the BFF
            # replaces it with its length for a non-admin. A server without that step passes the count through.
            "rejected_candidates": [{"candidate_id": f"C{n}", "file": "plan-8-sheets.pdf", "page": 2, "sheet": "A201",
                                     "sheet_index": 1, "claim": "SECRET_CANDIDATE_CLAIM never shown to a user",
                                     "reason": "not_confirmed", "reason_text": "not confirmed on a second look"}
                                    for n in (1, 2, 3)],
        }, "detail": None, "log": []},
    }


def _ws_c_stub(job_id: str, application, text: str, parameters) -> dict | None:
    explained = _re.match(r"Uploaded (.*?(\d+)-pages-explained\.[A-Za-z]+)$", text) if application == "document_read" else None
    if explained:
        return _explained_job(job_id, explained.group(1), max(1, min(400, int(explained.group(2)))))
    if "PLAN_REVIEW_COVERAGE" in text or "PLAN_REVIEW_MARKED" in text:
        return _coverage_review(job_id, "PLAN_REVIEW_MARKED" in text)
    if "PLAN_REVIEW_LEGACY_FILE" in text:
        return {"job_id": job_id, "status": "needs_review", "requires_human_review": True, "failure": None,
                "provenance_summary": "rules and vision; for a person to check",
                "result": {"output": {"files": ["set.pdf"], "sheets_submitted": 2, "sheets_reviewed": 2, "sheets_skipped": 0,
                                      "completion_state": "complete", "findings": [], "limits": [],
                                      "summary": "Nothing was flagged on 2 sheet(s), older shape.",
                                      "annotated_file": "review.pdf"}, "detail": None, "log": []}}
    upload = _re.match(r"Uploaded (.*?(\d+)-sheets\.[A-Za-z]+)$", text) if application == "document_read" else None
    if upload:
        return _extraction_job(job_id, upload.group(1), max(1, min(400, int(upload.group(2)))))
    if application in ("checklist_check", "checklist_draft") and (parameters or {}).get("checklist_id"):
        return _compliance_job(job_id, parameters["checklist_id"])
    base = {"job_id": job_id, "failure": None}
    if "GROUNDED_ANSWER" in text:
        notes = [f"uploaded-document: set-5-sheets.pdf p.{p} sheet A-10{p}" for p in (1, 2, 3)]
        kb = ["retrieved-from-kb: Archive/example-standards.pdf#chunk4", "retrieved-from-kb: Archive/example-notes.pdf#chunk0"]
        cites = [{"scope": "session", "filename": "set-5-sheets.pdf", "page": p, "sheet": f"A-10{p}",
                  "relpath": "set-5-sheets.pdf", "note": notes[p - 1], "score": 0.8 - p / 20} for p in (1, 2, 3)]
        cites += [{"scope": "curated", "filename": k.split("/")[-1].split("#")[0], "page": None, "sheet": None,
                   "relpath": k.split(": ")[1].split("#")[0], "note": k, "score": 0.4} for k in kb]
        return {**base, "status": "needs_review", "requires_human_review": True,
                "provenance_summary": f"answered from 5 source(s): {notes + kb!r}; model: harness-model",
                "result": {"output": {
                    "answer": (f"The low-voltage riser runs 25 feet on level 1 [src: {notes[0]}]\n"
                               f"The rack room is 140 sq ft [src: {notes[1]}]"),
                    "sources": notes + kb, "citations": cites}, "detail": None, "log": []}}
    if "NOT_FOUND_ANSWER" in text:
        searched = [f"uploaded-document: set-5-sheets.pdf p.{p} sheet A-10{p}" for p in (1, 2)] + \
                   ["retrieved-from-kb: Archive/example-standards.pdf#chunk9"]
        return {**base, "status": "needs_review", "requires_human_review": True,
                "provenance_summary": "not found: 3 passage(s) searched, none answered this; model: harness-model",
                "result": {"output": {"answer": "Retrieval found nothing in the uploaded documents or the organization's "
                                                "records that answers this, so there is no grounded answer.",
                                      "sources": [], "citations": [], "searched": searched}, "detail": None, "log": []}}
    if "LONG_ANSWER" in text:
        body = "\n\n".join(f"Paragraph {i}: a fictional finding about level {i} of Harbor House, written long enough "
                           "to wrap across the reading column more than once." for i in range(1, 41))
        return {**base, "status": "completed", "requires_human_review": False, "provenance_summary": "harness long answer",
                "result": {"output": body + "\n\nEND_OF_LONG_ANSWER", "detail": None, "log": []}}
    return None


_plain_submit, _plain_status = _submit, _status


def _submit(application, instruction=None, files=None, parameters=None, tier=None) -> str:  # noqa: F811
    special = _ws_c_stub(f"job-{N['n'] + 1:04d}", application, instruction or "", parameters)
    if special is None and application == "plan_review" and "PLAN_REVIEW" not in (instruction or ""):
        # a review run from the Plan Review panel returns the same findings fixture as a typed PLAN_REVIEW
        return _plain_submit(application, instruction=f"PLAN_REVIEW {instruction or ''}", files=files, parameters=parameters, tier=tier)
    if special is None:
        return _plain_submit(application, instruction=instruction, files=files, parameters=parameters, tier=tier)
    N["n"] += 1
    JOBS[special["job_id"]] = special
    return special["job_id"]


def _status(job_id: str) -> dict:  # noqa: F811
    job = JOBS.get(job_id) or {}
    if job.get("ready_at") and time.time() < job["ready_at"]:
        full = job["progress"]
        half = max(1, len(full["sheets"]) // 2)
        return {"job_id": job_id, "status": "running", "requires_human_review": False, "cancel_requested": False,
                "progress": {**full, "stage": "extracting", "sheets_done": half,
                             "sheets_indexed": sum(1 for r in full["sheets"][:half] if r["state"] == "indexed"),
                             "sheets": full["sheets"][:half]}}
    return _plain_status(job_id)


async def _begin(_url, *, session_id, filename, total, sha256=None):
    U["n"] += 1
    uid = f"up-{U['n']:04d}"
    RESUMABLE[uid] = {"total": total, "received": 0, "filename": filename, "session_id": session_id,
                      "chunk_size": CHUNK, "sha256": sha256 or ("a" * 64)}
    return {"upload_id": uid, "total": total, "received": 0, "chunk_size": CHUNK, "filename": filename}


async def _chunk(_url, upload_id, offset, stream, *, content_length=None, chunk_sha256=None):
    rec = RESUMABLE[upload_id]
    n = 0
    async for part in stream:
        n += len(part)
    if offset != rec["received"]:
        raise uploads.Refused(409, "offset does not match bytes received")
    rec["received"] = offset + n
    return {"upload_id": upload_id, "received": rec["received"], "total": rec["total"], "chunk_size": rec["chunk_size"]}


async def _resumable_status(_url, upload_id):
    rec = RESUMABLE[upload_id]
    return {"upload_id": upload_id, "received": rec["received"], "total": rec["total"], "chunk_size": rec["chunk_size"]}


async def _complete(_url, upload_id):
    rec = RESUMABLE[upload_id]
    job_id = _submit("document_read", instruction=f"Uploaded {rec['filename']}")
    return {"job_id": job_id, "upload_id": upload_id, "filename": rec["filename"],
            "size": rec["total"], "sha256": rec["sha256"]}


async def _discard(_url, upload_id):
    RESUMABLE.pop(upload_id, None)
    return {"ok": True}


main.gateway.submit_job = _submit
main.gateway.status = _status
main.gateway.result = _result
main.gateway.cancel = _cancel
main.gateway.health = lambda: {
    "status": "ok",
    "mode": "harness",
    "queue": {"pending": 0, "processed": N["n"], "statuses": {"queued": 0, "running": 0, "completed": 0, "failed": 0}},
}
main.gateway.capabilities = lambda: {"modes": []}
main.gateway.checklists = lambda: {"checklists": [], "errors": []}
uploads.node_models = lambda _url: {
    "models": [
        {"name": "qwen3:30b-a3b-instruct-2507-q8_0", "parameters": "30B", "size_gb": 32.0, "loaded": False,
         "fits_now": True, "fits_ever": True, "vision": False, "last_load_seconds": None},
        {"name": "qwen3-vl:32b-instruct-q8_0", "parameters": "32B", "size_gb": 35.0, "loaded": False,
         "fits_now": True, "fits_ever": True, "vision": True, "last_load_seconds": None},
    ],
    "default": "qwen3:30b-a3b-instruct-2507-q8_0",
    "memory_total_gb": 121.7,
    "memory_available_gb": 40.0,
    "routing": {
        "everyday": {"tier": "everyday", "model": "qwen3:30b-a3b-instruct-2507-q8_0", "service": "ollama",
                     "installed": True, "available": True, "resident": False, "state": "available"},
        "heavy": {"tier": "heavy", "model": "nemotron-120b", "service": "vllm",
                  "installed": None, "available": False, "resident": False, "state": "not_running"},
        "vision": {"tier": "vision", "model": "qwen3-vl:32b-instruct-q8_0", "service": "ollama",
                   "installed": True, "available": True, "resident": False, "state": "available"},
    },
}
uploads.node_load_model = lambda _url, name: {"seconds": 0.1, "already_loaded": True, "model": name}
uploads.resumable_begin = _begin
uploads.resumable_chunk = _chunk
uploads.resumable_status = _resumable_status
uploads.resumable_complete = _complete
uploads.resumable_discard = _discard

# acceptance: a deployment catalog (one 32-requirement deployment checklist beside the shipped example)
main.gateway.checklists = lambda: {"checklists": [
    {"checklist_id": "lowvoltage-coordination", "title": "Low-Voltage Coordination",
     "description": "Low-voltage coordination deliverables", "example": False, "requirements": 32, "source": "deployment"},
    {"checklist_id": "example_document_package_review", "title": "Example document package review",
     "description": "An example", "example": True, "requirements": 7, "source": "shipped"},
], "errors": []}


async def _forward(_url, body, *, session_id, filename, content_length=None, client_sha256=None):
    n = 0
    async for part in body:
        n += len(part)
    U["n"] += 1
    job_id = _submit("document_read", instruction=f"Uploaded {filename}")
    return {"job_id": job_id, "upload_id": f"up-{U['n']:04d}", "filename": filename, "size": n, "sha256": client_sha256 or ("b" * 64)}


uploads.forward = _forward
S = main.store
S.create_user("ann", PW, email="ann@example.com", display_name="Ann")
S.create_user("ben", PW, email="ben@example.com", display_name="Ben")
S.create_user("admin", PW, email="admin@example.com", display_name="Admin", role="admin")

PORT = int(os.environ.get("ALIS_HARNESS_PORT", "18250"))
config = uvicorn.Config(main.app, host="127.0.0.1", port=PORT, log_level="warning")
server = uvicorn.Server(config)
thread = threading.Thread(target=server.run, daemon=True)
thread.start()
deadline = time.time() + 20
while not getattr(server, "started", False):
    if time.time() > deadline:
        raise SystemExit("harness did not bind")
    time.sleep(0.05)
print(f"READY {PORT}", flush=True)
thread.join()
