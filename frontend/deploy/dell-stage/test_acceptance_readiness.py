#!/usr/bin/env python3
"""post_install_acceptance.py waits, bounded, for the origin and BFF to answer.

Units report active before they listen, so acceptance run straight after
`systemctl start` saw a refused connection. Stub servers stand in for the
installed origin and BFF. Not production.
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
TOOL = HERE / "post_install_acceptance.py"
PASSED: list[str] = []
FAILED: list[str] = []


def check(label: str, ok: bool, detail: str = "") -> None:
    (PASSED if ok else FAILED).append(label)
    print(f"  {'ok  ' if ok else 'FAIL'}  {label}" + (f": {detail}" if detail and not ok else ""))


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class Stub:
    """An origin or BFF that starts listening after `delay` and can answer 503 for a while."""

    def __init__(self, port: int, delay: float = 0.0, unhealthy_for: float = 0.0) -> None:
        self.port, self.methods, self.server = port, [], None
        self.unhealthy_until = 0.0
        stub = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args) -> None:
                pass

            def _send(self, code: int, body: bytes, kind: str) -> None:
                self.send_response(code)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:  # noqa: N802
                stub.methods.append(f"GET {self.path}")
                if time.monotonic() < stub.unhealthy_until:
                    return self._send(503, b"starting", "text/plain")
                if self.path == "/api/health":
                    return self._send(200, json.dumps({"ui_api": "ok"}).encode(), "application/json")
                if self.path == "/":
                    return self._send(200, b'<html><div id="root"></div></html>', "text/html")
                return self._send(404, b"{}", "application/json")

            def do_POST(self) -> None:  # noqa: N802
                stub.methods.append(f"POST {self.path}")
                self._send(404, b"{}", "application/json")

        def start() -> None:
            stub.unhealthy_until = time.monotonic() + unhealthy_for
            stub.server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
            threading.Thread(target=stub.server.serve_forever, daemon=True).start()

        self.timer = threading.Timer(delay, start)
        self.timer.start()

    def stop(self) -> None:
        self.timer.cancel()
        if self.server:
            self.server.shutdown()
            self.server.server_close()


def run_tool(origin: int, api: int, scratch: Path, ready_timeout: str | None) -> tuple[int, str, float]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("ALIS_ACCEPTANCE_")}
    env.update({
        "ALIS_ACCEPTANCE_ORIGIN": f"http://127.0.0.1:{origin}",
        "ALIS_ACCEPTANCE_API": f"http://127.0.0.1:{api}",
        "ALIS_ACCEPTANCE_DEST": str(scratch),
        "ALIS_ACCEPTANCE_MODE": "readonly",
    })
    if ready_timeout is not None:
        env["ALIS_ACCEPTANCE_READY_TIMEOUT"] = ready_timeout
    started = time.monotonic()
    proc = subprocess.run([sys.executable, str(TOOL)], env=env, capture_output=True, text=True, timeout=120)
    return proc.returncode, proc.stdout + proc.stderr, time.monotonic() - started


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        scratch = Path(tmp)

        # The race as installed before this change: no wait, services listening 2 s later.
        origin, api = free_port(), free_port()
        stubs = [Stub(origin, delay=2.0), Stub(api, delay=2.0)]
        rc, out, _ = run_tool(origin, api, scratch, "0")
        for s in stubs:
            s.stop()
        check("without a wait, a check straight after start sees a refused connection",
              "[FAIL] 1 running frontend served: HTTP 599" in out, out[-600:])
        check("and a wait of 0 adds no readiness row", "] 0 origin and BFF answer" not in out, out[-600:])

        # The same start, with the wait.
        origin, api = free_port(), free_port()
        stubs = [Stub(origin, delay=2.0), Stub(api, delay=2.0)]
        rc, out, _ = run_tool(origin, api, scratch, "20")
        for s in stubs:
            s.stop()
        check("with the wait, the late services are seen", "[PASS] 0 origin and BFF answer: after" in out, out[-600:])
        check("and the first real check then passes", "[PASS] 1 running frontend served" in out, out[-600:])
        check("readiness only waits; content is still checked", "[FAIL] 1 index.html hash" in out, out[-600:])

        # Listening but never healthy: the wait alone runs, and it only reads.
        origin, api = free_port(), free_port()
        stubs = [Stub(origin), Stub(api, unhealthy_for=600)]
        rc, out, _ = run_tool(origin, api, scratch, "2")
        for s in stubs:
            s.stop()
        check("an unhealthy BFF fails readiness with its status", rc == 1 and "BFF /api/health: HTTP 503" in out, out[-600:])
        check("the wait sends only GET /, GET /api/health",
              stubs[0].methods and stubs[1].methods and all(m in ("GET /", "GET /api/health") for s in stubs for m in s.methods),
              str([s.methods for s in stubs]))

        # A BFF that answers but is not healthy yet: readiness requires HTTP 200.
        origin, api = free_port(), free_port()
        stubs = [Stub(origin), Stub(api, unhealthy_for=2.5)]
        rc, out, elapsed = run_tool(origin, api, scratch, "20")
        for s in stubs:
            s.stop()
        check("a 503 from the BFF is not ready", "[PASS] 0 origin and BFF answer: after" in out and elapsed >= 2.4,
              f"elapsed={elapsed:.1f}s {out[-400:]}")

        # Nothing ever listens: bounded, explicit, and stops before the suite.
        origin, api = free_port(), free_port()
        rc, out, elapsed = run_tool(origin, api, scratch, "2")
        check("never ready fails", rc == 1 and "[FAIL] 0 origin and BFF answer within 2s" in out, out[-600:])
        check("the failure names both endpoints and why", "origin /: HTTP 599" in out and "BFF /api/health: HTTP 599" in out,
              out[-600:])
        check("the failure says where to look", "systemctl status mcclean-uiapi.service mcclean-frontend.service" in out
              and "journalctl -u mcclean-uiapi.service" in out, out[-600:])
        check("nothing else is checked against services that never answered",
              "] 1 " not in out and "Nothing else was checked" in out, out[-600:])
        check("the wait is bounded by its timeout", elapsed < 2 + 8, f"elapsed={elapsed:.1f}s")

    if FAILED:
        print(f"=== test_acceptance_readiness: FAIL ({len(FAILED)} of {len(PASSED) + len(FAILED)}) ===")
        return 1
    print(f"=== test_acceptance_readiness: PASS ({len(PASSED)} checks) ===")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
