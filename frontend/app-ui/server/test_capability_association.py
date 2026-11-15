"""A conversation belongs to the capability it was opened under, and the server holds it there.

Real BFF routes on a disposable database; only the transport to the compute node is stubbed, and the stub
records every job and upload it is handed, so "refused" is proved as "never sent" and "nothing written".

Covers: the capability is stored at creation and returned; a job or an upload under another capability is
refused with nothing written; a conversation with no recorded capability (every existing one, and any from a
client that doesn't declare it) behaves exactly as it always has; nobody can change a recorded capability;
another user's conversation stays not-found whatever capability is named.

Run:  PYTHONPATH=frontend uv run --project frontend python frontend/app-ui/server/test_capability_association.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[1]))
TMP = Path(tempfile.mkdtemp(prefix="capability-"))
os.environ.setdefault("ALIS_VAULT_KEY_FILE", str(TMP / "keys" / "test-master.bin"))
os.environ.setdefault("ALIS_ORCH_TOKEN", "test-only-token")

import store  # noqa: E402

store.DB_PATH = TMP / "uiapi.db"
store.Store.__init__.__defaults__ = (store.DB_PATH,)

import main  # noqa: E402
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


ann, ben = S.create_user("ann", PW, email="ann@example.com"), S.create_user("ben", PW, email="ben@example.com")
ANN = {"Authorization": f"Bearer {S.create_session(ann)}"}
BEN = {"Authorization": f"Bearer {S.create_session(ben)}"}

# ── the compute node, stubbed at the transport and recording what reaches it ──
SUBMITTED: list[dict] = []
FORWARDED: list[dict] = []
OPENED: dict[str, dict] = {}
main.live_modes.fetch = lambda: (_ for _ in ()).throw(RuntimeError("no orchestrator in this test"))   # static modes
main.uploads.node_models = lambda url: None


def _submit(application, **kw):
    SUBMITTED.append({"application": application, **kw})
    return f"job-{len(SUBMITTED):03d}"


async def _forward(_url, body, *, session_id, filename, content_length=None, client_sha256=None):
    async for _ in body:
        pass
    FORWARDED.append({"session_id": session_id, "filename": filename})
    n = len(FORWARDED)
    return {"upload_id": f"up-{n:03d}", "job_id": f"upjob-{n:03d}", "filename": filename, "size": len(PDF), "sha256": "a" * 64}


async def _begin(_url, *, session_id, filename, total, sha256=None):
    uid = f"res-{len(OPENED) + 1:03d}"
    OPENED[uid] = {"session_id": session_id, "filename": filename, "total": total}
    return {"upload_id": uid, "total": total, "received": 0, "chunk_size": 1024, "filename": filename}


async def _complete(_url, upload_id):
    return {"upload_id": upload_id, "job_id": f"resjob-{upload_id}", "filename": OPENED[upload_id]["filename"],
            "size": OPENED[upload_id]["total"], "sha256": "b" * 64}


main.gateway.submit_job = _submit
main.uploads.forward = _forward
main.uploads.resumable_begin = _begin
main.uploads.resumable_complete = _complete


def job(headers, mode, text, **extra):
    return client.post("/api/jobs", headers=headers, json={"mode": mode, "instruction": text, **extra})


def upload(headers, name="plan.pdf", **query):
    return client.post("/api/uploads", headers={**headers, "Content-Type": "application/pdf"},
                       params={"filename": name, **query}, content=PDF)


def conversation(headers, cid) -> dict:
    return client.get(f"/api/conversations/{cid}", headers=headers).json()


def state() -> tuple:
    """Everything a refused request must leave alone."""
    count = lambda t: S.db.execute(f"SELECT COUNT(*) AS n FROM {t}").fetchone()["n"]  # noqa: E731
    return (count("conversations"), count("messages"), count("jobs"), count("uploads"), count("resumable_uploads"),
            len(SUBMITTED), len(FORWARDED), len(OPENED))


IDS = [m["id"] for m in main.live_modes.current()]
check("the five capabilities are modes here", {"knowledge_qa", "research", "checklist_draft", "plan_review", "document_read"} <= set(IDS), str(IDS))

# ── 1. before: a conversation with no declared capability takes any mode (what production does today) ──
r = job(ANN, "checklist_draft", "Draft from these documents.")
legacy = r.json()["conversation_id"]
check("a job that declares nothing opens a conversation as it always did", r.status_code == 200
      and conversation(ANN, legacy)["conversation"]["mode"] == "checklist_draft")
check("and that conversation has no recorded capability", conversation(ANN, legacy)["conversation"]["capability"] is None)
r = job(ANN, "plan_review", "Review this conversation's plan.", conversation_id=legacy, run_review=True)
check("so a job under another capability is still accepted there (unchanged behaviour)", r.status_code == 200
      and SUBMITTED[-1]["application"] == "plan_review", r.text)
check("its recorded mode is not rewritten by that", conversation(ANN, legacy)["conversation"]["mode"] == "checklist_draft"
      and conversation(ANN, legacy)["conversation"]["capability"] is None)
r = upload(ANN, conversation_id=legacy)
check("an upload into it is accepted", r.status_code == 202 and FORWARDED[-1]["session_id"] == legacy, r.text)
r = upload(ANN, conversation_id=legacy, capability="research")
check("even one that declares a capability, because nothing is recorded to compare with", r.status_code == 202
      and conversation(ANN, legacy)["conversation"]["capability"] is None, r.text)
r = upload(ANN, name="old-style.pdf")
old_upload = r.json()["conversation_id"]
check("an upload that declares nothing opens a document_read conversation, as before",
      conversation(ANN, old_upload)["conversation"]["mode"] == "document_read"
      and conversation(ANN, old_upload)["conversation"]["capability"] is None)

# ── 2. declared at creation: stored once, returned everywhere ──
for mode in ("knowledge_qa", "research", "checklist_draft", "plan_review", "document_read"):
    r = job(ANN, mode, f"Open {mode}.", capability=mode)
    cid = r.json()["conversation_id"]
    got = conversation(ANN, cid)["conversation"]
    check(f"{mode}: a declared capability is stored and returned", r.status_code == 200 and got["capability"] == mode and got["mode"] == mode, json.dumps(got))
    listed = next(c for c in client.get("/api/conversations", headers=ANN).json()["conversations"] if c["id"] == cid)
    check(f"{mode}: Recents carries it", listed["capability"] == mode and listed["mode"] == mode)
r = job(ANN, "plan_review", "Mismatched declaration.", capability="checklist_draft")
check("a job whose declared capability isn't its mode is refused", r.status_code == 400, r.text)
r = job(ANN, "plan_review", "Unknown declaration.", capability="no_such_capability")
check("an unknown capability is refused", r.status_code == 400, r.text)

r = upload(ANN, name="site-plan.pdf", capability="plan_review")
plan = r.json()["conversation_id"]
got = conversation(ANN, plan)["conversation"]
check("an upload that opens a conversation records the capability it was made under", r.status_code == 202
      and got["capability"] == "plan_review" and got["mode"] == "plan_review", json.dumps(got))
check("its upload is still read as a document", S.get_job(r.json()["job_id"])["mode"] == "document_read")
check("an upload declaring an unknown capability is refused before it is sent", (lambda before: (
    upload(ANN, capability="no_such_capability").status_code == 400 and state() == before))(state()))

# ── 3. held: another capability can't post into it, and a refusal writes and sends nothing ──
before = state()
messages_before = conversation(ANN, plan)["messages"]
r = job(ANN, "checklist_draft", "Draft from these documents.", conversation_id=plan, checklist_id="any")
check("a Checklist Drafting job into a Plan Review conversation is refused", r.status_code == 409, r.text)
check("the refusal says which capability the conversation belongs to", "Plan Review" in r.json()["detail"] and "Checklist Drafting" in r.json()["detail"]
      and r.headers.get("x-alis-error") == "capability_mismatch" and r.headers.get("x-alis-conversation-capability") == "plan_review", r.text)
for other in ("knowledge_qa", "research", "document_read", "general_assist"):
    check(f"so is a {other} job", job(ANN, other, "Cross over.", conversation_id=plan).status_code == 409)
r = upload(ANN, name="other.pdf", conversation_id=plan, capability="checklist_draft")
check("an upload declaring another capability is refused", r.status_code == 409 and r.headers.get("x-alis-error") == "capability_mismatch", r.text)
r = client.post("/api/uploads/resumable", headers=ANN, json={"filename": "big.pdf", "total": 10, "conversation_id": plan, "capability": "research"})
check("and a chunked one", r.status_code == 409, r.text)
check("nothing was written and nothing reached the compute node", state() == before, f"{state()} vs {before}")
check("the conversation's messages are exactly what they were", conversation(ANN, plan)["messages"] == messages_before)
check("its capability is unchanged", conversation(ANN, plan)["conversation"]["capability"] == "plan_review")

# ── 4. its own capability keeps working ──
r = job(ANN, "plan_review", "Review this conversation's plan.", conversation_id=plan, run_review=True)
check("the same capability posts into it", r.status_code == 200 and SUBMITTED[-1]["application"] == "plan_review"
      and SUBMITTED[-1]["parameters"]["session_id"] == plan, r.text)
r = job(ANN, "plan_review", "How tall is the guardrail?", conversation_id=plan, capability="plan_review")
check("with or without declaring it again", r.status_code == 200 and SUBMITTED[-1]["application"] == "general_assist", r.text)
r = upload(ANN, name="sheet-2.pdf", conversation_id=plan, capability="plan_review")
check("an upload declaring the same capability is accepted", r.status_code == 202 and FORWARDED[-1]["session_id"] == plan, r.text)
r = upload(ANN, name="sheet-3.pdf", conversation_id=plan)
check("an upload that declares nothing is accepted, so an older client can still add documents", r.status_code == 202, r.text)
check("uploads are grounded on their own conversation only", {f["session_id"] for f in FORWARDED if f["filename"].startswith("sheet-")} == {plan})

# ── 5. chunked uploads carry the capability to the conversation they create ──
r = client.post("/api/uploads/resumable", headers=ANN, json={"filename": "big-set.pdf", "total": 10, "capability": "checklist_draft"})
rid, big = r.json()["upload_id"], r.json()["conversation_id"]
check("a chunked upload opens with a declared capability", r.status_code == 201 and client.get(f"/api/conversations/{big}", headers=ANN).status_code == 404)
r = client.post(f"/api/uploads/resumable/{rid}/complete", headers=ANN)
got = conversation(ANN, big)["conversation"]
check("and its conversation is created under it", r.status_code == 202 and got["capability"] == "checklist_draft" and got["mode"] == "checklist_draft", json.dumps(got))
r = client.post("/api/uploads/resumable", headers=ANN, json={"filename": "plain.pdf", "total": 10})
r2 = client.post(f"/api/uploads/resumable/{r.json()['upload_id']}/complete", headers=ANN)
got = conversation(ANN, r.json()["conversation_id"])["conversation"]
check("one that declares nothing behaves as before", r2.status_code == 202 and got["capability"] is None and got["mode"] == "document_read")
check("an unknown capability on a chunked upload is refused", client.post("/api/uploads/resumable", headers=ANN,
      json={"filename": "x.pdf", "total": 10, "capability": "nope"}).status_code == 400)

# ── 6. nothing rewrites it ──
r = client.patch(f"/api/conversations/{plan}", headers=ANN, json={"title": "Renamed", "starred": True, "capability": "research", "mode": "research"})
got = conversation(ANN, plan)["conversation"]
check("renaming or starring can't change a conversation's capability or mode", r.status_code == 200 and got["title"] == "Renamed"
      and got["capability"] == "plan_review" and got["mode"] == "plan_review", json.dumps(got))
check("no store method updates the column", "SET capability" not in (HERE / "store.py").read_text()
      and "capability = ?" not in (HERE / "store.py").read_text())
writes = [line.strip() for line in (HERE / "store.py").read_text().splitlines() if "UPDATE conversations" in line]
check("every conversation UPDATE names only title, starred or updated_at", writes and all(
    any(f"SET {col}" in line for col in ("title", "starred", "updated_at")) for line in writes), str(writes))

# ── 7. ownership comes first ──
before = state()
check("another user's conversation is not found, whatever capability is named",
      job(BEN, "plan_review", "Mine now.", conversation_id=plan, capability="plan_review").status_code == 404
      and job(BEN, "checklist_draft", "Mine now.", conversation_id=plan).status_code == 404
      and upload(BEN, conversation_id=plan, capability="plan_review").status_code == 404
      and upload(BEN, conversation_id=plan, capability="checklist_draft").status_code == 404
      and client.post("/api/uploads/resumable", headers=BEN, json={"filename": "b.pdf", "total": 10, "conversation_id": plan, "capability": "research"}).status_code == 404)
check("so the refusal never tells a stranger what a conversation is", state() == before)
check("declaring a capability needs a session", client.post("/api/jobs", json={"mode": "plan_review", "instruction": "x", "capability": "plan_review"}).status_code == 401)

# ── 8. existing conversations survive: delete and clear still work on held ones ──
check("a held conversation can be deleted by its owner", client.delete(f"/api/conversations/{big}", headers=ANN).status_code == 200)
check("the others are all still there", {legacy, old_upload, plan} <= {c["id"] for c in client.get("/api/conversations", headers=ANN).json()["conversations"]})

print(f"=== test_capability_association: PASS ({len(PASSED)} checks) ===")
