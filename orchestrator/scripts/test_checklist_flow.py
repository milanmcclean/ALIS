#!/usr/bin/env python
"""test_checklist_flow.py — the checklist module end to end, through a real server over a real socket.

Runs the REAL app under uvicorn with a throwaway config: stub vector store, hash embeddings, in-memory
queue, stub vision. Documents go through the real upload pipeline, so every result comes from a really
extracted DocumentSet. The only stand-ins are a heavy-model endpoint, which holds a session in "still
reading", and a fake LLM for the narrative. The checklist files marked as fixtures below exist only here.

PASS criteria:
  1. GET /checklists needs the token, lists the one labelled example and a deployment's own, and reports a bad file.
  2. A session still being read gets a plain answer and a review flag, not a report from a partial set.
  3. Once read, a job gets satisfied, missing, and needs-review items with evidence from the real extraction.
  4. The saved set sits beside the manifest without raw text. A second upload merges in, and discarding it takes it out.
  5. An unknown checklist is refused. No checklist, no documents, and nothing readable each say so.
  6. Dropping a session removes the saved set, and a late save can't bring it back.
  7. A ComplianceReport always requires review, whatever a caller asks.
  8. Requested narrative text is returned marked unverified, and a failed draft leaves the report standing.
  9. The BFF's text rendering of a real report reads as text, not JSON.
"""
from __future__ import annotations

import importlib.util
import json
import os
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import fitz
import requests

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from make_sample_document import make as make_document  # noqa: E402


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


PORT = free_port()
BASE = f"http://127.0.0.1:{PORT}"
TOKEN = secrets.token_urlsafe(32)
AUTH = {"Authorization": f"Bearer {TOKEN}"}
EXAMPLE = "example_document_package_review"
FIXTURE = "fixture_sheet_types"
PASS = True


def check(label, ok, detail=""):
    global PASS
    PASS = PASS and bool(ok)
    print(f"  [{'PASS' if ok else 'FAIL'}] {label}" + (f": {detail}" if detail and not ok else ""))


# A stand-in heavy-model endpoint. While anything answers there, the pipeline holds OCR, which is a real way
# to keep a session "still reading" for as long as the test needs. Closing it lets the read finish.
class Guard(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *_a):
        pass


guard = ThreadingHTTPServer(("127.0.0.1", 0), Guard)
threading.Thread(target=guard.serve_forever, daemon=True).start()


def upload(data, name, sid):
    return requests.post(f"{BASE}/uploads", params={"session_id": sid, "filename": name}, data=data, headers=AUTH, timeout=60)


def job_status(job_id):
    return requests.get(f"{BASE}/jobs/{job_id}/status", headers=AUTH, timeout=10).json()


def wait_done(job_id, timeout=120):
    end = time.time() + timeout
    while time.time() < end:
        s = job_status(job_id)
        if s["status"] in ("completed", "needs_review", "failed"):
            return s
        time.sleep(0.05)
    raise SystemExit(f"job {job_id} did not finish: {s}")


def wait_for(cond, label, timeout=60):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.05)
    raise SystemExit(f"timed out waiting for: {label}")


def submit(application, **parameters):
    now = datetime.now(timezone.utc).isoformat()
    return requests.post(f"{BASE}/jobs", headers=AUTH, timeout=30, json={
        "job_id": f"job-{secrets.token_hex(5)}", "application": application, "model_tier": "heavy",
        "input": {"parameters": parameters, "instruction": "Check the documents"}, "created_at": now, "updated_at": now})


def run_job(application="checklist_check", **parameters):
    r = submit(application, **parameters)
    assert r.status_code == 202, r.text
    wait_done(r.json()["job_id"])
    return requests.get(f"{BASE}/jobs/{r.json()['job_id']}/result", headers=AUTH, timeout=30).json()


def by_id(res):
    return {i["requirement_id"]: i for i in res["result"]["output"]["items"]}


def load_renderer():
    path = ROOT.parent / "frontend" / "app-ui" / "server" / "reports.py"
    spec = importlib.util.spec_from_file_location("bff_reports", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


print("=== test_checklist_flow ===")
tmp = Path(tempfile.mkdtemp(prefix="alis-checklist-test-"))
spool = tmp / "spool"
deployment = tmp / "deployment"
deployment.mkdir()
# Test fixtures, standing in for a deployment's own files: one good, and one for each way a file can be refused.
(deployment / "fixture.json").write_text(json.dumps({
    "checklist_id": FIXTURE, "title": "Test fixture: sheet types", "authority_name": "Test fixture", "authority_id": "fixture",
    "checklist_type": "fixture", "items": [
        {"requirement_id": "FX-1", "description": "Has a structural sheet", "category": "sheet_required",
         "satisfied_by_sheet_types": ["structural"]},
        {"requirement_id": "FX-2", "description": "Has an electrical sheet", "category": "sheet_required",
         "satisfied_by_sheet_types": ["electrical"]},
        {"requirement_id": "FX-3", "description": "Has a sheet of the placeholder type", "category": "sheet_required",
         "satisfied_by_sheet_types": ["other"]},
        {"requirement_id": "FX-4", "description": "Signed by hand", "category": "form_required"},
    ]}))
(deployment / "bad_field.yaml").write_text(
    "checklist_id: bad_field\ntitle: Bad\nauthority_name: x\nauthority_id: x\nchecklist_type: x\nitems:\n"
    "  - {requirement_id: A, description: A, category: other, satisfied_by_fields: [no_such_field]}\n")
(deployment / "broken.yaml").write_text("items: [unterminated\n")
(deployment / "z_duplicate.yaml").write_text(
    f"checklist_id: {FIXTURE}\ntitle: Twin\nauthority_name: x\nauthority_id: x\nchecklist_type: x\n"
    "items:\n  - {requirement_id: A, description: A, category: other}\n")
(deployment / "ignored.txt").write_text("not a checklist file at all")

env_name = f"checklisttest{os.getpid()}"
cfg_path = ROOT / "config" / f"config.{env_name}.yaml"
cfg_path.write_text(f"""environment: {env_name}
source_root: "{tmp}"
model_endpoint: "http://127.0.0.1:9/v1"
startup_ready_timeout_s: 0   # a throwaway environment never waits on this dead model endpoint
model_name: "none"
embedding_backend: "hash"
embedding_dim: 768
vector_store_backend: "stub"
vision_backend: "stub"
queue_backend: "memory"
rag_min_score: 0.05
secrets_path: "{tmp}/none.env"
checklists_dir: "{deployment}"
paths:
  uploads: "{spool}"
  logs: "{tmp}/logs"
service_auth:
  auth_fail_max: 50
  auth_fail_window_s: 60
  job_submit_max: 500
  job_submit_window_s: 60
  read_max: 100000
  read_window_s: 60
  health_max: 60
  health_window_s: 60
upload:
  max_bytes: 3000000
  disk_reserve_bytes: 0
  extract_workers: 2
  vllm_guard_endpoint: "http://127.0.0.1:{guard.server_port}/v1"
  vllm_guard_wait_s: 120
  vllm_guard_poll_s: 0.1
""")
os.environ.update(ALIS_CONFIG=env_name, ALIS_ORCH_TOKEN=TOKEN)
env = {**os.environ, "PYTHONPATH": str(ROOT)}
env.pop("ALIS_DEBUG", None)
server = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.server.main:app", "--host", "127.0.0.1",
                           "--port", str(PORT), "--log-level", "warning"], cwd=ROOT, env=env,
                          stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
try:
    for _ in range(80):
        try:
            requests.get(f"{BASE}/health", headers=AUTH, timeout=2)
            break
        except Exception:
            time.sleep(0.25)
    else:
        raise SystemExit("server did not start: " + server.stderr.read().decode()[-800:])

    # The same code, in this process, over the same spool the server writes.
    from app import checklists  # noqa: E402
    from app.agents.core import solve as core_solve  # noqa: E402
    from app.agents.core.base import CompletionResult  # noqa: E402
    from app.agents.tasks import ChecklistDrafterAgent, check_compliance  # noqa: E402
    from app.uploads import sessions  # noqa: E402
    from config.loader import load_config  # noqa: E402
    from schemas.checklist import Checklist, ChecklistItem, ComplianceReport, RequirementCategory  # noqa: E402
    from schemas.common import ModelTier  # noqa: E402
    from schemas.document import DocumentSet, Sheet, SheetType  # noqa: E402
    from schemas.jobs import ApplicationType, Job, JobInput  # noqa: E402
    cfg = load_config()
    render = load_renderer()

    sample_path = tmp / "sample.pdf"
    make_document(sample_path)
    sample = sample_path.read_bytes()
    second_doc = fitz.open()
    second_doc.new_page().insert_text((60, 60), "Sheet No: C1.1\nSheet Title: Change Record\nRevision: C\n", fontsize=12)
    second = second_doc.tobytes()
    second_doc.close()

    print("[1] listing")
    check("GET /checklists without a token -> 401", requests.get(f"{BASE}/checklists", timeout=10).status_code == 401)
    listing = requests.get(f"{BASE}/checklists", headers=AUTH, timeout=10).json()
    rows = {c["checklist_id"]: c for c in listing["checklists"]}
    shipped = [c for c in listing["checklists"] if c["source"] == "shipped"]
    check("exactly one checklist ships", [c["checklist_id"] for c in shipped] == [EXAMPLE], str(shipped))
    check("and it's labelled as an example", shipped[0]["example"] is True and shipped[0]["title"] == "Example document package review")
    check("a deployment directory adds its own", rows[FIXTURE]["source"] == "deployment" and rows[FIXTURE]["requirements"] == 4)
    check("real checklists list ahead of examples", listing["checklists"][-1]["checklist_id"] == EXAMPLE)
    refused = {e["file"]: e["error"] for e in listing["errors"]}
    check("an unknown field is refused and reported", "no_such_field" in refused.get("bad_field.yaml", ""), str(refused))
    check("a file that won't parse is refused and reported", "broken.yaml" in refused, str(refused))
    check("a duplicate id is refused, not silently replaced", "already in use" in refused.get("z_duplicate.yaml", ""), str(refused))
    check("other file types are ignored", "ignored.txt" not in refused)
    check("a refusal doesn't reveal the deployment's path", str(deployment) not in json.dumps(listing))

    print("[2] a session still being read")
    SID = "conv-checklist0001"
    ack = upload(sample, "sample.pdf", SID).json()
    wait_for(lambda: job_status(ack["job_id"]).get("progress", {}).get("stage") == "waiting_for_gpu"
             and job_status(ack["job_id"])["progress"]["sheets_indexed"] == 4, "four sheets read, OCR held")
    res = run_job(session_id=SID, checklist_id=EXAMPLE)
    output = res["result"]["output"]
    check("it says so plainly", "still being read" in output["summary"] and "wasn't run" in output["summary"], str(output))
    check("with no report from the partial set", "items" not in output)
    check("and it's flagged for review", res["requires_human_review"] and res["status"] == "needs_review", res["status"])
    check("the provenance states the coverage", "Partial" in (res["provenance_summary"] or ""), str(res["provenance_summary"]))
    saved = spool / SID / "document_set.json"
    check("no set is saved until the upload has been read", not saved.exists())
    guard.shutdown()
    guard.server_close()
    wait_done(ack["job_id"])

    print("[3] the report, from the real extraction")
    check("the set is saved beside the manifest", saved.is_file() and (spool / SID / "session.json").is_file())
    text = saved.read_text()
    check("without raw text", "Footings bear" not in text and "retaining wall" not in text)
    check("and it isn't a copy of the spool's text field", all(s.get("raw_text") is None
          for part in json.loads(text)["uploads"].values() for s in part["document_set"]["sheets"]))
    res = run_job(session_id=SID, checklist_id=EXAMPLE)
    report = res["result"]["output"]
    items = by_id(res)
    check("a report comes back, flagged", res["status"] == "needs_review" and res["requires_human_review"] and report["requires_human_review"])
    check("cover sheet satisfied, from the extracted title", items["EX-1"]["status"] == "satisfied"
          and any('sheet A0.1 "Cover and Index"' == e["value"] for e in items["EX-1"]["satisfied_by"]), str(items["EX-1"]))
    check("general notes satisfied, from the extracted title", items["EX-2"]["status"] == "satisfied"
          and any("S1.1" in e["value"] for e in items["EX-2"]["satisfied_by"]), str(items["EX-2"]))
    values = " | ".join(e["value"] for e in items["EX-4"]["satisfied_by"])
    check("title-block fields satisfied, with the values actually read",
          items["EX-4"]["status"] == "satisfied" and all(v in values for v in ("Sample Project 2026", "100 Example Lane", "2026-01-15")), values)
    check("evidence keeps its real provenance", all(e["provenance"]["method"] == "vector" and e["provenance"]["source_sheet"]
          for e in items["EX-4"]["satisfied_by"]), str(items["EX-4"]["satisfied_by"])[:300])
    check("a revision the document doesn't have is missing, with nothing invented",
          items["EX-6"]["status"] == "missing" and items["EX-6"]["satisfied_by"] == [] and items["EX-6"]["confidence"] == 0.0, str(items["EX-6"]))
    check("the gap says an unread sheet may hold it", "couldn't be read" in items["EX-6"]["reviewer_note"], items["EX-6"]["reviewer_note"])
    check("an optional item not found needs review", items["EX-7"]["status"] == "needs_review")
    check("the report names its checklist, as an example", report["checklist_id"] == EXAMPLE and report["example"] is True)
    check("the unread sheet is stated", report["sheets_checked"] == 4 and any("Not read" in n and "p5" in n and "sample.pdf" in n for n in report["notes"]), str(report["notes"]))
    check("the provenance states partial coverage", "4 of 5" in res["provenance_summary"], res["provenance_summary"])
    check("no narrative was asked for, so there's none", report["narrative"] is None)

    fixture = by_id(run_job(session_id=SID, checklist_id=FIXTURE))
    check("sheet types work: a type present is satisfied", fixture["FX-1"]["status"] == "satisfied"
          and "S1.1" in fixture["FX-1"]["satisfied_by"][0]["value"], str(fixture["FX-1"]))
    check("and a type absent is missing", fixture["FX-2"]["status"] == "missing")
    check("an unread sheet's placeholder type is not evidence", fixture["FX-3"]["status"] == "missing"
          and fixture["FX-3"]["satisfied_by"] == [], str(fixture["FX-3"]))
    check("a requirement extraction can't speak to goes to a person", fixture["FX-4"]["status"] == "needs_review", str(fixture["FX-4"]))

    print("[4] several uploads in one session")
    ack2 = upload(second, "change-record.pdf", SID).json()
    wait_done(ack2["job_id"])
    res = run_job(session_id=SID, checklist_id=EXAMPLE)
    check("a second upload merges in: its revision now satisfies the item", by_id(res)["EX-6"]["status"] == "satisfied"
          and "C (sheet C1.1)" in by_id(res)["EX-6"]["satisfied_by"][0]["value"], str(by_id(res)["EX-6"]))
    check("what the first upload supplied still counts", by_id(res)["EX-1"]["status"] == "satisfied" and res["result"]["output"]["sheets_checked"] == 5)
    merged = sessions.documents(cfg, SID)["document_set"]
    check("the merged set is a valid DocumentSet of every sheet", isinstance(merged, DocumentSet) and len(merged.sheets) == 6
          and merged.project_id == SID and merged.extraction_summary.sheets_parsed == 6, str(merged.extraction_summary))
    requests.delete(f"{BASE}/uploads/{ack2['upload_id']}", params={"session_id": SID}, headers=AUTH, timeout=30)
    res = run_job(session_id=SID, checklist_id=EXAMPLE)
    check("discarding it takes its sheets back out", by_id(res)["EX-6"]["status"] == "missing" and res["result"]["output"]["sheets_checked"] == 4)
    bad = upload(b"%PDF-1.7\nthis is not really a pdf", "damaged.pdf", SID).json()
    wait_done(bad["job_id"])
    res = run_job(session_id=SID, checklist_id=EXAMPLE)
    check("a file that couldn't be read is stated in the report", any("damaged.pdf" in n for n in res["result"]["output"]["notes"]),
          str(res["result"]["output"]["notes"]))
    requests.delete(f"{BASE}/uploads/{bad['upload_id']}", params={"session_id": SID}, headers=AUTH, timeout=30)

    print("[5] refusals")
    r = submit("checklist_check", session_id=SID, checklist_id="no_such_checklist")
    check("an unknown checklist is refused at submission", r.status_code == 422 and "no_such_checklist" in r.text, r.text)
    r = submit("checklist_draft", session_id=SID, checklist_id="../../../etc/passwd")
    check("a path is just an unknown id", r.status_code == 422, r.text)
    r = submit("checklist_check", session_id=SID, checklist_id=["a"])
    check("as is anything that isn't a string", r.status_code == 422, r.text)

    def agent_job(application=ApplicationType.checklist_check, **parameters):
        now = datetime.now(timezone.utc)
        return Job(job_id="in-process", application=application, model_tier=ModelTier.heavy, created_at=now, updated_at=now,
                   input=JobInput(parameters=parameters, instruction="Check the documents"))

    def agent_result(solve=None, application=ApplicationType.checklist_check, **parameters):
        agent = ChecklistDrafterAgent(cfg, solve=solve) if solve else ChecklistDrafterAgent(cfg)
        return agent.handle(agent_job(application, **parameters))

    r = agent_result(session_id=SID, checklist_id="no_such_checklist")
    check("and by the agent, if a job gets that far", "no checklist called" in r.output["summary"] and r.requires_human_review)
    res = run_job(session_id=SID)
    check("no checklist chosen says so, flagged", "No checklist was chosen" in res["result"]["output"]["summary"] and res["requires_human_review"])
    res = run_job(checklist_id=EXAMPLE)
    check("no document set says so, flagged", "no document set" in res["result"]["output"]["summary"] and res["requires_human_review"])
    res = run_job(checklist_id=EXAMPLE, session_id="conv-neverheardof1")
    check("an unknown session says the same", "no document set" in res["result"]["output"]["summary"] and res["requires_human_review"])
    dwg_sid = "conv-checklistdwg1"
    wait_done(upload(b"AC1032" + os.urandom(4000), "model.dwg", dwg_sid).json()["job_id"])
    res = run_job(session_id=dwg_sid, checklist_id=EXAMPLE)
    out = res["result"]["output"]
    check("nothing readable gets no report, and says why", "items" not in out and "could be checked" in out["summary"]
          and "DWG" in out["summary"] and res["requires_human_review"], str(out))

    print("[6] dropping a session")
    DROP = "conv-checklistdrop"
    wait_done(upload(sample, "sample.pdf", DROP).json()["job_id"])
    dropped = spool / DROP / "document_set.json"
    check("the set is saved", dropped.is_file())
    check("DELETE /sessions -> 200", requests.delete(f"{BASE}/sessions/{DROP}", headers=AUTH, timeout=30).status_code == 200)
    check("the saved set is gone with it", not dropped.exists() and not (spool / DROP).exists())
    check("a checklist then finds no document set", "no document set" in run_job(session_id=DROP, checklist_id=EXAMPLE)["result"]["output"]["summary"])
    late = DocumentSet(project_id="x", sheets=[], extraction_timestamp=datetime.now())
    check("a late save can't bring it back", sessions.save_document_set(cfg, DROP, "up-late", late, []) is False and not (spool / DROP).exists())

    print("[7] review is not optional")
    now = datetime.now(timezone.utc)
    check("a report refuses to be told it needs no review",
          ComplianceReport(project_id="p", authority_id="a", generated_at=now, requires_human_review=False).requires_human_review is True)
    check("and defaults to needing it", ComplianceReport(project_id="p", authority_id="a", generated_at=now).requires_human_review is True)
    complete = Checklist(authority_name="f", authority_id="f", checklist_type="f", items=[
        ChecklistItem(requirement_id="A", description="d", category=RequirementCategory.sheet_required,
                      satisfied_by_sheet_types=[SheetType.structural])])
    whole = DocumentSet(project_id="p", sheets=[Sheet(sheet_number="S1", sheet_type=SheetType.structural)], extraction_timestamp=now)
    full = check_compliance(whole, complete)
    check("even when every item is satisfied", full.summary == {"satisfied": 1} and full.requires_human_review is True, str(full.summary))
    r = agent_result(document_set=whole.model_dump(mode="json"), checklist=complete.model_dump(mode="json"))
    check("inline input still works, and goes to review", r.output.summary == {"satisfied": 1} and r.requires_human_review)

    print("[8] the narrative")

    class FakeLLM:
        def __init__(self, text):
            self.text, self.prompts = text, []

        def complete_meta(self, prompt, *, system=None, **_k):
            self.prompts.append(prompt)
            planning = "planning module" in (system or "")
            return CompletionResult(text="1. Write the cover note" if planning else self.text, finish_reason="stop",
                                    empty=not self.text, truncated=False)

    def with_llm(llm):
        return lambda goal, **k: core_solve(goal, llm=llm, **k)

    llm = FakeLLM("This package was checked against the example. The revision identifier was not found.")
    r = agent_result(with_llm(llm), ApplicationType.checklist_draft, session_id=SID, checklist_id=EXAMPLE, draft_narrative=True)
    narrative = r.output.narrative
    check("the drafted text is returned", narrative is not None and narrative.value == llm.text, str(narrative))
    check("flagged as unverified, and as generated", narrative.provenance.verification.value == "unverified"
          and narrative.provenance.method.value == "generated")
    check("the summary says so", "narrative drafted (unverified)" in r.provenance_summary, r.provenance_summary)
    check("the job still goes to review", r.requires_human_review)
    check("the draft is told what the check found", any("Revision identifier present" in p and "Not found" in p for p in llm.prompts))
    check("drafting changes nothing in the check", {i.requirement_id: i.status.value for i in r.output.items}["EX-6"] == "missing")
    llm = FakeLLM("should not appear")
    r = agent_result(with_llm(llm), ApplicationType.checklist_draft, session_id=SID, checklist_id=EXAMPLE)
    check("not requested: not drafted, and no model is called", r.output.narrative is None and llm.prompts == [])
    r = agent_result(with_llm(llm), ApplicationType.checklist_check, session_id=SID, checklist_id=EXAMPLE, draft_narrative=True)
    check("checklist_check doesn't draft", r.output.narrative is None and llm.prompts == [])
    r = agent_result(with_llm(FakeLLM("")), ApplicationType.checklist_draft, session_id=SID, checklist_id=EXAMPLE, draft_narrative=True)
    check("an empty draft is reported, not returned", r.output.narrative is None and any("couldn't be drafted" in n for n in r.output.notes))
    res = run_job("checklist_draft", session_id=SID, checklist_id=EXAMPLE, draft_narrative=True)
    report = res["result"]["output"]
    check("with no model reachable the real server still reports, and says so", report["narrative"] is None and by_id(res)["EX-1"]["status"] == "satisfied"
          and any("couldn't be drafted" in n for n in report["notes"]), str(report["notes"]))

    print("[9] the report as the BFF renders it")
    res = run_job(session_id=SID, checklist_id=EXAMPLE)
    real = res["result"]["output"]
    check("the renderer recognises a real report", render.is_compliance_report(real))
    text = render.render_compliance_report(real)
    check("it isn't JSON", "{" not in text and '"status"' not in text, text[:300])
    check("it's labelled as an example", text.startswith("Example document package review (an example checklist)"), text[:100])
    check("satisfied, missing, and needs-review each have a section",
          all(h in text for h in ("Satisfied (5)", "Missing (1)", "Needs review (1)")), text)
    check("with evidence and reasons", 'Evidence: sheet A0.1 "Cover and Index"' in text and "Revision identifier present" in text
          and "not found on any sheet: revision id" in text, text)
    check("and what limits it", "Limits of this report" in text and "p5" in text, text)
    llm = FakeLLM("A drafted note.")
    drafted = agent_result(with_llm(llm), ApplicationType.checklist_draft, session_id=SID, checklist_id=EXAMPLE, draft_narrative=True)
    text = render.render_compliance_report(drafted.output.model_dump(mode="json"))
    check("a narrative renders marked unverified", "(unverified" in text and "A drafted note." in text, text[-300:])
    check("the catalog is read through its own module too", checklists.get(cfg, EXAMPLE).example is True and checklists.get(cfg, ["a"]) is None)
finally:
    server.terminate()
    try:
        server.wait(timeout=8)
    except subprocess.TimeoutExpired:
        server.kill()
    guard.server_close()
    cfg_path.unlink(missing_ok=True)
    shutil.rmtree(tmp, ignore_errors=True)

print(f"\n=== test_checklist_flow: {'PASS' if PASS else 'FAIL'} ===")
sys.exit(0 if PASS else 1)
