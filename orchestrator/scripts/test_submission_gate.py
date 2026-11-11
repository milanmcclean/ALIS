#!/usr/bin/env python3
"""Submission gate: bounded startup readiness and the maintenance flag.

Part 1 drives the gate directly, with a fake probe and a fake clock, so the bound is proven without
waiting for it. Part 2 runs the real FastAPI app with its lifespan: the configured model server is a
port nobody listens on yet, so the service starts in the `starting` phase and refuses a job; then a
stand-in server answers on that port and readiness settles to `ready`; then the maintenance flag
refuses jobs and uploads while reads keep answering. Run with ./build.sh.
"""
from __future__ import annotations

import json
import os
import socket
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
os.environ["ALIS_IGNORE_DEPLOY_OVERLAY"] = "1"
TOKEN = "test-only-token-0123456789abcdef"
os.environ["ALIS_ORCH_TOKEN"] = TOKEN

from app.orchestrator.gate import (  # noqa: E402
    DEFAULT_REQUIRED,
    PHASE_DISABLED,
    PHASE_INACTIVE,
    PHASE_OPEN_AFTER_TIMEOUT,
    PHASE_READY,
    PHASE_STARTING,
    MaintenanceFlag,
    StartupReadiness,
    SubmissionGate,
    build_gate,
    maintenance_flag_for,
)

FAILED: list[str] = []
PASSED: list[str] = []


def check(label: str, ok: bool, detail: str = "") -> None:
    if ok:
        PASSED.append(label)
        print(f"  [PASS] {label}")
        return
    FAILED.append(label)
    print(f"  [FAIL] {label}" + (f": {detail}" if detail else ""))


_TMP = Path(tempfile.mkdtemp(prefix="alis-gate-"))


class FakeClock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


# ─── Part 1: the gate itself ────────────────────────────────────────────────────────────────────
print("== part 1: readiness and maintenance, driven directly")

report = {"model": {"state": "down"}, "redis": {"state": "active"}, "qdrant": {"state": "grey"}}
clock = FakeClock()
readiness = StartupReadiness(lambda: report, required=DEFAULT_REQUIRED, timeout_s=60, clock=clock)
check("before the lifespan arms it, readiness is inactive and admits", readiness.phase == PHASE_INACTIVE and readiness.admitting)
readiness.arm()
check("armed readiness starts in the starting phase and refuses", readiness.phase == PHASE_STARTING and not readiness.admitting)
check("one probe keeps waiting on the dependency that is down, only that one",
      readiness.check_now() == PHASE_STARTING and readiness.status()["waiting_on"] == ["model"],
      json.dumps(readiness.status()))
check("a degraded but answering dependency (grey) and an unconfigured one are not waited on",
      "qdrant" not in readiness.status()["waiting_on"] and "embedding" not in readiness.status()["waiting_on"])
check("Retry-After while starting is bounded to the remaining wait", 0 < readiness.remaining_s() <= 60)
report["model"] = {"state": "active", "detail": "answers"}
check("once every required dependency answers, the phase is ready and admits",
      readiness.check_now() == PHASE_READY and readiness.admitting and readiness.status()["waiting_on"] == [])
report["model"] = {"state": "down"}
check("ready is settled: a later outage does not reopen the startup gate", readiness.check_now() == PHASE_READY)

clock2 = FakeClock()
down = {"model": {"state": "down"}}
bounded = StartupReadiness(lambda: down, required=("model",), timeout_s=30, clock=clock2)
bounded.arm()
check("still down before the bound: starting", bounded.check_now() == PHASE_STARTING)
clock2.t += 29.9
check("just before the bound: still starting", bounded.check_now() == PHASE_STARTING)
clock2.t += 0.2
check("at the bound the gate opens with the dependency still listed as down",
      bounded.check_now() == PHASE_OPEN_AFTER_TIMEOUT and bounded.admitting and bounded.status()["waiting_on"] == ["model"],
      json.dumps(bounded.status()))


def exploding_probe() -> dict:
    raise RuntimeError("probe broke")


broken = StartupReadiness(exploding_probe, required=("redis", "model"), timeout_s=30, clock=FakeClock())
broken.arm()
status = (broken.check_now(), broken.status())
check("a failing probe keeps the gate closed and says so, never opens it",
      status[0] == PHASE_STARTING and status[1]["waiting_on"] == ["redis", "model"] and "probe_error" in status[1],
      json.dumps(status[1]))

flag = MaintenanceFlag(_TMP / "flags" / "maintenance.json")
check("no flag file: not in maintenance", flag.status() is None)
flag.set("swapping the model", by="operator", until=None)
state = flag.status()
check("a set flag is active with its reason", state is not None and state["reason"] == "swapping the model" and state["by"] == "operator",
      json.dumps(state))
check("without --until the Retry-After is the default minute", flag.retry_after_s(state) == 60)
soon = time.time() + 120
from datetime import datetime, timezone  # noqa: E402
flag.set("short", until=datetime.fromtimestamp(soon, tz=timezone.utc).isoformat())
retry = flag.retry_after_s(flag.status())
check("with --until the Retry-After is the time left, bounded", 100 <= retry <= 120, str(retry))
flag.path.write_text("{not json")
state = flag.status()
check("a malformed flag file still counts as maintenance (fail closed)", state is not None and "malformed" in state["reason"], json.dumps(state))
check("clear removes the flag and reports it", flag.clear() is True and flag.status() is None and flag.clear() is False)
try:
    flag.set("   ")
    check("a blank reason is refused", False)
except ValueError:
    check("a blank reason is refused", True)

gate_clock = FakeClock()
gate_report = {"model": {"state": "down"}}
gate_readiness = StartupReadiness(lambda: gate_report, required=("model",), timeout_s=10, clock=gate_clock)
gate_flag = MaintenanceFlag(_TMP / "gate" / "maintenance.json")
gate = SubmissionGate(gate_readiness, gate_flag)
check("inactive readiness and no flag: admitting", gate.refusal() is None and gate.status()["admitting"])
gate_readiness.arm()
gate_readiness.check_now()
refusal = gate.refusal()
check("starting: a 'starting' refusal naming the dependency, Retry-After within [2, 30]",
      refusal is not None and refusal.kind == "starting" and "model" in refusal.detail and 2 <= refusal.retry_after_s <= 30,
      repr(refusal))
gate_flag.set("redeploy", by="operator")
refusal = gate.refusal()
check("maintenance wins over starting and carries the operator's reason",
      refusal is not None and refusal.kind == "maintenance" and "redeploy" in refusal.detail, repr(refusal))
full = gate.status()
check("status reports both parts and what is refusing",
      full["admitting"] is False and full["refusing"] == "maintenance" and full["maintenance"]["reason"] == "redeploy"
      and full["readiness"]["phase"] == PHASE_STARTING, json.dumps(full))
gate_flag.clear()
gate_clock.t += 11
gate_readiness.check_now()
check("flag cleared and bound elapsed: admitting, refusing nothing", gate.refusal() is None and gate.status()["refusing"] is None)

cfg_default = {"paths": {}}
built = build_gate(cfg_default, lambda: {})
check("defaults: required set, 120 s bound, 2 s interval, flag under the project root",
      tuple(built.readiness.required) == DEFAULT_REQUIRED and built.readiness.timeout_s == 120.0
      and built.readiness.interval_s == 2.0 and built.maintenance.path == ROOT / "data" / "maintenance.json",
      str(built.maintenance.path))
built2 = build_gate({"startup_required_services": ["redis"], "startup_ready_timeout_s": 5, "startup_probe_interval_s": 0.5,
                     "maintenance_flag_path": str(_TMP / "abs.json")}, lambda: {})
check("configuration overrides are honoured, an absolute flag path is kept",
      built2.readiness.required == ("redis",) and built2.readiness.timeout_s == 5.0 and built2.readiness.interval_s == 0.5
      and built2.maintenance.path == _TMP / "abs.json")
check("maintenance_flag_for and build_gate name the same file",
      maintenance_flag_for(cfg_default).path == built.maintenance.path)
disabled = build_gate({"startup_ready_timeout_s": 0}, exploding_probe)
disabled.readiness.arm()
check("a bound of zero disables the startup wait: armed, it admits at once and never probes",
      disabled.readiness.phase == PHASE_DISABLED and disabled.readiness.admitting and disabled.refusal() is None
      and disabled.readiness.check_now() == PHASE_DISABLED, json.dumps(disabled.status()))
local_cfg = yaml.safe_load((ROOT / "config" / "config.local.yaml").read_text())
check("the local configuration disables the wait, so development and existing suites never block on a model server",
      float(local_cfg.get("startup_ready_timeout_s", 120)) == 0.0, str(local_cfg.get("startup_ready_timeout_s")))


# ─── Part 2: the real app, lifespan included ────────────────────────────────────────────────────
print("== part 2: the real app over HTTP")


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


MODEL_PORT = free_port()
cfg = yaml.safe_load((ROOT / "config" / "config.local.yaml").read_text())
cfg.update({
    "queue_backend": "memory",
    "vector_store_backend": "stub",
    "model_endpoint": f"http://127.0.0.1:{MODEL_PORT}/v1",
    "vision_model_endpoint": f"http://127.0.0.1:{MODEL_PORT}/v1",
    "embedding_endpoint": f"http://127.0.0.1:{MODEL_PORT}/v1",
    "secrets_path": str(_TMP / "secrets.env"),
    "startup_ready_timeout_s": 30,
    "startup_probe_interval_s": 0.2,
    "maintenance_flag_path": str(_TMP / "live" / "maintenance.json"),
    "paths": {name: str(_TMP / name) for name in ("incoming", "processed", "seed_staging", "knowledge_base", "logs")},
})
for name in cfg["paths"]:
    Path(cfg["paths"][name]).mkdir(parents=True, exist_ok=True)
cfg_path = _TMP / "config.yaml"
cfg_path.write_text(yaml.safe_dump(cfg, sort_keys=False))
os.environ["ALIS_CONFIG_PATH"] = str(cfg_path)

from starlette.testclient import TestClient  # noqa: E402
from schemas.common import ModelTier  # noqa: E402
from app.server import main  # noqa: E402

AUTH = {"Authorization": f"Bearer {TOKEN}"}


def job_body(job_id: str) -> dict:
    now = datetime.now(timezone.utc).isoformat()
    return {"job_id": job_id, "application": "general_assist", "model_tier": ModelTier.everyday.value,
            "input": {"instruction": "What models are loaded?", "files": [], "parameters": {}},
            "created_at": now, "updated_at": now}


def serve_models(port: int, names: list[str]) -> HTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            body = json.dumps({"data": [{"id": n} for n in names]}).encode()
            self.send_response(200 if self.path.endswith("/models") else 404)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def wait_for(predicate, timeout_s: float = 8.0) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return False


live_flag = maintenance_flag_for(main.cfg)
check("the server's flag is the configured file", live_flag.path == _TMP / "live" / "maintenance.json", str(live_flag.path))

with TestClient(main.app) as client:
    ready = client.get("/ready", headers=AUTH)
    check("while the model server is absent, /ready is 503 with the gate's state and a Retry-After",
          ready.status_code == 503 and ready.json()["readiness"]["phase"] == PHASE_STARTING
          and "model" in ready.json()["readiness"]["waiting_on"] and ready.headers.get("Retry-After"),
          f"{ready.status_code} {ready.text[:200]}")
    refused = client.post("/jobs", headers=AUTH, json=job_body("gate-while-starting"))
    check("a job while starting is 503, says what it waits on, carries Retry-After",
          refused.status_code == 503 and "starting" in refused.json()["detail"] and "model" in refused.json()["detail"]
          and refused.headers.get("Retry-After"), f"{refused.status_code} {refused.text[:200]}")
    health = client.get("/health", headers=AUTH)
    check("/health stays 200 while starting and reports the gate",
          health.status_code == 200 and health.json()["gate"]["admitting"] is False
          and health.json()["gate"]["refusing"] == "starting", health.text[:300])
    missing = client.get("/jobs/no-such-job/status", headers=AUTH)
    check("reads are not gated: an unknown job is 404, not 503", missing.status_code == 404, str(missing.status_code))
    check("/ready without the service token is 401 like every route",
          client.get("/ready").status_code == 401)

    models = serve_models(MODEL_PORT, [cfg["model_name"], cfg["vision_model_name"], cfg["embedding_model"]])
    settled = wait_for(lambda: client.get("/ready", headers=AUTH).status_code == 200)
    ready = client.get("/ready", headers=AUTH)
    check("once the model server answers, readiness settles to ready and /ready is 200",
          settled and ready.json()["readiness"]["phase"] == PHASE_READY and ready.json()["admitting"] is True,
          ready.text[:300])
    accepted = client.post("/jobs", headers=AUTH, json=job_body("gate-after-ready"))
    check("a job after readiness is accepted (202)", accepted.status_code == 202, f"{accepted.status_code} {accepted.text[:200]}")

    live_flag.set("rehearsing a redeploy", by="test")
    refused = client.post("/jobs", headers=AUTH, json=job_body("gate-in-maintenance"))
    check("in maintenance a job is 503 with the operator's reason and Retry-After",
          refused.status_code == 503 and "rehearsing a redeploy" in refused.json()["detail"] and refused.headers.get("Retry-After") == "60",
          f"{refused.status_code} {refused.text[:200]} {refused.headers.get('Retry-After')}")
    upload = client.post("/uploads/resumable", headers=AUTH, json={"session_id": "conv-gate", "filename": "a.pdf", "total": 10})
    check("in maintenance opening an upload is 503 too", upload.status_code == 503, f"{upload.status_code} {upload.text[:200]}")
    ready = client.get("/ready", headers=AUTH)
    check("/ready is 503 in maintenance and names it",
          ready.status_code == 503 and ready.json()["refusing"] == "maintenance" and ready.json()["readiness"]["phase"] == PHASE_READY,
          ready.text[:300])
    health = client.get("/health", headers=AUTH)
    check("/health reports the maintenance reason", health.status_code == 200
          and health.json()["gate"]["maintenance"]["reason"] == "rehearsing a redeploy", health.text[:300])
    status = client.get("/jobs/gate-after-ready/status", headers=AUTH)
    check("reading an accepted job keeps working in maintenance", status.status_code == 200, f"{status.status_code} {status.text[:200]}")

    live_flag.clear()
    accepted = client.post("/jobs", headers=AUTH, json=job_body("gate-after-maintenance"))
    check("after the flag is cleared a job is accepted again", accepted.status_code == 202, f"{accepted.status_code} {accepted.text[:200]}")
    models.shutdown()

print()
if FAILED:
    print(f"=== test_submission_gate: FAIL ({len(FAILED)} of {len(FAILED) + len(PASSED)}) ===")
    for label in FAILED:
        print(f"  - {label}")
    raise SystemExit(1)
print(f"=== test_submission_gate: PASS ({len(PASSED)} checks) ===")
