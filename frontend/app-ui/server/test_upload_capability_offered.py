"""An upload may only declare a capability this server is offering right now.

The rule (main.py, `_declared_capability(..., offered_only=True)`):
  - no capability declared            -> accepted, as always. The deployed SPA declares none on any upload, and
                                         the current SPA declares none when uploading into an existing
                                         conversation, so refusing this would break both.
  - a capability in GET /api/modes    -> accepted (then held to the conversation's recorded capability, 409).
  - anything else                     -> 400 before anything is written or sent: an unknown id, or a built-in
                                         mode that /api/modes is not offering (a feature-flagged mode while its
                                         flag is off).
A conversation with no recorded capability is still never checked for a mismatch.

Run:  PYTHONPATH=frontend uv run --project frontend python frontend/app-ui/server/test_upload_capability_offered.py
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[1]))
TMP = Path(tempfile.mkdtemp(prefix="upload-capability-"))
os.environ.setdefault("ALIS_VAULT_KEY_FILE", str(TMP / "keys" / "test-master.bin"))
os.environ.setdefault("ALIS_ORCH_TOKEN", "test-only-token")

import store  # noqa: E402

store.DB_PATH = TMP / "uiapi.db"
store.Store.__init__.__defaults__ = (store.DB_PATH,)

import main  # noqa: E402
import modes as modes_module  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

S = main.store
client = TestClient(main.app)
PASSED: list[str] = []
PW = "correct-horse-battery"
PDF = b"%PDF-1.7\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"


def check(name: str, ok: bool, detail: str = "") -> None:
    if not ok:
        raise SystemExit(f"FAIL: {name} {detail}")
    PASSED.append(name)
    print(f"  ok  {name}")


ann = S.create_user("ann", PW, email="ann@example.com")
ANN = {"Authorization": f"Bearer {S.create_session(ann)}"}
SUBMITTED: list = []
FORWARDED: list = []
OPENED: dict = {}


def offer(live) -> None:
    """Point the BFF at a compute node offering `live` modes (None = unreachable, so the static list)."""
    main.live_modes.fetch = (lambda: {"modes": live}) if live else (lambda: (_ for _ in ()).throw(RuntimeError("down")))
    main.live_modes._expires = float("-inf")


async def _forward(_url, body, *, session_id, filename, content_length=None, client_sha256=None):
    async for _ in body:
        pass
    FORWARDED.append(session_id)
    n = len(FORWARDED)
    return {"upload_id": f"up-{n:03d}", "job_id": f"upjob-{n:03d}", "filename": filename, "size": len(PDF), "sha256": "a" * 64}


async def _begin(_url, *, session_id, filename, total, sha256=None):
    uid = f"res-{len(OPENED) + 1:03d}"
    OPENED[uid] = session_id
    return {"upload_id": uid, "total": total, "received": 0, "chunk_size": 1024, "filename": filename}


def _submit(application, **kw):
    SUBMITTED.append(application)
    return f"job-{len(SUBMITTED):03d}"


main.uploads.node_models = lambda url: None
main.uploads.forward = _forward
main.uploads.resumable_begin = _begin
main.gateway.submit_job = _submit
offer(None)


def upload(**query):
    return client.post("/api/uploads", headers={**ANN, "Content-Type": "application/pdf"}, params={"filename": "plan.pdf", **query}, content=PDF)


def resumable(**body):
    return client.post("/api/uploads/resumable", headers=ANN, json={"filename": "big.pdf", "total": 10, **body})


def state() -> tuple:
    count = lambda t: S.db.execute(f"SELECT COUNT(*) AS n FROM {t}").fetchone()["n"]  # noqa: E731
    return (count("conversations"), count("messages"), count("jobs"), count("uploads"), count("resumable_uploads"),
            len(SUBMITTED), len(FORWARDED), len(OPENED))


def conversation(cid) -> dict:
    return client.get(f"/api/conversations/{cid}", headers=ANN).json()["conversation"]


offered = {m["id"] for m in client.get("/api/modes").json()["modes"]}
check("with the flag off, /api/modes does not offer image refinement", "rendering_refinement" not in offered and "plan_review" in offered, str(offered))

# ── refused: not offered, or not a capability at all ──
before = state()
r = upload(capability="rendering_refinement")
check("an upload declaring a mode that is not offered is refused", r.status_code == 400, f"{r.status_code} {r.text[:120]}")
check("and nothing was written or sent", state() == before, str(state()))
r = resumable(capability="rendering_refinement")
check("the chunked upload refuses it the same way", r.status_code == 400 and state() == before, f"{r.status_code} {r.text[:120]}")
r = upload(capability="no_such_capability")
check("an unknown capability is refused", r.status_code == 400 and state() == before, r.text[:120])
r = upload(capability="x" * 3000)
check("a long unknown value is refused without being echoed back whole", r.status_code == 400 and len(r.text) < 300 and state() == before,
      f"{r.status_code} {len(r.text)} bytes")
r = upload(capability="../../etc/passwd")
check("a value that is not an id is refused", r.status_code == 400 and state() == before, r.text[:120])

# ── accepted: declared and offered ──
r = upload(capability="plan_review")
plan = r.json().get("conversation_id")
check("an offered capability is accepted and recorded", r.status_code == 202 and conversation(plan)["capability"] == "plan_review", r.text[:200])
r = upload(capability="general_assist")
check("the home's own mode, which /api/modes carries, is accepted", r.status_code == 202
      and "general_assist" in offered and conversation(r.json()["conversation_id"])["capability"] == "general_assist", r.text[:200])

# ── accepted: nothing declared (what the deployed SPA sends, and any upload into an existing conversation) ──
r = upload()
legacy = r.json().get("conversation_id")
check("an upload declaring nothing opens a conversation exactly as before", r.status_code == 202
      and conversation(legacy)["capability"] is None and conversation(legacy)["mode"] == "document_read", r.text[:200])
r = upload(conversation_id=plan)
check("an upload declaring nothing is accepted into a conversation that has a capability", r.status_code == 202
      and conversation(plan)["capability"] == "plan_review", r.text[:200])
r = upload(capability="  ")
check("a blank value counts as nothing declared", r.status_code == 202, r.text[:200])
r = resumable()
check("a chunked upload declaring nothing is accepted", r.status_code == 201, r.text[:200])

# ── a conversation with no recorded capability is never checked for a mismatch ──
r = upload(conversation_id=legacy, capability="research")
check("any offered capability is accepted into a conversation with none recorded", r.status_code == 202
      and conversation(legacy)["capability"] is None, r.text[:200])
before = state()
r = upload(conversation_id=legacy, capability="rendering_refinement")
check("but a value that is not offered is still not a capability there", r.status_code == 400 and state() == before, r.text[:200])
r = upload(conversation_id=plan, capability="research")
check("a different offered capability into a held conversation is still the 409", r.status_code == 409
      and r.headers.get("x-alis-error") == "capability_mismatch", r.text[:200])

# ── jobs are unchanged ──
r = client.post("/api/jobs", headers=ANN, json={"mode": "general_assist", "instruction": "Hello.", "capability": "general_assist"})
check("a job declaring its own mode is accepted as before", r.status_code == 200, r.text[:200])
r = client.post("/api/jobs", headers=ANN, json={"mode": "plan_review", "instruction": "Hello.", "capability": "y" * 3000})
check("a job with a long unknown capability is refused without echoing it whole", r.status_code == 400 and len(r.text) < 300, f"{r.status_code} {len(r.text)}")

# ── when the compute node offers the flagged mode, an upload may declare it ──
offer([*modes_module.UNFLAGGED_MODES, modes_module.MODES_BY_ID["rendering_refinement"]])
check("with the flag on, /api/modes offers image refinement", "rendering_refinement" in {m["id"] for m in client.get("/api/modes").json()["modes"]})
r = upload(capability="rendering_refinement")
check("and an upload declaring it is accepted", r.status_code == 202
      and conversation(r.json()["conversation_id"])["capability"] == "rendering_refinement", r.text[:200])

print(f"\n=== test_upload_capability_offered: PASS ({len(PASSED)} checks) ===")
