#!/usr/bin/env python3
"""Source-level model lifecycle contracts using a local stub server.

Not hardware inference. Does not load 30B/120B. Proves telemetry honesty:
installed-but-idle, unreachable endpoint, inactive vLLM, invalid names.
"""
from __future__ import annotations

import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.orchestrator import models  # noqa: E402

FAILED: list[str] = []


def check(label: str, ok: bool, detail: str = "") -> None:
    if ok:
        print(f"  [PASS] {label}" + (f": {detail}" if detail else ""))
        return
    FAILED.append(label)
    print(f"  [FAIL] {label}" + (f": {detail}" if detail else ""))


class OllamaStub(BaseHTTPRequestHandler):
    tags = [{"name": "qwen3:30b", "size": 20_000_000_000, "details": {"family": "qwen3moe"}}]
    loaded: list[str] = []
    hang = False

    def _send(self, code: int, body: dict):
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.hang:
            return
        if self.path == "/api/tags":
            self._send(200, {"models": self.tags})
            return
        if self.path == "/api/ps":
            self._send(200, {"models": [t for t in self.tags if t["name"] in self.loaded]})
            return
        if self.path == "/models":
            self._send(404, {"error": "not vllm"})
            return
        self._send(404, {})

    def log_message(self, *_a):
        pass


def serve(handler) -> HTTPServer:
    server = HTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


ollama = serve(OllamaStub)
base = f"http://127.0.0.1:{ollama.server_port}"
cfg = {
    "model_endpoint": f"{base}/v1",
    "model_name": "qwen3:30b",
    "vision_model_endpoint": f"{base}/v1",
    "vision_model_name": "missing-vision",
    "model_tiers": {
        "everyday": {"endpoint": f"{base}/v1", "model": "qwen3:30b"},
        "heavy": {"endpoint": "http://127.0.0.1:9/v1", "model": "nemotron-120b"},
        "vision": {"endpoint": f"{base}/v1", "model": "missing-vision"},
    },
}

inv = models.inventory(cfg, memory=lambda: (128.0, 64.0))
idle = next(m for m in inv["models"] if m["name"] == "qwen3:30b")
check("installed but idle Ollama model is available and not resident", idle["loaded"] is False)
routing = models.routing_status(cfg, inv["models"])
check("everyday idle model is available-to-serve, not resident",
      routing["everyday"]["available"] is True and routing["everyday"]["resident"] is False,
      str(routing["everyday"]))
check("unavailable vLLM heavy endpoint is not advertised as resident",
      routing["heavy"]["resident"] is False and routing["heavy"]["state"] in {"unreachable", "timeout", "not_running"},
      str(routing["heavy"]))
check("invalid/missing vision model is not resident",
      routing["vision"]["resident"] is False, str(routing["vision"]))

down = models.routing_status({
    "model_endpoint": "http://127.0.0.1:9/v1",
    "model_name": "qwen3:30b",
    "heavy_model_endpoint": "http://127.0.0.1:9/v1",
    "heavy_model_name": "x",
    "vision_model_endpoint": "http://127.0.0.1:9/v1",
    "vision_model_name": "y",
}, [])
check("unreachable Ollama endpoint is explicit, not available",
      down["everyday"]["available"] is False and down["everyday"]["state"] in {"unreachable", "unconfigured", "unavailable"})

try:
    models.require_fits(cfg, "not-a-model", memory=lambda: (128.0, 64.0))
    named = False
except models.ModelUnavailable:
    named = True
check("invalid model identifier raises ModelUnavailable", named)

# Internal endpoint strings may exist in routing for operators; inventory names must not
# include Authorization headers.
blob = json.dumps(inv)
check("inventory does not leak bearer credentials", "bearer " not in blob.lower() and "authorization" not in blob.lower())

ollama.shutdown()
if FAILED:
    print(f"\n{len(FAILED)} model serving contract(s) failed")
    raise SystemExit(1)
print("\n[PASS] model serving contracts (stubbed endpoints, not GPU inference)")
