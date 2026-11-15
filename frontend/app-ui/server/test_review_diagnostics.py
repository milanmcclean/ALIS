"""Plan-review results in the BFF: who is sent the discarded candidates, how an upload's read is written out,
and what the review's file is called.

Real routes on a disposable database; the compute node is stubbed at the transport. The new result shapes are
the ones the orchestrator's schemas define (PlanReview, RejectedCandidate, Callout, SheetFlag, ingest rows).

Covers: the full result is always stored; a non-admin is sent a count in place of `rejected_candidates` on every
route that returns the raw result; the admin is sent the records, and has a read-only route to them for any
job or message; coverage and the other new fields reach everyone; a result without the list is returned
byte-for-byte as before; old-shaped extractions render exactly as the deployed renderer renders them; the
download's name follows `export_kind`.

Run:  PYTHONPATH=frontend uv run --project frontend python frontend/app-ui/server/test_review_diagnostics.py
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import sys
import tempfile
import types
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[1]))
TMP = Path(tempfile.mkdtemp(prefix="review-diag-"))
os.environ.setdefault("ALIS_VAULT_KEY_FILE", str(TMP / "keys" / "test-master.bin"))
os.environ.setdefault("ALIS_ORCH_TOKEN", "test-only-token")

import store  # noqa: E402

store.DB_PATH = TMP / "uiapi.db"
store.Store.__init__.__defaults__ = (store.DB_PATH,)

import main  # noqa: E402
import reports  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

S = main.store
client = TestClient(main.app, follow_redirects=False)
PW = "correct-horse-battery"
PASSED: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    if not ok:
        raise SystemExit(f"FAIL: {name} {detail}")
    PASSED.append(name)
    print(f"  ok  {name}")


ann, ben = S.create_user("ann", PW, email="ann@example.com"), S.create_user("ben", PW, email="ben@example.com")
ops = S.create_user("ops", PW, email="ops@example.com", role="admin")
ANN, BEN, OPS = ({"Authorization": f"Bearer {S.create_session(u)}"} for u in (ann, ben, ops))

REJECTED = [
    {"candidate_id": "cand-1", "file": "plan.pdf", "page": 2, "sheet": "A101", "sheet_index": 1,
     "claim": "MARMOSET stair width looks narrow", "quote": "STAIR 36\"", "second_quote": None, "reason": "not_confirmed",
     "reason_text": "A second look did not confirm it.", "verifier_note": "width is dimensioned elsewhere", "location": None},
    {"candidate_id": "cand-2", "file": "plan.pdf", "page": 3, "sheet": None, "sheet_index": 2,
     "claim": "PANGOLIN egress cites a code section", "quote": None, "second_quote": None, "reason": "named_a_code",
     "reason_text": "It named a code, which this review does not do.", "verifier_note": None, "location": None},
]
COVERAGE = [{"sheet": "A101", "sheet_title": "FLOOR PLAN", "page": 2, "category": "plan", "indexed": True, "examined": True,
             "checked": True, "checks": [{"check": "vision_read", "status": "completed", "findings": 0}], "result": "nothing flagged"}]


def review_output(job_id: str, **extra) -> dict:
    return {"files": ["plan.pdf"], "sheets_reviewed": 3, "findings": [], "limits": [], "annotated_file": f"{job_id}.pdf",
            "summary": "Nothing was flagged on 3 sheet(s).", "created_at": "2026-11-07T00:00:00Z", **extra}


NEW_FIELDS = {"rejected_candidates": REJECTED, "sheet_coverage": COVERAGE, "not_checked": ["Code compliance is not checked."],
              "sheets_indexed": 3, "sheets_examined": 3, "sheets_checked": 3, "export_kind": "report_only", "annotations_added": 0,
              "vision": {"raised": 2, "kept": 0, "not_confirmed": 1, "named_a_code": 1}}
RESULTS: dict[str, dict] = {}
main.live_modes.fetch = lambda: (_ for _ in ()).throw(RuntimeError("stubbed"))
main.uploads.node_models = lambda url: None
main.gateway.submit_job = lambda app, **kw: f"job-{len(RESULTS) + 1:03d}-{app}"
main.gateway.result = lambda job_id: copy.deepcopy(RESULTS[job_id])
main.gateway.status = lambda job_id: {"job_id": job_id, "status": RESULTS[job_id]["status"], "requires_human_review": True}
main.uploads.review_file = lambda url, jid, session: b"%PDF-1.7 stub"


def run_review(headers, **fields) -> tuple:
    r = client.post("/api/jobs", headers=headers, json={"mode": "plan_review", "instruction": "Review this conversation's plan.", "run_review": True})
    job_id, cid = r.json()["job_id"], r.json()["conversation_id"]
    RESULTS[job_id] = {"job_id": job_id, "status": "needs_review", "requires_human_review": True, "provenance_summary": "plan review",
                       "result": {"output": review_output(job_id, **fields), "detail": None, "log": []}}
    return job_id, cid


def assistant(headers, cid) -> dict:
    return next(m for m in client.get(f"/api/conversations/{cid}", headers=headers).json()["messages"] if m["role"] == "assistant")


# ── a member's review with discarded candidates ──
job, cid = run_review(ANN, **NEW_FIELDS)
first = client.get(f"/api/jobs/{job}/result", headers=ANN)
out = first.json()["result"]["output"]
check("the member's job result has a count in place of the discarded candidates", first.status_code == 200
      and "rejected_candidates" not in out and out["rejected_candidates_count"] == 2, json.dumps(out)[:300])
check("and none of their text anywhere in the answer", "MARMOSET" not in first.text and "PANGOLIN" not in first.text and "verifier_note" not in first.text)
passed = {k: out.get(k) for k in NEW_FIELDS if k != "rejected_candidates"}
check("coverage and every other new field reach the member unchanged", passed == {k: v for k, v in NEW_FIELDS.items() if k != "rejected_candidates"}, json.dumps(passed)[:300])
check("the vision tally still says how many were raised and dropped", out["vision"]["raised"] == 2)
again = client.get(f"/api/jobs/{job}/result", headers=ANN)
check("a second read answers the same", again.json() == first.json())
stored = json.loads(S.db.execute("SELECT meta FROM messages WHERE conversation_id = ? AND role = 'assistant'", (cid,)).fetchone()["meta"])
check("the full result is what is stored", stored["raw"]["result"]["output"]["rejected_candidates"] == REJECTED
      and "rejected_candidates_count" not in stored["raw"]["result"]["output"])
msg = assistant(ANN, cid)
conv = client.get(f"/api/conversations/{cid}", headers=ANN)
check("the member's conversation fetch has the count, not the records", "rejected_candidates" not in msg["meta"]["raw"]["result"]["output"]
      and msg["meta"]["raw"]["result"]["output"]["rejected_candidates_count"] == 2 and "MARMOSET" not in conv.text and "PANGOLIN" not in conv.text)
check("the message's own text never carried them", "MARMOSET" not in msg["content"] and msg["content"].startswith("Nothing was flagged"))
check("job status carries no result", "MARMOSET" not in client.get(f"/api/jobs/{job}/status", headers=ANN).text)
item = client.get(f"/api/review/{msg['id']}", headers=ANN)
queue = client.get("/api/review/queue", headers=ANN)
check("the review record and queue carry no raw result at all", item.status_code == 200 and "MARMOSET" not in item.text and "raw" not in item.json()["item"]
      and "MARMOSET" not in queue.text and "rejected_candidates" not in queue.text)
check("search carries none of it", "MARMOSET" not in client.get("/api/search?q=flagged", headers=ANN).text
      and all(not g["items"] for g in client.get("/api/search?q=MARMOSET", headers=ANN).json()["groups"].values()))
signed = client.post(f"/api/review/{msg['id']}/signoff", headers=ANN, json={"decision": "approved", "artifact_hash": item.json()["item"]["artifact_hash"], "note": "ok"})
check("a sign-off still binds to the stored bytes", signed.status_code == 200 and signed.json()["item"]["state"] == "approved" and not signed.json()["item"]["stale"])
check("and the hash is over the full stored result", item.json()["item"]["artifact_hash"] == S.artifact_hash(msg["id"]))

# ── the admin ──
URL = "/api/admin/review/rejected-candidates"
by_job = client.get(URL, headers=OPS, params={"job_id": job})
check("the admin reads a member's discarded candidates by job", by_job.status_code == 200 and by_job.json()["rejected_candidates"] == REJECTED
      and by_job.json()["count"] == 2 and by_job.json()["owner"] == "ann" and by_job.json()["vision"]["raised"] == 2, by_job.text[:300])
by_msg = client.get(URL, headers=OPS, params={"message_id": msg["id"]})
check("and by result message", by_msg.status_code == 200 and by_msg.json()["rejected_candidates"] == REJECTED and by_msg.json()["job_id"] == job)
check("reading them is in the audit log", S.db.execute("SELECT COUNT(*) AS n FROM audit WHERE action = 'admin.review_diagnostics'").fetchone()["n"] == 2)
check("the route is read-only", sorted(m for r in main.app.routes if getattr(r, "path", "") == URL for m in r.methods) == ["GET"])
for label, params in (("neither", {}), ("both", {"job_id": job, "message_id": msg["id"]}), ("an unknown job", {"job_id": "job-none"}),
                      ("a user's message", {"message_id": next(m["id"] for m in conv.json()["messages"] if m["role"] == "user")})):
    check(f"asking with {label} is refused", client.get(URL, headers=OPS, params=params).status_code == 400)
unknown = client.get("/api/no-such-route-here", headers=BEN)
for who, headers in (("the review's own owner", ANN), ("another member", BEN), ("nobody", {})):
    r = client.get(URL, headers=headers, params={"job_id": job})
    check(f"{who} has no such route", (r.status_code, r.content) == (unknown.status_code, unknown.content), f"{r.status_code} {r.text[:80]}")
check("another member can't reach the result any other way", client.get(f"/api/jobs/{job}/result", headers=BEN).status_code == 404
      and client.get(f"/api/conversations/{cid}", headers=BEN).status_code == 404)
admin_job, admin_cid = run_review(OPS, **NEW_FIELDS)
mine = client.get(f"/api/jobs/{admin_job}/result", headers=OPS)
check("the admin's own review answers with the records", mine.json()["result"]["output"]["rejected_candidates"] == REJECTED
      and "rejected_candidates_count" not in mine.json()["result"]["output"]
      and assistant(OPS, admin_cid)["meta"]["raw"]["result"]["output"]["rejected_candidates"] == REJECTED)

# ── results without the list are untouched ──
old_job, old_cid = run_review(ANN)
old = client.get(f"/api/jobs/{old_job}/result", headers=ANN)
check("a result without discarded candidates is returned exactly as the node sent it", old.json() == RESULTS[old_job]
      and "rejected_candidates_count" not in old.text and assistant(ANN, old_cid)["meta"]["raw"] == RESULTS[old_job])
none_job, none_cid = run_review(ANN, rejected_candidates=[], export_kind="annotated_plan", annotations_added=4)
check("an empty list reads as a count of zero", client.get(f"/api/jobs/{none_job}/result", headers=ANN).json()["result"]["output"]["rejected_candidates_count"] == 0)
check("the admin route answers an empty list for it", client.get(URL, headers=OPS, params={"job_id": none_job}).json()["rejected_candidates"] == [])
r = client.post("/api/jobs", headers=ANN, json={"mode": "knowledge_qa", "instruction": "A plain question."})
RESULTS[r.json()["job_id"]] = {"job_id": r.json()["job_id"], "status": "completed", "requires_human_review": False, "provenance_summary": "",
                               "result": {"output": {"answer": "A plain answer.", "sources": []}, "detail": None, "log": []}}
plain = client.get(f"/api/jobs/{r.json()['job_id']}/result", headers=ANN)
check("an ordinary answer is untouched", plain.json() == RESULTS[r.json()["job_id"]])

# ── the download's name says what the file is ──
def name_of(job_id: str, headers=ANN):
    got = client.get(f"/api/jobs/{job_id}/annotated", headers=headers)
    return got.status_code, got.headers.get("content-disposition"), got.headers.get("x-alis-export-kind")


check("a report-only review downloads as a report", name_of(job) == (200, f'attachment; filename="plan-review-report-{job[:8]}.pdf"', "report_only"), str(name_of(job)))
check("an annotated plan keeps its name", name_of(none_job) == (200, f'attachment; filename="plan-review-{none_job[:8]}.pdf"', "annotated_plan"), str(name_of(none_job)))
check("a result that doesn't say keeps today's name, with no kind claimed", name_of(old_job) == (200, f'attachment; filename="plan-review-{old_job[:8]}.pdf"', None), str(name_of(old_job)))
clean_job, _ = run_review(ANN, export_kind="report_with_clean_copy")
client.get(f"/api/jobs/{clean_job}/result", headers=ANN)
check("a report with a clean copy says so", name_of(clean_job)[1] == f'attachment; filename="plan-review-report-and-plan-{clean_job[:8]}.pdf"')
odd_job, _ = run_review(ANN, export_kind='x"; filename="evil.exe')
client.get(f"/api/jobs/{odd_job}/result", headers=ANN)
check("an unknown kind is not put in a header", name_of(odd_job) == (200, f'attachment; filename="plan-review-{odd_job[:8]}.pdf"', None), str(name_of(odd_job)))
check("the file is still its owner's alone", name_of(job, BEN)[0] == 404)

# ── how an upload's read is written out ──
def baseline_reports():
    """The renderer installed before this release (testdata/, checked by SHA-256), to compare old-shaped results
    against. Fails, never skips."""
    given = os.getenv("ALIS_BASELINE_REPORTS")
    source = Path(given or HERE / "testdata" / "reports_2026-11-12.py").read_bytes()
    assert hashlib.sha256(source).hexdigest() == "b75f8c1b0cdb578b661347c7629917e4d9f7b9ba924788778fb9f9d6f1d815aa", hashlib.sha256(source).hexdigest()
    module = types.ModuleType("baseline_reports")
    exec(compile(source, "baseline_reports.py", "exec"), module.__dict__)
    return module


def pv(value):
    return {"value": value, "provenance": {"method": "text_layer", "verification": "unverified"}}


OLD = {"summary": "Read plan.pdf: 3 sheets.", "document_set": {"sheets": [
    {"sheet_number": "A100", "title_block": {"project_name": pv("Example House")}, "spaces": [{"name": pv("KITCHEN"), "area_sqft": pv(210)}],
     "callouts": [{"kind": "setback", "value": pv("25'-0\"")}, {"kind": "height_limit", "value": pv("30'-0\"")}]},
    {"sheet_number": "p2", "title_block": {}, "spaces": [], "callouts": []}]},
    "sheets": [{"page": 1, "sheet_number": "A100", "sheet_title": "SITE PLAN", "sheet_type": "site_plan", "method": "text", "state": "indexed", "note": None},
               {"page": 2, "sheet_number": "p2", "sheet_title": None, "sheet_type": "other", "method": "ocr", "state": "indexed", "note": None},
               {"page": 3, "sheet_number": "p3", "sheet_title": None, "sheet_type": "other", "method": "none", "state": "failed", "note": "The page is blank."}]}
old_text = reports.render_extraction(copy.deepcopy(OLD))
check("an old-shaped extraction renders exactly as the deployed renderer renders it", old_text == baseline_reports().render_extraction(copy.deepcopy(OLD)), old_text)
check("with its untitled sheet line and no flagged section", "- p2: untitled (other, read by OCR)" in old_text and "Flagged" not in old_text and "text page" not in old_text)
defaults = copy.deepcopy(OLD)
for c in defaults["document_set"]["sheets"][0]["callouts"]:
    c.update(label=None, occurrences=1, locations=[])
for row in defaults["sheets"]:
    row.update(flags=[], limitations=[], page_kind="unknown")
check("the new fields at their defaults change nothing either", reports.render_extraction(defaults) == old_text)

MEANING = "\"Flagged\" counts sheets where the read was limited. It is not a problem found in the document."
NEW = copy.deepcopy(OLD)
NEW["document_set"]["sheets"][0]["callouts"] = [
    {"kind": "setback", "value": pv("25'-0\""), "label": "REAR YARD SETBACK", "occurrences": 3, "locations": [{}, {}, {}]},
    {"kind": "height_limit", "value": pv("30'-0\""), "label": None, "occurrences": 1, "locations": []},
    {"kind": "setback", "value": pv("5'-0\""), "label": "SIDE YARD SETBACK", "occurrences": 1, "locations": [{}]}]
TEXT_FLAG = {"code": "no_fields_text_page", "message": "This is a page of text with no title block or labelled measures, which is expected for a written document."}
NOT_READ = {"code": "not_read", "message": "This sheet was not read: The page is blank. Nothing on it was extracted, and it isn't searchable."}
NEW["sheets"] = [
    {**OLD["sheets"][0], "page_kind": "drawing", "identified": True, "flags": [], "limitations": []},
    {**OLD["sheets"][1], "method": "text", "page_kind": "text", "identified": False, "flags": [TEXT_FLAG], "limitations": []},
    {**OLD["sheets"][2], "identified": False, "flags": [NOT_READ]},
    {"page": 4, "sheet_number": "A201", "sheet_title": "GENERAL NOTES", "sheet_type": "other", "method": "text", "state": "indexed", "note": None,
     "page_kind": "text", "identified": True, "flags": [{"code": "no_structured_fields", "message": "No labelled measure was found on this sheet."}], "limitations": []}]
NEW["flagged"] = {"count": 3, "meaning": MEANING, "by_reason": {"no_fields_text_page": 1, "not_read": 1, "no_structured_fields": 1},
                  "sheets": [{"page": 2, "sheet_number": "p2", **TEXT_FLAG}]}
text = reports.render_extraction(NEW)
lines = text.split("\n")
check("a text page is listed as a text page, not an untitled sheet", "- Page 2: text page (from the text layer)" in lines and "untitled" not in text, text)
check("a text page that has its own number and title keeps them", "- A201: GENERAL NOTES (other, from the text layer)" in lines)
check("a drawing sheet reads as before", "- A100: SITE PLAN (site plan, from the text layer)" in lines and "- Page 3: not read. The page is blank." in lines)
check("a callout prints its label, and how many places carry it", "- A100: REAR YARD SETBACK 25'-0\" (3 places on this sheet)" in lines
      and "- A100: SIDE YARD SETBACK 5'-0\"" in lines, text)
check("a callout with no label prints as before", "- A100: height limit: 30'-0\"" in lines)
at = lines.index("Flagged (3)")
check("the flagged count is explained, with each sheet's reason", lines[at + 1] == MEANING and lines[at + 2:] == [
    f"- Page 2: {TEXT_FLAG['message']}", f"- Page 3: {NOT_READ['message']}", "- Page 4 (A201): No labelled measure was found on this sheet."], "\n".join(lines[at:]))
check("the flagged section comes last, after the fields", at > lines.index("Callouts (3)"))
many = copy.deepcopy(NEW)
many["sheets"] = [{**NEW["sheets"][1], "page": n} for n in range(1, 61)]
check("a long list of reasons is capped", reports.render_extraction(many).endswith("- and 20 more"))
print(f"=== test_review_diagnostics: PASS ({len(PASSED)} checks) ===")
