#!/usr/bin/env python3
"""Admin model lifecycle control plane against a STUB orchestrator. Proves admission, conflict
prevention, residency-confirmed status, unsupported handling and audit — without touching any real
model. No production contact; the stub simulates the node's /models and load/unload.
"""
from __future__ import annotations

import json
import os
import socket
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
FRONTEND = HERE.parents[1]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(FRONTEND))

# Mutable stub state: one loadable model that fits, one that can't fit, one already resident.
STATE = {
    "support_ops": True,
    "models": {
        "good:1b": {"name": "good:1b", "loaded": False, "fits_ever": True, "fits_now": True, "needs_gb": 2.0},
        "toobig:120b": {"name": "toobig:120b", "loaded": False, "fits_ever": False, "fits_now": False, "needs_gb": 999.0},
        "busy:7b": {"name": "busy:7b", "loaded": False, "fits_ever": True, "fits_now": False, "needs_gb": 40.0},
        "resident:3b": {"name": "resident:3b", "loaded": True, "fits_ever": True, "fits_now": True, "needs_gb": 3.0},
    },
}


def _inventory() -> dict:
    return {"models": list(STATE["models"].values()), "memory_total_gb": 64.0,
            "memory_available_gb": 30.0, "default": "good:1b"}


class Stub(BaseHTTPRequestHandler):
    def log_message(self, *a):  # quiet
        pass

    def _send(self, code: int, body: dict):
        payload = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self):
        if self.path == "/models":
            return self._send(200, _inventory())
        self._send(404, {"detail": "not found"})

    def do_POST(self):
        if self.path in ("/models/load", "/models/unload") and not STATE["support_ops"]:
            return self._send(404, {"detail": "no such endpoint"})
        length = int(self.headers.get("content-length", 0))
        body = json.loads(self.rfile.read(length) or b"{}")
        name = body.get("model")
        model = STATE["models"].get(name)
        if self.path == "/models/load":
            if not model:
                return self._send(400, {"detail": "no such model"})
            model["loaded"] = True  # the node confirms residency on the next /models
            return self._send(200, {"ok": True})
        if self.path == "/models/unload":
            if not model:
                return self._send(400, {"detail": "no such model"})
            model["loaded"] = False
            return self._send(200, {"ok": True})
        self._send(404, {"detail": "not found"})


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


PORT = free_port()
server = ThreadingHTTPServer(("127.0.0.1", PORT), Stub)
threading.Thread(target=server.serve_forever, daemon=True).start()

_TMP = Path(tempfile.mkdtemp(prefix="alis-modelop-"))
os.environ["ALIS_VAULT_KEY_FILE"] = str(_TMP / "vault.key")
os.environ["ALIS_ORCH_URL"] = f"http://127.0.0.1:{PORT}"
os.environ["ALIS_ORCH_TOKEN"] = "test-only-token"

import store as store_mod  # noqa: E402

store_mod.DB_PATH = _TMP / "uiapi.db"
store_mod.Store.__init__.__defaults__ = (store_mod.DB_PATH,)

import main  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

S = main.store
client = TestClient(main.app, follow_redirects=False)
PW = "pw-Model-123!"
FAILED: list[str] = []


def check(label: str, ok: bool, detail: str = "") -> None:
    print(f"  {'[PASS]' if ok else '[FAIL]'} {label}" + (f": {detail}" if detail and not ok else ""))
    if not ok:
        FAILED.append(label)


admin_id = S.create_user("mdl-admin", PW, email="mdl-admin@example.test", role=store_mod.ADMIN_ROLE)
member_id = S.create_user("mdl-member", PW, email="mdl-member@example.test")
A = {"Authorization": f"Bearer {S.create_session(admin_id)}"}
M = {"Authorization": f"Bearer {S.create_session(member_id)}"}


def load(name, headers=A):
    return client.post("/api/admin/models/load", json={"name": name}, headers=headers)


def unload(name, headers=A):
    return client.post("/api/admin/models/unload", json={"name": name}, headers=headers)


# Admin-only: a member is denied (403, or 404 since admin routes are hidden from non-admins) — never 200.
check("member cannot load", load("good:1b", headers=M).status_code in (403, 404))

# Load a fittable, allowed, non-resident model: accepted and residency CONFIRMED from the node.
r = load("good:1b")
check("load good model ok", r.status_code == 200, f"{r.status_code} {r.text[:120]}")
check("load reports resident+loaded (confirmed by node)",
      r.status_code == 200 and r.json().get("resident") is True and r.json().get("status") == "loaded", r.text[:120])

# Already resident -> conflict.
check("loading an already-resident model is 409", load("resident:3b").status_code == 409)

# Admission: never fits / won't fit now.
check("loading a model that can't ever fit is 409", load("toobig:120b").status_code == 409)
check("loading a model that won't fit now is 409", load("busy:7b").status_code == 409)

# Unknown model.
check("loading an unknown model is 400", load("ghost:1b").status_code == 400)

# Not in the allowed set -> conflict (restrict the policy to exclude good:1b).
S.set_system_setting("models_allowed", ["resident:3b"], "mdl-admin")
S.set_system_setting("models_default", "resident:3b", "mdl-admin")
# good:1b is resident now from the earlier load; unload it first so the allowed-set check is what rejects it.
STATE["models"]["good:1b"]["loaded"] = False
check("loading a model outside the allowed set is 409", load("good:1b").status_code == 409)
S.set_system_setting("models_allowed", ["good:1b", "resident:3b"], "mdl-admin")

# Unload a resident model: confirmed.
r = unload("resident:3b")
check("unload resident model ok+confirmed",
      r.status_code == 200 and r.json().get("resident") is False and r.json().get("status") == "unloaded", r.text[:120])
check("unloading a non-resident model is 409", unload("resident:3b").status_code == 409)

# Conflict guard: an in-flight op for the same model is refused.
main._model_ops_inflight.add("good:1b")
check("an in-flight op blocks a second (409)", load("good:1b").status_code == 409)
main._model_ops_inflight.discard("good:1b")

# Unsupported node: the endpoint 404s -> a clean 501, never a 500.
STATE["support_ops"] = False
check("load against a node without the endpoint is 501", load("good:1b").status_code == 501)
STATE["support_ops"] = True

# The model policy route sits beside load/unload and keeps its own contract: it answers ok and records
# who changed the policy.
r = client.put("/api/admin/models", json={"default": "good:1b", "allowed": ["good:1b", "resident:3b"]}, headers=A)
check("saving the model policy answers ok", r.status_code == 200 and r.json().get("ok") is True, f"{r.status_code} {r.text[:120]}")

# Audit: a successful load and unload were recorded, and so was the policy change.
actions = {r["action"] for r in S.db.execute("SELECT action FROM audit ORDER BY id DESC LIMIT 50")}
check("model load/unload are audited", {"admin.model_load", "admin.model_unload"} <= actions, str(sorted(a for a in actions if "model" in a)))
check("a model policy change is audited", "admin.models_set" in actions, str(sorted(a for a in actions if "model" in a)))

server.shutdown()
print(f"\n{'FAIL' if FAILED else 'PASS'}: test_model_lifecycle ({len(FAILED)} failed)")
sys.exit(1 if FAILED else 0)
