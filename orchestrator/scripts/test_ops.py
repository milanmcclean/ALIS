"""Proof for the compute node's console routes: only named services, only fixed commands. Run with ./build.sh."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi import FastAPI  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

from app.server.ops import make_ops_router  # noqa: E402

PASSED: list[str] = []
calls: list = []


def check(name: str, ok: bool, detail: str = "") -> None:
    if not ok:
        raise SystemExit(f"FAIL: {name} {detail}")
    PASSED.append(name)
    print(f"  ok  {name}")


def run(argv, timeout=20.0):
    calls.append(argv)
    if argv[0] == "journalctl":
        return 0, "line one\n\nline two\n", ""
    return 0, "active\n", ""


app = FastAPI()
app.include_router(make_ops_router({"ops_units": {"orchestrator": "the-orch", "models": "ollama"}}, run=run))
client = TestClient(app)

res = client.get("/ops/services").json()["services"]
check("it lists its named services, with real state", [s["key"] for s in res] == ["orchestrator", "models"] and res[0]["state"] == "active", str(res))
res = client.get("/ops/logs?service=models&lines=9999").json()
check("logs come from the named unit, with lines capped", ["journalctl", "-u", "ollama", "-n", "500", "--no-pager", "--output", "short-iso"] in calls, str(calls[-1]))
check("and read back", res["lines"] == ["line one", "line two"], str(res))
calls.clear()
for bad in ("redis", "ollama", "../../etc/passwd", "models; rm -rf /", "models --no-pager", ""):
    check(f"{bad!r} is refused before any command", client.get("/ops/logs", params={"service": bad}).status_code == 400
          and client.post("/ops/restart", json={"service": bad}).status_code == 400 and calls == [])
res = client.post("/ops/restart", json={"service": "models"}).json()
check("restart runs the one fixed command", calls == [["sudo", "-n", "systemctl", "restart", "ollama"]] and res["ok"], str(calls))
calls.clear()
res = client.post("/ops/restart", json={"service": "orchestrator"}).json()
check("restarting itself answers first", res["ok"] and "back in a few seconds" in res["detail"] and calls == [], f"{res} {calls}")
print(f"=== test_ops: PASS ({len(PASSED)} checks) ===")
