"""Proof for the picker's BFF side: real routes, with a stand-in compute node over HTTP. Run with ./build.sh."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[1]))
TMP = Path(tempfile.mkdtemp(prefix="picker-"))
os.environ["ALIS_VAULT_KEY_FILE"] = str(TMP / "vault.key")

import store  # noqa: E402

store.DB_PATH = TMP / "uiapi.db"
store.Store.__init__.__defaults__ = (store.DB_PATH,)

import main  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

S = main.store
client = TestClient(main.app)
PASSED: list[str] = []
PW = "correct-horse-battery"


def check(name: str, ok: bool, detail: str = "") -> None:
    if not ok:
        raise SystemExit(f"FAIL: {name} {detail}")
    PASSED.append(name)
    print(f"  ok  {name}")


def row(name, fits_ever=True, fits_now=True, loaded=False, needs=40.0):
    return {"name": name, "family": "x", "parameters": "30B", "quantization": "Q8", "size_gb": 32.0, "needs_gb": needs, "vision": "vl" in name,
            "loaded": loaded, "fits_ever": fits_ever, "fits_now": fits_now, "last_load_seconds": None}


node = {"models": [row("one"), row("two-vl"), row("huge", fits_ever=False, fits_now=False), row("tight", fits_now=False)], "default": "one", "refuse": False, "loads": [], "up": True}


class Node(BaseHTTPRequestHandler):
    def _send(self, status, body):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if not node["up"]:
            return self._send(503, {"detail": "down"})
        body = {"models": node["models"], "default": node["default"], "memory_total_gb": 121.0, "memory_available_gb": 90.0}
        if node.get("routing"):
            body["routing"] = node["routing"]
        self._send(200, body)

    def do_POST(self):
        name = json.loads(self.rfile.read(int(self.headers["Content-Length"])))["model"]
        if name == "tight":
            return self._send(409, {"detail": "tight needs about 40 GB, and this node doesn't have that free right now."})
        node["loads"].append(name)
        self._send(200, {"model": name, "seconds": 12.5, "already_loaded": False, "load_seconds": 11.0})

    def log_message(self, *a):
        pass


server = HTTPServer(("127.0.0.1", 0), Node)
threading.Thread(target=server.serve_forever, daemon=True).start()
main.ORCH_URL = f"http://127.0.0.1:{server.server_port}"
admin_id = S.create_user("admin", PW, role=store.ADMIN_ROLE)
ann_id, ben_id = S.create_user("ann", PW), S.create_user("ben", PW)
head = lambda uid: {"Authorization": f"Bearer {S.create_session(uid)}"}  # noqa: E731
ADMIN, ANN, BEN = head(admin_id), head(ann_id), head(ben_id)

res = client.get("/api/engines", headers=ANN).json()
ids = [e["id"] for e in res["engines"]]
check("a user is offered what could fit, not what never could", ids == ["local:one", "local:two-vl", "local:tight"], str(ids))
check("each is labelled on-prem and shared", all(e["where"] == "on-prem" and e["shared"] for e in res["engines"]))
check("they start on the default", res["selected"] == "local:one" and [e["is_default"] for e in res["engines"]] == [True, False, False])
check("it needs a session", client.get("/api/engines").status_code == 401)

res = client.put("/api/me/engine", headers=ANN, json={"engine": "local:two-vl"})
check("switching loads it, and says how long", res.status_code == 200 and res.json()["seconds"] == 12.5 and node["loads"] == ["two-vl"], res.text)
check("it's saved for that user", client.get("/api/engines", headers=ANN).json()["selected"] == "local:two-vl")
check("and nobody else", client.get("/api/engines", headers=BEN).json()["selected"] == "local:one")
res = client.put("/api/me/engine", headers=ANN, json={"engine": "local:tight"})
check("one that doesn't fit now is refused, with the reason", res.status_code == 409 and "doesn't have that free" in res.text, res.text)
check("and the working choice stays", client.get("/api/engines", headers=ANN).json()["selected"] == "local:two-vl")
for bad, why in (("local:huge", "too big for the machine"), ("local:nope", "not installed"), ("two-vl", "no kind"), ("cloud:anything", "a kind that isn't offered")):
    check(f"{why}: refused", client.put("/api/me/engine", headers=ANN, json={"engine": bad}).status_code == 400)
check("the old settings route can't set it around these checks", client.put("/api/me/settings/engine", headers=ANN, json={"value": "local:huge"}).status_code == 400)

sent = {}
real_submit = main.gateway.submit_job
main.gateway.submit_job = lambda app, **kw: sent.update(kw) or "job-1"
check("a job carries the user's model", client.post("/api/jobs", headers=ANN, json={"mode": "knowledge_qa", "instruction": "q"}).status_code == 200 and sent["parameters"]["model"] == "two-vl", str(sent))
client.post("/api/jobs", headers=BEN, json={"mode": "knowledge_qa", "instruction": "q"})
check("another user's carries theirs", sent["parameters"]["model"] == "one", str(sent))

# --- the admin ---
check("a user can't see the policy", client.get("/api/admin/models", headers=ANN).status_code == 404)
res = client.get("/api/admin/models", headers=ADMIN).json()
check("the admin sees every model, memory, and the policy", {m["name"] for m in res["models"]} == {"one", "two-vl", "huge", "tight"} and res["memory_total_gb"] == 121.0 and res["default"] == "one")
for body, why in (({"default": "one", "allowed": ["one", "huge"]}, "a model that could never fit"), ({"default": "nope", "allowed": ["nope"]}, "one not installed"),
                  ({"default": "two-vl", "allowed": ["one"]}, "a default outside the set"), ({"default": "one", "allowed": []}, "an empty set")):
    check(f"{why} is refused", client.put("/api/admin/models", headers=ADMIN, json=body).status_code == 400)
check("a valid policy saves", client.put("/api/admin/models", headers=ADMIN, json={"default": "one", "allowed": ["one"]}).status_code == 200)
check("and users are offered only that", [e["id"] for e in client.get("/api/engines", headers=ANN).json()["engines"]] == ["local:one"])
check("a user on a withdrawn model falls back to the default", client.get("/api/engines", headers=ANN).json()["selected"] == "local:one")
client.post("/api/jobs", headers=ANN, json={"mode": "knowledge_qa", "instruction": "q"})
check("and so do their jobs", sent["parameters"]["model"] == "one", str(sent))
check("a withdrawn model can't be chosen", client.put("/api/me/engine", headers=ANN, json={"engine": "local:two-vl"}).status_code == 400)
# --- what was uploaded last comes from this user's own records, and only goes with a question that could ask ---
sent.clear()
client.post("/api/jobs", headers=ANN, json={"mode": "knowledge_qa", "instruction": "What is the ceiling height?"})
check("an unrelated question carries no upload history", "your_uploads" not in sent["parameters"], str(sent))
client.post("/api/jobs", headers=ANN, json={"mode": "knowledge_qa", "instruction": "What is the most recent upload?"})
check("with none, it says none", sent["parameters"]["your_uploads"] == [], str(sent))
conv = S.create_conversation(ann_id, "Pool fence", "knowledge_qa")
conv_id = conv if isinstance(conv, str) else conv["id"]
S.record_upload("u1", conv_id, ann_id, "j1", "RFI_02-24-2021.pdf", 10, "a" * 64)
S.db.execute("UPDATE uploads SET created_at = 1000000 WHERE upload_id = 'u1'")
S.record_upload("u2", conv_id, ann_id, "j2", "Later.pdf", 10, "b" * 64)
S.db.commit()
client.post("/api/jobs", headers=ANN, json={"mode": "knowledge_qa", "instruction": "What is the most recent upload?"})
mine = sent["parameters"]["your_uploads"]
check("newest first, by when it really arrived", [u["filename"] for u in mine] == ["Later.pdf", "RFI_02-24-2021.pdf"], str(mine))
check("the date is the upload's, not the filename's", "1970" in mine[1]["when"] and "2021" not in mine[1]["when"], str(mine))
check("the conversation is named", mine[0]["conversation"] == "Pool fence", str(mine))
client.post("/api/jobs", headers=BEN, json={"mode": "knowledge_qa", "instruction": "What is the most recent upload?"})
check("another user never gets them", sent["parameters"]["your_uploads"] == [], str(sent))
client.post("/api/jobs", headers=ANN, json={"mode": "research", "instruction": "What documents were uploaded?"})
check("research carries them too", len(sent["parameters"]["your_uploads"]) == 2, str(sent))
main.gateway.submit_job = real_submit
node["routing"] = {
    "heavy": {"tier": "heavy", "model": "nemotron-120b", "service": "vllm", "installed": None,
              "available": False, "resident": False, "state": "not_running", "endpoint": "http://127.0.0.1:8000"},
}
res = client.get("/api/engines", headers=ANN).json()
names = [e["name"] for e in res["engines"]]
check("configured vLLM appears even when Ollama does not list it", "nemotron-120b" in names, str(names))
heavy = next(e for e in res["engines"] if e["name"] == "nemotron-120b")
check("it is not serving without runtime evidence", heavy.get("runtime_state") == "not_running" and heavy.get("resident") is False, str(heavy))
check("internal endpoints stay off the public routing", "endpoint" not in (res.get("routing") or {}).get("heavy", {}), str(res.get("routing")))
node["up"] = False
res = client.get("/api/engines", headers=ANN).json()
check("with the node down, it says so rather than erroring", res == {"engines": [], "selected": None, "available": False}, str(res))
check("switching says so too", client.put("/api/me/engine", headers=ANN, json={"engine": "local:one"}).status_code == 503)

print(f"=== test_model_picker: PASS ({len(PASSED)} checks) ===")
