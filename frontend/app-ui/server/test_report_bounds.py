"""What the BFF writes and relays stays bounded whatever a result carries, and the admin diagnostics route
answers cleanly on a stored record it cannot read.

Covers:
  - `render_extraction` and `render_compliance_report` cap every list and every line, and say how much is not
    shown; a result of ordinary size renders exactly as the renderer before these caps rendered it (compared
    against that file's bytes in testdata/, or ALIS_PREHARDENING_REPORTS; fails, never skips);
  - the text saved as a conversation message has a ceiling, and says so when it is reached;
  - rendering a hostile, very large result is linear and quick (explicit time bound);
  - GET /api/admin/review/rejected-candidates answers 422 with a plain message, never a 500 or a stack, when
    the stored metadata is malformed.

Run:  PYTHONPATH=frontend uv run --project frontend python frontend/app-ui/server/test_report_bounds.py
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import sys
import tempfile
import time
import types
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[1]))
TMP = Path(tempfile.mkdtemp(prefix="report-bounds-"))
os.environ.setdefault("ALIS_VAULT_KEY_FILE", str(TMP / "keys" / "test-master.bin"))
os.environ.setdefault("ALIS_ORCH_TOKEN", "test-only-token")

import store  # noqa: E402

store.DB_PATH = TMP / "uiapi.db"
store.Store.__init__.__defaults__ = (store.DB_PATH,)

import main  # noqa: E402
import reports  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

S = main.store
client = TestClient(main.app, raise_server_exceptions=False)
PW = "correct-horse-battery"
PASSED: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    if not ok:
        raise SystemExit(f"FAIL: {name} {detail}")
    PASSED.append(name)
    print(f"  ok  {name}")


def prehardening_reports():
    """The renderer as it was just before the caps (testdata/, checked by SHA-256). Fails, never skips."""
    given = os.getenv("ALIS_PREHARDENING_REPORTS")
    source = Path(given or HERE / "testdata" / "reports_before_output_bounds.py").read_bytes()
    assert hashlib.sha256(source).hexdigest() == "ebbc1bb0d0155974c874fc4d6fd24e21b8eb854b5df7a57482b824f2491b3fd4", hashlib.sha256(source).hexdigest()
    module = types.ModuleType("prehardening_reports")
    exec(compile(source, "prehardening_reports.py", "exec"), module.__dict__)
    return module


def pv(value):
    return {"value": value, "provenance": {"method": "text_layer", "verification": "unverified"}}


BEFORE = prehardening_reports()

# ── ordinary results render exactly as before ──
def extraction(n_sheets: int, callouts_per_sheet: int, spaces_per_sheet: int = 2) -> dict:
    sheets = [{"sheet_number": f"A{100 + i}", "title_block": {"project_name": pv("Example House"), "project_address": pv("12 Sample Lane")},
               "spaces": [{"name": pv(f"ROOM {j}"), "area_sqft": pv(100 + j)} for j in range(spaces_per_sheet)],
               "callouts": [{"kind": "setback", "value": pv(f"{5 + j}'-0\""), "label": "SIDE YARD SETBACK" if j % 2 else None,
                             "occurrences": 1 + j % 3, "locations": []} for j in range(callouts_per_sheet)]}
              for i in range(n_sheets)]
    rows = [{"page": i + 1, "sheet_number": f"A{100 + i}", "sheet_title": f"PLAN {i}", "sheet_type": "floor_plan", "method": "ocr" if i % 4 == 0 else "text",
             "state": "indexed" if i % 7 else "failed", "note": "The page is blank." if i % 7 == 0 else None,
             "page_kind": "drawing", "identified": True,
             "flags": [{"code": "no_structured_fields", "message": "No labelled measure was found on this sheet."}] if i % 5 == 0 else []}
            for i in range(n_sheets)]
    return {"summary": f"Read plan.pdf: {n_sheets} sheets.", "document_set": {"sheets": sheets}, "sheets": rows,
            "flagged": {"count": len([r for r in rows if r["flags"]]), "meaning": "\"Flagged\" counts sheets where the read was limited."}}


for n, c in ((1, 0), (3, 2), (13, 6), (40, 1), (41, 3), (120, 9)):
    out = extraction(n, c)
    check(f"an extraction of {n} sheet(s) with {c} callout(s) each renders exactly as before",
          reports.render_extraction(copy.deepcopy(out)) == BEFORE.render_extraction(copy.deepcopy(out)))

REPORT = {"authority_id": "example-authority", "checklist_title": "Example checklist", "example": True, "generated_at": "2026-11-07T00:00:00Z",
          "sheets_checked": 13, "notes": ["Sheets read by OCR are marked.", "This assists a review."],
          "narrative": {"value": "A drafted note."},
          "items": [{"requirement_id": f"R{i}", "description": f"Requirement {i}", "status": ("missing", "needs_review", "satisfied", "not_applicable")[i % 4],
                     "reviewer_note": "Check the title sheet." if i % 3 == 0 else None,
                     "satisfied_by": [{"value": f"A10{j}: NOTE {j}", "provenance": {"method": "ocr" if j % 2 else "text_layer"}} for j in range(i % 9)]}
                    for i in range(32)]}
check("a checklist report of ordinary size renders exactly as before",
      reports.render_compliance_report(copy.deepcopy(REPORT)) == BEFORE.render_compliance_report(copy.deepcopy(REPORT)))

# ── a long line is cut, and marked ──
LONG = "W" * 5000
out = extraction(3, 2)
out["sheets"][1]["sheet_title"] = LONG
out["sheets"][0]["note"] = LONG
out["sheets"][0]["flags"] = [{"code": "x", "message": LONG}]
out["document_set"]["sheets"][0]["callouts"][0]["value"] = pv(LONG)
out["document_set"]["sheets"][0]["callouts"][1]["label"] = LONG
out["document_set"]["sheets"][0]["spaces"][0]["name"] = pv(LONG)
out["document_set"]["sheets"][0]["title_block"]["project_name"] = pv(LONG)
out["summary"] = LONG * 3
out["flagged"]["meaning"] = LONG * 3
text = reports.render_extraction(out)
longest = max(len(line) for line in text.split("\n"))
check("no line of an extraction is longer than the line ceiling", longest <= reports._MAX_SUMMARY_CHARS + 1, str(longest))
check("row lines are held to the row ceiling", all(len(line) <= reports._MAX_LINE_CHARS + 1 for line in text.split("\n") if line.startswith("- ")),
      str(max(len(line) for line in text.split("\n") if line.startswith("- "))))
check("a cut line ends with an ellipsis", any(line.endswith("…") for line in text.split("\n")))
check("the before-renderer had no such ceiling (this test would fail on it)",
      max(len(line) for line in BEFORE.render_extraction(copy.deepcopy(out)).split("\n")) > 5000)

long_report = copy.deepcopy(REPORT)
long_report["items"][5]["satisfied_by"] = [{"value": LONG, "provenance": {"method": "ocr"}}]
long_report["items"][0]["description"] = LONG
long_report["items"][0]["reviewer_note"] = LONG
long_report["notes"] = [LONG] + [f"note {i}" for i in range(500)]
rendered = reports.render_compliance_report(long_report)
check("a checklist report's lines are held to the ceiling too",
      max(len(line) for line in rendered.split("\n")) <= reports._MAX_LINE_CHARS + 1, str(max(len(line) for line in rendered.split("\n"))))
check("and its notes are capped with a count of the rest", f"- and {501 - reports._MAX_ROWS} more" in rendered.split("\n"))

# ── a hostile volume: one sheet with a very large number of callouts, spaces and flags ──
N = 212_465
hostile = extraction(2, 0, 0)
hostile["document_set"]["sheets"][0]["callouts"] = [{"kind": "dimension", "value": pv(f"{i}'-0\""), "label": f"LABEL {i}", "occurrences": 1} for i in range(N)]
hostile["document_set"]["sheets"][0]["spaces"] = [{"name": pv(f"ROOM {i}"), "area_sqft": pv(i)} for i in range(N)]
hostile["sheets"] = [{**hostile["sheets"][1], "page": i, "flags": [{"code": "x", "message": f"reason {i}"}]} for i in range(N)]
started = time.perf_counter()
text = reports.render_extraction(hostile)
took = time.perf_counter() - started
lines = text.split("\n")
check("a result with 212,465 callouts renders to a short text", len(text) < 20_000 and len(lines) < 4 * (reports._MAX_ROWS + 4) + 10, f"{len(text)} chars, {len(lines)} lines")
check("each section says how many were not shown", lines.count(f"- and {N - reports._MAX_ROWS} more") == 4 and f"Callouts ({N})" in lines and f"Spaces ({N})" in lines, "")
check("in bounded time (under 3 s)", took < 3.0, f"{took:.2f} s")
check("the before-renderer agrees on this text (the caps there were on rows only)", BEFORE.render_extraction(copy.deepcopy(hostile)) == text)

# ── the saved message text has a ceiling ──
big_answer = "paragraph of an answer. " * 40_000          # ~960k characters
bounded = reports.bounded_text(big_answer)
check("a very long text is cut at the ceiling and says so", len(bounded) < reports.MAX_MESSAGE_CHARS + 300
      and bounded.startswith(big_answer[:1000]) and "not shown here" in bounded[-300:], bounded[-200:])
check("an ordinary text is returned as it is", reports.bounded_text("An answer.") == "An answer." and reports.bounded_text("x" * reports.MAX_MESSAGE_CHARS) == "x" * reports.MAX_MESSAGE_CHARS)

ann = S.create_user("ann", PW, email="ann@example.com")
ops = S.create_user("ops", PW, email="ops@example.com", role="admin")
ANN, OPS = ({"Authorization": f"Bearer {S.create_session(u)}"} for u in (ann, ops))
RESULTS: dict = {}
main.live_modes.fetch = lambda: (_ for _ in ()).throw(RuntimeError("stubbed"))
main.uploads.node_models = lambda url: None
main.gateway.submit_job = lambda app, **kw: f"job-{len(RESULTS) + 1:03d}-{app}"
main.gateway.result = lambda job_id: copy.deepcopy(RESULTS[job_id])


def run(output, mode="plan_review") -> tuple:
    r = client.post("/api/jobs", headers=ANN, json={"mode": mode, "instruction": "Review this plan.", "run_review": True})
    job_id, cid = r.json()["job_id"], r.json()["conversation_id"]
    RESULTS[job_id] = {"job_id": job_id, "status": "needs_review", "requires_human_review": True, "provenance_summary": "x",
                       "result": {"output": output, "detail": None, "log": []}}
    return job_id, cid


job_id, cid = run({"summary": big_answer, "findings": []})
r = client.get(f"/api/jobs/{job_id}/result", headers=ANN)
saved = S.job_result_message(job_id)
check("the message saved for a very long result is bounded", r.status_code == 200 and len(saved["content"]) < reports.MAX_MESSAGE_CHARS + 300
      and "not shown here" in saved["content"][-300:], str(len(saved["content"])))
check("and the full result is still what is stored and returned", saved["meta"]["raw"]["result"]["output"]["summary"] == big_answer
      and r.json()["result"]["output"]["summary"] == big_answer)
job_id, cid = run({"summary": "Nothing was flagged on 3 sheet(s).", "findings": []})
client.get(f"/api/jobs/{job_id}/result", headers=ANN)
check("an ordinary result's message is saved as it is", S.job_result_message(job_id)["content"] == "Nothing was flagged on 3 sheet(s).")

# ── the admin diagnostics route on a stored record it cannot read ──
URL = "/api/admin/review/rejected-candidates"
job_id, cid = run({"summary": "ok", "rejected_candidates": [{"candidate_id": "cand-1", "claim": "a claim"}], "vision": {"raised": 1}})
client.get(f"/api/jobs/{job_id}/result", headers=ANN)
mid = S.job_result_message(job_id)["id"]
good = client.get(URL, headers=OPS, params={"job_id": job_id})
check("control: a well-formed record is read", good.status_code == 200 and good.json()["count"] == 1, good.text[:200])
whole = S.db.execute("SELECT meta FROM messages WHERE id = ?", (mid,)).fetchone()["meta"]
audits = lambda: S.db.execute("SELECT COUNT(*) AS n FROM audit WHERE action = 'admin.review_diagnostics'").fetchone()["n"]  # noqa: E731
MALFORMED = [
    ("not JSON at all", "{not json"),
    ("JSON null", "null"),
    ("a list", "[1, 2]"),
    ("a string", '"text"'),
    ("a number", "7"),
    ("raw is a string", json.dumps({"job_id": job_id, "raw": "text"})),
    ("raw is a list", json.dumps({"job_id": job_id, "raw": [1]})),
    ("result is a list", json.dumps({"job_id": job_id, "raw": {"result": [1]}})),
    ("output is a string", json.dumps({"job_id": job_id, "raw": {"result": {"output": "text"}}})),
    ("the field is a mapping", json.dumps({"job_id": job_id, "raw": {"result": {"output": {"rejected_candidates": {"a": 1}}}}})),
    ("the records are not mappings", json.dumps({"job_id": job_id, "raw": {"result": {"output": {"rejected_candidates": [1, "x", None]}}}})),
]
for label, bad in MALFORMED:
    S.db.execute("UPDATE messages SET meta = ? WHERE id = ?", (bad, mid))
    S.db.commit()
    before = audits()
    for how, params in (("by message", {"message_id": mid}), ("by job", {"job_id": job_id})):
        r = client.get(URL, headers=OPS, params=params)
        check(f"[{label}] {how}: a clean answer, not a server error", r.status_code in (400, 404, 422)
              and "Traceback" not in r.text and "Error" not in r.text and len(r.text) < 300, f"{r.status_code} {r.text[:200]}")
        check(f"[{label}] {how}: the body is a plain detail", isinstance(r.json().get("detail"), str), r.text[:200])
    check(f"[{label}] nothing unreadable is audited as read", audits() == before)
S.db.execute("UPDATE messages SET meta = ? WHERE id = ?", (whole, mid))
S.db.commit()
again = client.get(URL, headers=OPS, params={"message_id": mid})
check("the record reads again once it is whole", again.status_code == 200 and again.json() == good.json())
check("a member still gets not-found, malformed or not", client.get(URL, headers=ANN, params={"message_id": mid}).status_code == 404)

print(f"\n=== test_report_bounds: PASS ({len(PASSED)} checks) ===")
