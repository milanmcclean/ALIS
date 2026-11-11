#!/usr/bin/env python3
"""Model load/unload against a disposable Ollama simulator. Proves the runtime layer: warm-up load,
keep_alive=0 unload, residency confirmed from /api/ps, one-at-a-time locking, admission (fit), and the
already-loaded / already-unloaded / unknown-model paths — plus the HTTP router. No real model, no GPU.
"""
from __future__ import annotations

import json
import socket
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.orchestrator import models  # noqa: E402
from app.server.models import make_models_router  # noqa: E402

# Installed models (tags) and the mutable resident set (ps). generate() mutates residency.
TAGS = [
    {"name": "good:1b", "size": int(2e9), "details": {"family": "llama"}},
    {"name": "big:70b", "size": int(140e9), "details": {"family": "llama"}},
]
RESIDENT: set[str] = set()
# break_ps_on_unload: after an unload request, /api/ps fails, so residency can't be read back.
FLAGS = {"break_ps_on_unload": False, "ps_broken": False}


class Ollama(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, body: dict):
        payload = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self):
        if self.path == "/api/tags":
            return self._send({"models": TAGS})
        if self.path == "/api/ps":
            if FLAGS["ps_broken"]:
                self.send_response(500)
                self.end_headers()
                return
            return self._send({"models": [{"name": n, "size": int(2e9)} for n in RESIDENT]})
        self.send_response(404)
        self.end_headers()

    def do_POST(self):
        length = int(self.headers.get("content-length", 0))
        body = json.loads(self.rfile.read(length) or b"{}")
        name = body.get("model")
        if self.path == "/api/generate":
            installed = {m["name"] for m in TAGS}
            if body.get("keep_alive") == 0:
                RESIDENT.discard(name)
                FLAGS["ps_broken"] = FLAGS["break_ps_on_unload"]
            elif name in installed:
                RESIDENT.add(name)
            return self._send({"load_duration": int(1e9)})
        self.send_response(404)
        self.end_headers()


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


PORT = free_port()
server = ThreadingHTTPServer(("127.0.0.1", PORT), Ollama)
threading.Thread(target=server.serve_forever, daemon=True).start()
CFG = {"model_endpoint": f"http://127.0.0.1:{PORT}"}
BIG = lambda: (64.0, 30.0)  # noqa: E731 — plenty for good:1b, far too little for big:70b

FAILED: list[str] = []


def check(label: str, ok: bool, detail: str = "") -> None:
    print(f"  {'[PASS]' if ok else '[FAIL]'} {label}" + (f": {detail}" if detail and not ok else ""))
    if not ok:
        FAILED.append(label)


def is_loaded(name: str) -> bool:
    return any(m["name"] == name and m["loaded"] for m in models.inventory(CFG, memory=BIG)["models"])


# ---- runtime layer, controlled memory ----
RESIDENT.clear()
r = models.load(CFG, "good:1b", memory=BIG)
check("load warms the model into residency", is_loaded("good:1b") and r.get("already_loaded") is False, str(r))
r = models.load(CFG, "good:1b", memory=BIG)
check("loading an already-resident model reports already_loaded", r.get("already_loaded") is True, str(r))
r = models.unload(CFG, "good:1b", memory=BIG)
check("unload clears residency (keep_alive=0), confirmed from /api/ps", (not is_loaded("good:1b")) and r.get("resident") is False, str(r))
r = models.unload(CFG, "good:1b", memory=BIG)
check("unloading a non-resident model reports already_unloaded", r.get("already_unloaded") is True, str(r))

try:
    models.load(CFG, "big:70b", memory=BIG)
    check("loading a model that doesn't fit is refused", False, "no ModelUnavailable raised")
except models.ModelUnavailable:
    check("loading a model that doesn't fit is refused", True)

try:
    models.load(CFG, "ghost:1b", memory=BIG)
    check("loading an unknown model is refused", False, "no ModelUnavailable raised")
except models.ModelUnavailable:
    check("loading an unknown model is refused", True)

# An accepted unload whose residency can't be read back is reported as unknown, never as unloaded.
models.load(CFG, "good:1b", memory=BIG)
FLAGS["break_ps_on_unload"] = True
r = models.unload(CFG, "good:1b", memory=BIG)
check("unload with unreadable residency reports it unknown, not unloaded", r.get("resident") is None, str(r))
FLAGS.update(break_ps_on_unload=False, ps_broken=False)

# unload never deletes weights: the model is still installed afterwards
check("unload leaves the model installed (weights kept)",
      any(m["name"] == "good:1b" for m in models.inventory(CFG, memory=BIG)["models"]))

# ---- HTTP router ----
# The router calls the runtime functions with their default memory reader. Give those defaults the same fixed
# figure as above, so whether good:1b fits doesn't depend on how much memory the test host happens to have.
from fastapi import FastAPI  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

for fn in (models.inventory, models.require_fits, models.load, models.unload):
    fn.__defaults__ = (BIG,)
RESIDENT.clear()
app = FastAPI()
app.include_router(make_models_router(CFG))
client = TestClient(app)
check("router load good:1b -> 200", client.post("/models/load", json={"model": "good:1b"}).status_code == 200)
check("router unload good:1b -> 200", client.post("/models/unload", json={"model": "good:1b"}).status_code == 200)
check("router load unknown -> 409", client.post("/models/load", json={"model": "ghost:1b"}).status_code == 409)
check("router load oversized -> 409", client.post("/models/load", json={"model": "big:70b"}).status_code == 409)

server.shutdown()
print(f"\n{'FAIL' if FAILED else 'PASS'}: test_model_runtime ({len(FAILED)} failed)")
sys.exit(1 if FAILED else 0)
