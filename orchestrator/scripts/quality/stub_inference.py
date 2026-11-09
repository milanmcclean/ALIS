"""Loopback chat-completions adapter for isolated qualification.

Labeled simulated inference. Does not load weights, does not call Spark Ollama/vLLM.
Delay is bounded and configurable so mixed-workload tests can exercise queue wait.
"""
from __future__ import annotations

import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def start_stub(*, delay_ms: int | None = None) -> tuple[str, ThreadingHTTPServer]:
    delay = delay_ms if delay_ms is not None else int(os.environ.get("ALIS_QE_STUB_DELAY_MS", "80"))
    hits = {"n": 0}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args) -> None:
            return

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b"{}"
            try:
                body = json.loads(raw.decode() or "{}")
            except json.JSONDecodeError:
                body = {}
            hits["n"] += 1
            if delay > 0:
                threading.Event().wait(delay / 1000.0)
            prompt = ""
            for msg in body.get("messages") or []:
                prompt += str(msg.get("content") or "")
            answer = (
                "SIMULATED_INFERENCE: this adapter is not a model. "
                "No document was read. Roof area is not claimed."
            )
            if "models" in prompt.lower():
                answer = "SIMULATED_INFERENCE: no production model is loaded in this isolated suite."
            payload = {
                "id": f"qe-stub-{hits['n']}",
                "object": "chat.completion",
                "choices": [{"index": 0, "message": {"role": "assistant", "content": answer},
                             "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 1, "completion_tokens": 8, "total_tokens": 9},
                "alis_qe": {"simulated": True, "delay_ms": delay},
            }
            blob = json.dumps(payload).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(blob)))
            self.end_headers()
            self.wfile.write(blob)

        def do_GET(self) -> None:  # noqa: N802
            blob = json.dumps({"ok": True, "simulated": True, "hits": hits["n"]}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(blob)))
            self.end_headers()
            self.wfile.write(blob)

    server = _Server(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    host, port = server.server_address[:2]
    return f"http://{host}:{port}/v1", server
