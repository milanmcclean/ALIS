"""Proof for the model picker's server side: real HTTP to a stand-in model server, with memory supplied. Run with ./build.sh."""
from __future__ import annotations

import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.agents.core.base import MODEL_CHOICE, LLMClient  # noqa: E402
from app.orchestrator import models  # noqa: E402
from schemas.common import ModelTier  # noqa: E402

PASSED: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    if not ok:
        raise SystemExit(f"FAIL: {name} {detail}")
    PASSED.append(name)
    print(f"  ok  {name}")


GB = 1_000_000_000
TAGS = [{"name": "chat:small", "size": 20 * GB, "details": {"family": "qwen3moe", "parameter_size": "14B"}},
        {"name": "chat:big", "size": 90 * GB, "details": {"family": "qwen3moe", "parameter_size": "120B"}},
        {"name": "chat:huge", "size": 200 * GB, "details": {"family": "qwen3moe"}},
        {"name": "see:32b", "size": 36 * GB, "details": {"family": "qwen3vl"}},
        {"name": "embed:text", "size": GB // 3, "details": {"family": "nomic-bert"}}]
state = {"loaded": [], "loads": []}


class Ollama(BaseHTTPRequestHandler):
    def _send(self, body):
        data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self._send({"models": TAGS} if self.path == "/api/tags" else {"models": [t for t in TAGS if t["name"] in state["loaded"]]})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        state["loads"].append(body["model"])
        state["loaded"] = [body["model"]]
        self._send({"load_duration": 4_200_000_000})

    def log_message(self, *a):
        pass


server = HTTPServer(("127.0.0.1", 0), Ollama)
threading.Thread(target=server.serve_forever, daemon=True).start()
CFG = {"model_endpoint": f"http://127.0.0.1:{server.server_port}/v1", "model_name": "chat:small",
       "vision_model_name": "see:32b", "vision_model_endpoint": f"http://127.0.0.1:{server.server_port}/v1"}
ROOMY = lambda: (121.0, 110.0)  # noqa: E731
TIGHT = lambda: (121.0, 20.0)   # noqa: E731

inv = models.inventory(CFG, memory=ROOMY)
names = [m["name"] for m in inv["models"]]
check("an embedding model isn't offered", "embed:text" not in names, str(names))
check("the rest are", names == ["chat:small", "chat:big", "chat:huge", "see:32b"], str(names))
by = {m["name"]: m for m in inv["models"]}
check("a model that could never fit says so", by["chat:huge"]["fits_ever"] is False and by["chat:huge"]["fits_now"] is False)
check("one that fits says so", by["chat:small"]["fits_now"] is True)
check("a vision model is marked", by["see:32b"]["vision"] is True and by["chat:small"]["vision"] is False)
check("the sum keeps a reserve", by["chat:big"]["needs_gb"] == 112.5 and by["chat:big"]["fits_now"] is False, str(by["chat:big"]))

res = models.load(CFG, "chat:small", memory=ROOMY)
check("loading one works, and is timed", state["loads"] == ["chat:small"] and res["seconds"] >= 0 and res["load_seconds"] == 4.2 and res["already_loaded"] is False, str(res))
check("the inventory says it's loaded", {m["name"]: m["loaded"] for m in models.inventory(CFG, memory=ROOMY)["models"]}["chat:small"] is True)
check("and remembers the load time", {m["name"]: m["last_load_seconds"] for m in models.inventory(CFG, memory=ROOMY)["models"]}["chat:small"] is not None)
route = models.inventory(CFG, memory=ROOMY)["routing"]
check("everyday routing distinguishes resident Ollama state", route["everyday"]["available"] is True
      and route["everyday"]["resident"] is True and route["everyday"]["state"] == "resident", str(route["everyday"]))
check("vision routing reports installed but not resident", route["vision"]["available"] is True
      and route["vision"]["resident"] is False and route["vision"]["state"] == "available", str(route["vision"]))
for name, memory, why in (("chat:huge", ROOMY, "bigger than the machine"), ("chat:big", TIGHT, "more than is free"), ("not:installed", ROOMY, "not installed")):
    state["loads"].clear()
    try:
        models.load(CFG, name, memory=memory)
        refused = ""
    except models.ModelUnavailable as e:
        refused = str(e)
    check(f"{why}: refused, with no load attempted", refused and state["loads"] == [], refused)
state["loaded"] = ["see:32b"]
check("a model already loaded counts toward what can be freed", {m["name"]: m["fits_now"] for m in models.inventory(CFG, memory=lambda: (121.0, 30.0))["models"]}["chat:small"] is True)
check("and one already loaded always fits", {m["name"]: m["fits_now"] for m in models.inventory(CFG, memory=lambda: (121.0, 1.0))["models"]}["see:32b"] is True)
state["loaded"] = []

# --- which model a job really calls ---
seen = {}
real = LLMClient(dict(CFG, model_tiers={}, vision_model_name="see:32b"))
real._residency = lambda ep: None
real._client = lambda endpoint: SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=lambda **k: seen.update(k) or SimpleNamespace(
    choices=[SimpleNamespace(message=SimpleNamespace(content="ok"), finish_reason="stop")]))))
real.complete("hi")
check("with no choice, the configured model answers", seen["model"] == "chat:small", seen["model"])
token = MODEL_CHOICE.set("chat:big")
real.complete("hi")
check("with a choice, it does", seen["model"] == "chat:big", seen["model"])
real.complete("read this", tier=ModelTier.vision)
check("but reading a sheet stays with the vision model", seen["model"] == "see:32b", seen["model"])
MODEL_CHOICE.reset(token)
real.complete("hi")
check("and the choice ends with the job", seen["model"] == "chat:small", seen["model"])
print(f"=== test_models: PASS ({len(PASSED)} checks) ===")
