"""Proof that the health report reads the real services, not the configuration.

Small HTTP servers stand in for the model server, Qdrant and the OCR service, so "up" here means something
answered on that port, and "down" means nothing did or it said the wrong thing. Run with ./build.sh.
"""
from __future__ import annotations

import json
import socket
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.orchestrator.health import service_report  # noqa: E402

PASSED: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    if not ok:
        raise SystemExit(f"FAIL: {name} {detail}")
    PASSED.append(name)
    print(f"  ok  {name}")


def serve(routes: dict) -> str:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            status, body = routes.get(self.path, (404, {}))
            data = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{server.server_port}"


def dead_port() -> str:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return f"http://127.0.0.1:{s.getsockname()[1]}"


class Queue:
    def __init__(self, up=True):
        self.up = up

    def pending(self):
        if not self.up:
            raise ConnectionError("no redis")
        return 0


models = serve({"/v1/models": (200, {"data": [{"id": "chat-model"}, {"id": "embed-model"}]})})
qdrant = serve({"/collections/kb": (200, {"result": {"status": "green", "points_count": 2181}})})
yellow = serve({"/collections/kb": (200, {"result": {"status": "red", "points_count": 3}})})
ocr = serve({"/": (404, {})})
broken = serve({"/": (500, {})})
comfy = serve({"/system_stats": (200, {})})

GOOD = {
    "model_endpoint": f"{models}/v1", "model_name": "chat-model",
    "embedding_endpoint": f"{models}/v1", "embedding_model": "embed-model", "embedding_backend": "openai_compat",
    "vector_store_backend": "qdrant", "vector_store_url": qdrant, "vector_store_collection": "kb",
    "queue_backend": "redis", "queue_url": "redis://127.0.0.1:6379/0",
    "vision_backend": "nemotron_parse", "parse_endpoint": ocr,
    "rendering_backend": "flux", "comfyui_endpoint": comfy, "image_refinement_enabled": True,
}

report = service_report(GOOD, Queue())
check("every configured service is reported", set(report) == {"model", "embedding", "qdrant", "redis", "ocr", "rendering"},
      str(report))
check("all of them up when they answer", all(s["state"] == "active" for s in report.values()), str(report))
port = models.rsplit(":", 1)[1]
check("the card names the port it really asked", f":{port}" in report["model"]["detail"], report["model"]["detail"])
check("and the model", "chat-model" in report["model"]["detail"], report["model"]["detail"])
check("qdrant reports its real point count", "2181 points" in report["qdrant"]["detail"], report["qdrant"]["detail"])

r = service_report({**GOOD, "model_name": "a-model-it-does-not-have"}, Queue())
check("a server without the model is down, though the port is open", r["model"]["state"] == "down"
      and "doesn't serve" in r["model"]["detail"], str(r["model"]))
r = service_report({**GOOD, "model_endpoint": f"{dead_port()}/v1"}, Queue())
check("a closed model port is down", r["model"]["state"] == "down", str(r["model"]))
r = service_report({**GOOD, "vector_store_url": yellow}, Queue())
check("qdrant says its own status", r["qdrant"]["state"] == "red", str(r["qdrant"]))
r = service_report({**GOOD, "vector_store_url": dead_port()}, Queue())
check("a closed qdrant port is down", r["qdrant"]["state"] == "down", str(r["qdrant"]))
r = service_report(GOOD, Queue(up=False))
check("redis that doesn't answer is down", r["redis"]["state"] == "down", str(r["redis"]))
r = service_report({**GOOD, "parse_endpoint": broken}, Queue())
check("an OCR service answering 500 is down", r["ocr"]["state"] == "down", str(r["ocr"]))
r = service_report({**GOOD, "comfyui_endpoint": dead_port()}, Queue())
check("rendering that isn't running is down", r["rendering"]["state"] == "down", str(r["rendering"]))

r = service_report({**GOOD, "image_refinement_enabled": False, "comfyui_endpoint": dead_port()}, Queue())
check("on hold, rendering isn't a service, so no red card", "rendering" not in r, str(r))

r = service_report({"vector_store_backend": "memory", "queue_backend": "memory", "embedding_backend": "hash",
                      "vision_backend": "stub", "rendering_backend": "stub"}, Queue())
check("a stub backend isn't reported as a service", r == {}, str(r))

print(f"=== test_health_services: PASS ({len(PASSED)} checks) ===")
