#!/usr/bin/env python3
"""The background queue runner runs only when requested and acknowledged.

Part 1 is the policy table. Part 2 starts the real application with a bare request (no acknowledgement):
the runner stays off, /health says why, and exactly one ALERT line is logged. Part 3 starts it in a
subprocess with both keys and sees the runner on. Part 4 runs the redeploy script's health_field helper
against the running application, the check its verification step uses.
"""
from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import tempfile
import textwrap
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
os.environ["ALIS_IGNORE_DEPLOY_OVERLAY"] = "1"
TOKEN = "test-only-runner-token-not-a-secret-0123456789"
os.environ["ALIS_ORCH_TOKEN"] = TOKEN

from app.orchestrator.runner_policy import ACK_VALUE, runner_policy  # noqa: E402

FAILS: list[str] = []
CHECKS = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global CHECKS
    CHECKS += 1
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f" — {detail[:300]}" if detail and not ok else ""))
    if not ok:
        FAILS.append(name)


print("== Part 1: the policy table")
TABLE = [
    ("nothing set", {}, {}, (False, False, False, False)),
    ("config request alone", {"queue_runner_enabled": True}, {}, (True, False, False, True)),
    ("env request alone", {}, {"ALIS_QUEUE_RUNNER_ENABLED": "1"}, (True, False, False, True)),
    ("config request + config ack", {"queue_runner_enabled": True, "queue_runner_ack": "reviewed"}, {}, (True, True, True, False)),
    ("config request + env ack", {"queue_runner_enabled": True}, {"ALIS_QUEUE_RUNNER_ACK": "reviewed"}, (True, True, True, False)),
    ("env request + env ack", {}, {"ALIS_QUEUE_RUNNER_ENABLED": "1", "ALIS_QUEUE_RUNNER_ACK": "reviewed"}, (True, True, True, False)),
    ("ack without a request", {"queue_runner_ack": "reviewed"}, {}, (False, True, False, False)),
    ("a wrong ack word", {"queue_runner_enabled": True, "queue_runner_ack": "yes"}, {}, (True, False, False, True)),
    ("an empty ack", {"queue_runner_enabled": True, "queue_runner_ack": ""}, {}, (True, False, False, True)),
    ("ack with surrounding space", {"queue_runner_enabled": True, "queue_runner_ack": " reviewed "}, {}, (True, True, True, False)),
]
for name, cfg, env, (requested, acknowledged, enabled, enforced) in TABLE:
    policy = runner_policy(cfg, env)
    check(name, (policy["requested"], policy["acknowledged"], policy["enabled"], policy["enforced"] is not None)
          == (requested, acknowledged, enabled, enforced), json.dumps(policy))
check("the enforcement text says how to acknowledge",
      ACK_VALUE in (runner_policy({"queue_runner_enabled": True}, {})["enforced"] or ""))


class Capture(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


print("== Part 2: a bare request on the real application")
os.environ["ALIS_QUEUE_RUNNER_ENABLED"] = "1"
os.environ.pop("ALIS_QUEUE_RUNNER_ACK", None)
cap = Capture()
alerts_logger = logging.getLogger("alis.alerts")
alerts_logger.addHandler(cap)
alerts_logger.setLevel(logging.DEBUG)
from fastapi.testclient import TestClient  # noqa: E402
from app.server import main  # noqa: E402

AUTH = {"Authorization": f"Bearer {TOKEN}"}
with TestClient(main.app) as client:
    runner = client.get("/health", headers=AUTH).json().get("queue_runner") or {}
    check("requested but not acknowledged", runner.get("requested") is True and runner.get("acknowledged") is False, json.dumps(runner))
    check("enabled stays false and the runner is not running", runner.get("enabled") is False and runner.get("running") is False)
    check("health says why", isinstance(runner.get("enforced"), str) and ACK_VALUE in runner["enforced"])
    check("the service itself dispatches HTTP-owned", main._queue_runner_enabled() is False and main._queue_runner is None)
    alert_lines = [r for r in cap.records if r.getMessage().startswith("ALERT queue runner")]
    check("exactly one ALERT line at ERROR", len(alert_lines) == 1 and alert_lines[0].levelno == logging.ERROR,
          json.dumps([r.getMessage() for r in cap.records]))

print("== Part 3: request and acknowledgement together, in a fresh process")
PROBE = textwrap.dedent(f"""
    import json, os, sys
    sys.path.insert(0, {str(ROOT)!r})
    from fastapi.testclient import TestClient
    from app.server import main
    with TestClient(main.app) as client:
        body = client.get("/health", headers={{"Authorization": "Bearer {TOKEN}"}}).json()
        print(json.dumps({{"runner": body.get("queue_runner"), "enabled_fn": main._queue_runner_enabled()}}))
""")
env = {**os.environ, "ALIS_QUEUE_RUNNER_ENABLED": "1", "ALIS_QUEUE_RUNNER_ACK": ACK_VALUE}
proc = subprocess.run([sys.executable, "-c", PROBE], env=env, capture_output=True, text=True, timeout=120, cwd=str(ROOT))
last = (proc.stdout.strip().splitlines() or [""])[-1]
try:
    acked = json.loads(last)
except json.JSONDecodeError:
    acked = {}
runner = acked.get("runner") or {}
check("the probe ran", proc.returncode == 0 and acked, (proc.stdout + proc.stderr)[-600:])
check("with both keys the runner is enabled and running", runner.get("enabled") is True and runner.get("running") is True
      and runner.get("enforced") is None and acked.get("enabled_fn") is True, json.dumps(runner))

print("== Part 4: the redeploy script's health_field helper, as its verification uses it")
with tempfile.TemporaryDirectory(prefix="alis-runner-") as tmp:
    secrets = Path(tmp) / "service.env"
    secrets.write_text(f"ALIS_ORCH_TOKEN={TOKEN}\n")
    port_probe = textwrap.dedent(f"""
        import json, os, socket, sys, threading, time
        sys.path.insert(0, {str(ROOT)!r})
        import uvicorn
        from app.server import main
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]
        print(port, flush=True)
        uvicorn.run(main.app, host="127.0.0.1", port=port, log_level="error")
    """)
    server = subprocess.Popen([sys.executable, "-c", port_probe], env={**os.environ, "ALIS_QUEUE_RUNNER_ENABLED": "", "ALIS_QUEUE_RUNNER_ACK": ""},
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, cwd=str(ROOT))
    try:
        port = int((server.stdout.readline() or "0").strip() or 0)
        import urllib.request
        ready = False
        for _ in range(100):
            try:
                urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{port}/health", headers=AUTH), timeout=1).read()
                ready = True
                break
            except Exception:  # noqa: BLE001
                import time
                time.sleep(0.1)
        check("a real server came up for the helper", ready and port > 0)
        script = ROOT / "deploy" / "redeploy-orchestrator.sh"
        probe = subprocess.run(["bash", "-c", textwrap.dedent(f"""
            set -eu
            SECRETS_FILE={str(secrets)!r}; ORCH_URL='http://127.0.0.1:{port}'; PY={sys.executable!r}
            eval "$(sed -n '/^health_field()/,/^}}/p' {str(script)!r})"
            echo "enabled=$(health_field queue_runner.enabled)"
            echo "missing=$(health_field no.such.field)"
            echo "enforced=$(health_field queue_runner.enforced)"
            ORCH_URL='http://127.0.0.1:9'; echo "down=$(health_field queue_runner.enabled)"
        """)], capture_output=True, text=True, timeout=60)
        out = dict(line.split("=", 1) for line in probe.stdout.splitlines() if "=" in line)
        check("health_field reads the runner flag as the JSON literal the check compares", out.get("enabled") == "false", probe.stdout + probe.stderr)
        check("a missing field is null, not an error", out.get("missing") == "null")
        check("a text field comes back quoted", out.get("enforced") == "null")
        check("an unreachable service reads unreadable, not false", out.get("down") == "unreadable", probe.stdout)
        check("the verification compares the flag against EXPECT_QUEUE_RUNNER",
              'check "queue runner enabled is $EXPECT_QUEUE_RUNNER"' in script.read_text()
              and 'EXPECT_QUEUE_RUNNER="${EXPECT_QUEUE_RUNNER:-false}"' in script.read_text())
    finally:
        server.terminate()
        try:
            server.wait(timeout=10)
        except subprocess.TimeoutExpired:
            server.kill()

print()
if FAILS:
    print(f"=== test_runner_enforcement: FAIL ({len(FAILS)} of {CHECKS} checks): " + "; ".join(FAILS))
    raise SystemExit(1)
print(f"=== test_runner_enforcement: PASS ({CHECKS} checks) ===")
