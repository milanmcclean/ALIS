"""Discarded plan-review candidates never reach a non-admin, by any route or in any shape.

`rejected_candidates` is admin diagnostics (see main.py, "review diagnostics stay with the admin"). This test
plants a sentinel inside `rejected_candidates` at several nesting shapes, then walks every route that returns
orchestrator result data to a signed-in member and asserts the sentinel is in none of the response bodies or
headers. The admin still gets the records. Real routes, disposable database, compute node stubbed at the transport.

Run:  PYTHONPATH=frontend uv run --project frontend python frontend/app-ui/server/test_result_redaction.py
"""
from __future__ import annotations

import copy
import json
import os
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[1]))
TMP = Path(tempfile.mkdtemp(prefix="result-redaction-"))
os.environ.setdefault("ALIS_VAULT_KEY_FILE", str(TMP / "keys" / "test-master.bin"))
os.environ.setdefault("ALIS_ORCH_TOKEN", "test-only-token")

import store  # noqa: E402

store.DB_PATH = TMP / "uiapi.db"
store.Store.__init__.__defaults__ = (store.DB_PATH,)

import main  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

S = main.store
client = TestClient(main.app, follow_redirects=False)
PW = "correct-horse-battery"
PASSED: list[str] = []
SENTINEL = "ZZ-SENTINEL-QUOKKA-7731"


def check(name: str, ok: bool, detail: str = "") -> None:
    if not ok:
        raise SystemExit(f"FAIL: {name} {detail}")
    PASSED.append(name)
    print(f"  ok  {name}")


ann = S.create_user("ann", PW, email="ann@example.com")
ops = S.create_user("ops", PW, email="ops@example.com", role="admin")
ANN, OPS = ({"Authorization": f"Bearer {S.create_session(u)}"} for u in (ann, ops))

RECORD = {"candidate_id": "cand-1", "file": "plan.pdf", "page": 2, "sheet": "A101", "sheet_index": 1,
          "claim": f"{SENTINEL} stair width looks narrow", "quote": None, "second_quote": None,
          "reason": "not_confirmed", "reason_text": "A second look did not confirm it."}

RESULTS: dict[str, dict] = {}
main.live_modes.fetch = lambda: (_ for _ in ()).throw(RuntimeError("stubbed"))
main.uploads.node_models = lambda url: None
main.uploads.archive_documents = lambda url, q: []
main.gateway.submit_job = lambda app, **kw: f"job-{len(RESULTS) + 1:03d}-{app}"
main.gateway.result = lambda job_id: copy.deepcopy(RESULTS[job_id])
# A node that answers status and cancel with the whole envelope: the BFF must not depend on it not doing so.
main.gateway.status = lambda job_id: copy.deepcopy(RESULTS[job_id])
main.gateway.cancel = lambda job_id: copy.deepcopy(RESULTS[job_id])
main.uploads.review_file = lambda url, jid, session: b"%PDF-1.7 stub"


def envelope(job_id: str, output_extra: dict, envelope_extra: dict) -> dict:
    output = {"files": ["plan.pdf"], "sheets_reviewed": 3, "findings": [], "limits": [], "annotated_file": f"{job_id}.pdf",
              "summary": "Nothing was flagged on 3 sheet(s).", "created_at": "2026-11-07T00:00:00Z", **output_extra}
    return {"job_id": job_id, "status": "needs_review", "requires_human_review": True, "provenance_summary": "plan review",
            "result": {"output": output, "detail": None, "log": []}, **envelope_extra}


# Each shape: (what it is, fields merged into result.output, fields merged into the envelope).
SHAPES = [
    ("the list at result.output (what the orchestrator sends)", {"rejected_candidates": [RECORD]}, {}),
    ("a mapping in place of the list", {"rejected_candidates": {"cand-1": RECORD}}, {}),
    ("a bare string in place of the list", {"rejected_candidates": RECORD["claim"]}, {}),
    ("nested one level down, under vision", {"vision": {"raised": 1, "rejected_candidates": [RECORD]}}, {}),
    ("inside a row of a list", {"sheet_coverage": [{"sheet": "A101", "page": 2, "rejected_candidates": [RECORD]}]}, {}),
    ("on the envelope, outside result", {}, {"output": {"rejected_candidates": [RECORD]}}),
    ("on result, beside output", {}, {"rejected_candidates": [RECORD]}),
    ("a review with no summary (the text is derived from the whole output)", {"rejected_candidates": [RECORD], "summary": ""}, {}),
    ("no summary, and the list nested", {"summary": "", "vision": {"rejected_candidates": [RECORD]}}, {}),
]


def run_review(headers, output_extra, envelope_extra) -> tuple:
    r = client.post("/api/jobs", headers=headers, json={"mode": "plan_review", "instruction": "Review this plan.", "run_review": True})
    job_id, cid = r.json()["job_id"], r.json()["conversation_id"]
    RESULTS[job_id] = envelope(job_id, output_extra, envelope_extra)
    if "rejected_candidates" in envelope_extra:                      # "on result, beside output"
        RESULTS[job_id]["result"]["rejected_candidates"] = RESULTS[job_id].pop("rejected_candidates")
    return job_id, cid


def member_routes(job_id: str, cid: str) -> list:
    """Every route that returns orchestrator result data to a signed-in member, in the order a client uses them."""
    get, post = client.get, client.post
    out = [("GET /api/jobs/{id}/status", get(f"/api/jobs/{job_id}/status", headers=ANN)),
           ("GET /api/jobs/{id}/result (first read: saves the message)", get(f"/api/jobs/{job_id}/result", headers=ANN)),
           ("GET /api/jobs/{id}/result (later read)", get(f"/api/jobs/{job_id}/result", headers=ANN)),
           ("POST /api/jobs/{id}/cancel", post(f"/api/jobs/{job_id}/cancel", headers=ANN))]
    conv = get(f"/api/conversations/{cid}", headers=ANN)
    mid = next(m["id"] for m in conv.json()["messages"] if m["role"] == "assistant")
    item = get(f"/api/review/{mid}", headers=ANN)
    out += [("GET /api/conversations/{cid}", conv),
            ("GET /api/conversations", get("/api/conversations", headers=ANN)),
            ("GET /api/search?q=<sentinel>", get("/api/search", headers=ANN, params={"q": SENTINEL})),
            ("GET /api/search?q=flagged", get("/api/search", headers=ANN, params={"q": "flagged"})),
            ("GET /api/search?q=stair", get("/api/search", headers=ANN, params={"q": "stair"})),
            ("GET /api/review/queue", get("/api/review/queue", headers=ANN)),
            ("GET /api/review/{mid}", item),
            ("POST /api/review/{mid}/signoff", post(f"/api/review/{mid}/signoff", headers=ANN,
                                                    json={"decision": "approved", "artifact_hash": item.json()["item"]["artifact_hash"]})),
            ("GET /api/jobs/{id}/annotated", get(f"/api/jobs/{job_id}/annotated", headers=ANN))]
    return out


def carries(response) -> bool:
    """Search echoes the query it was given, so only what it found is examined there."""
    body = response.text
    if response.request.url.path == "/api/search" and response.status_code == 200:
        body = json.dumps(response.json()["groups"])
    return SENTINEL in body or SENTINEL in json.dumps(dict(response.headers))


ROUTES_WALKED: set = set()
for label, output_extra, envelope_extra in SHAPES:
    job_id, cid = run_review(ANN, output_extra, envelope_extra)
    walked = member_routes(job_id, cid)
    ROUTES_WALKED |= {name for name, _ in walked}
    failed = [name for name, r in walked if r.status_code >= 500]
    check(f"[{label}] every route answers", not failed, str(failed))
    leaking = [name for name, r in walked if carries(r)]
    check(f"[{label}] no member response carries the sentinel", not leaking, "leaks on: " + "; ".join(leaking))
    stored = S.job_result_message(job_id)
    check(f"[{label}] the stored result is whole", SENTINEL in json.dumps(stored["meta"]["raw"]))
    check(f"[{label}] the stored conversation text does not carry it", SENTINEL not in stored["content"], stored["content"][:200])
    check(f"[{label}] the member is never sent the field itself",
          all('"rejected_candidates"' not in r.text and '\\"rejected_candidates\\"' not in r.text for _, r in walked), "")
check("thirteen exits walked per shape", len(ROUTES_WALKED) == 13, str(sorted(ROUTES_WALKED)))

# ── the count is still what the SPA reads, where the orchestrator's own list was ──
job_id, cid = run_review(ANN, {"rejected_candidates": [RECORD, RECORD]}, {})
out = client.get(f"/api/jobs/{job_id}/result", headers=ANN).json()["result"]["output"]
check("the canonical list is replaced by its count", out.get("rejected_candidates_count") == 2 and "rejected_candidates" not in out, json.dumps(out)[:200])
job_id, cid = run_review(ANN, {"rejected_candidates": {"a": RECORD}}, {})
out = client.get(f"/api/jobs/{job_id}/result", headers=ANN).json()["result"]["output"]
check("a mapping there is counted too", out.get("rejected_candidates_count") == 1, json.dumps(out)[:200])
job_id, cid = run_review(ANN, {"sheets_indexed": 3}, {})
whole = client.get(f"/api/jobs/{job_id}/result", headers=ANN).json()
check("a result with no such field is returned exactly as it is", whole == RESULTS[job_id] and "rejected_candidates_count" not in json.dumps(whole))
job_id, cid = run_review(ANN, {"summary": "", "sheets_indexed": 3}, {})
client.get(f"/api/jobs/{job_id}/result", headers=ANN)
check("a summary-less result with no such field keeps its derived text unchanged",
      S.job_result_message(job_id)["content"] == json.dumps(RESULTS[job_id]["result"]["output"], indent=2))

# ── the admin is unaffected ──
for label, output_extra, envelope_extra in SHAPES[:7]:
    job_id, cid = run_review(OPS, output_extra, envelope_extra)
    result = client.get(f"/api/jobs/{job_id}/result", headers=OPS)
    conv = client.get(f"/api/conversations/{cid}", headers=OPS)
    check(f"[{label}] the admin's own result is returned whole", result.json() == RESULTS[job_id])
    raw = next(m for m in conv.json()["messages"] if m["role"] == "assistant")["meta"]["raw"]
    check(f"[{label}] and so is the admin's stored message", raw == RESULTS[job_id])
    check(f"[{label}] status and cancel relay it whole to the admin",
          client.get(f"/api/jobs/{job_id}/status", headers=OPS).json() == RESULTS[job_id]
          and client.post(f"/api/jobs/{job_id}/cancel", headers=OPS).json() == RESULTS[job_id])

# ── bounded: a hostile depth neither recurses without limit nor passes through ──
deep: dict = {"rejected_candidates": [RECORD]}
for _ in range(400):
    deep = {"n": deep}
job_id, cid = run_review(ANN, {"vision": deep}, {})
RESULTS[job_id]["result"]["output"]["vision"] = deep
r = client.get(f"/api/jobs/{job_id}/status", headers=ANN)
check("a deeply nested copy is not relayed", r.status_code == 200 and not carries(r), r.text[:120])

print(f"\nALL PASS ({len(PASSED)} checks)")
