"""Proof for plan review's BFF side: running it, a typed question beside it, and who can have the annotated plan. Run with ./build.sh."""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[1]))
TMP = Path(tempfile.mkdtemp(prefix="planroute-"))
os.environ["ALIS_VAULT_KEY_FILE"] = str(TMP / "vault.key")

import store  # noqa: E402

store.DB_PATH = TMP / "uiapi.db"
store.Store.__init__.__defaults__ = (store.DB_PATH,)

import main  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

S = main.store
client = TestClient(main.app)
PASSED: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    if not ok:
        raise SystemExit(f"FAIL: {name} {detail}")
    PASSED.append(name)
    print(f"  ok  {name}")


ann, ben = S.create_user("ann", "correct-horse-battery"), S.create_user("ben", "correct-horse-battery")
ANN = {"Authorization": f"Bearer {S.create_session(ann)}"}
BEN = {"Authorization": f"Bearer {S.create_session(ben)}"}
main.uploads.node_models = lambda url: None
sent: dict = {}
count = iter(range(1, 100))
main.gateway.submit_job = lambda app, **kw: sent.update(kw, application=app) or f"job-{next(count)}"

mode = main.live_modes.by_id("plan_review")
check("Plan Review is a mode", mode is not None and mode["application"] == "plan_review", str(mode))
r = client.post("/api/jobs", headers=ANN, json={"mode": "plan_review", "instruction": "Review this conversation's plan.", "run_review": True})
check("the button runs the review", r.status_code == 200 and sent["application"] == "plan_review", str(sent))
cid, job_id = r.json()["conversation_id"], r.json()["job_id"]
client.post("/api/jobs", headers=ANN, json={"mode": "plan_review", "instruction": "How tall is the guardrail?", "conversation_id": cid})
check("typed text there is a question about the plan, not another review", sent["application"] == "general_assist"
      and sent["parameters"]["mode"] == "knowledge_qa", str(sent))

output = {"files": ["plan.pdf"], "sheets_reviewed": 1, "findings": [], "limits": [], "annotated_file": f"{job_id}.pdf",
          "summary": "Nothing was flagged on 1 sheet(s).", "created_at": "2026-11-07T00:00:00Z"}
main.gateway.result = lambda jid: {"job_id": jid, "status": "needs_review", "requires_human_review": True,
                                  "provenance_summary": "plan review", "result": {"output": output}}
client.get(f"/api/jobs/{job_id}/result", headers=ANN)
msg = [m for m in client.get(f"/api/conversations/{cid}", headers=ANN).json()["messages"] if m["role"] == "assistant"][0]
check("the answer is the written list", msg["content"].startswith("Nothing was flagged"), msg["content"][:80])
check("and links its annotated plan", msg["meta"].get("review_job") == job_id, str(msg["meta"].get("review_job")))

asked = []
main.uploads.review_file = lambda url, jid, session: asked.append((jid, session)) or b"%PDF-1.7 test"
got = client.get(f"/api/jobs/{job_id}/annotated", headers=ANN)
check("its owner can download it, as a PDF", got.status_code == 200 and got.content.startswith(b"%PDF")
      and got.headers["content-type"] == "application/pdf" and "attachment" in got.headers["content-disposition"])
check("from their own conversation's files", asked == [(job_id, cid)], str(asked))
check("nobody else can", client.get(f"/api/jobs/{job_id}/annotated", headers=BEN).status_code == 404)
check("nor without signing in", client.get(f"/api/jobs/{job_id}/annotated").status_code in (401, 403))
main.uploads.review_file = lambda url, jid, session: None
check("a review whose files are gone says so", client.get(f"/api/jobs/{job_id}/annotated", headers=ANN).status_code == 404)
print(f"=== test_plan_review_route: PASS ({len(PASSED)} checks) ===")
