#!/usr/bin/env python3
"""Outage alerts: one ALERT line per transition, the state /health reports, and the heartbeat hook.

Part 1 drives one tracker with a fake clock and reads the alis.alerts logger. Part 2 runs the real
TargetedLifecycle heartbeat against a queue whose heartbeat is made to fail and recover. Part 3 starts the
real application on the in-memory queue and reads the health surface.
"""
from __future__ import annotations

import json
import logging
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
os.environ["ALIS_IGNORE_DEPLOY_OVERLAY"] = "1"
TOKEN = "test-only-alerts-token-not-a-secret-0123456789"
os.environ["ALIS_ORCH_TOKEN"] = TOKEN

from app.orchestrator.alerts import STATE_DOWN, STATE_UNKNOWN, STATE_UP, AlertBoard, OutageTracker  # noqa: E402
from app.orchestrator.targeted import TargetedLifecycle  # noqa: E402

FAILS: list[str] = []
CHECKS = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global CHECKS
    CHECKS += 1
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f" — {detail[:300]}" if detail and not ok else ""))
    if not ok:
        FAILS.append(name)


class Capture(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


cap = Capture()
alerts_logger = logging.getLogger("alis.alerts")
alerts_logger.addHandler(cap)
alerts_logger.setLevel(logging.DEBUG)


def alert_lines() -> list[str]:
    return [r.getMessage() for r in cap.records if r.getMessage().startswith("ALERT")]


print("== Part 1: one tracker on a fake clock")
now = [1000.0]
tracker = OutageTracker("redis", confirm_after=2, clock=lambda: now[0])
check("starts unknown", tracker.status()["state"] == STATE_UNKNOWN)
event = tracker.observe(True)
check("the first good observation makes it up", tracker.state == STATE_UP and event == {"event": "up", "dependency": "redis"})
now[0] = 1010.0
event = tracker.observe(False, "ConnectionError: refused")
status = tracker.status()
check("one failure is not an outage", event is None and status["state"] == STATE_UP and status["consecutive_failures"] == 1)
check("no ALERT for one failure", not alert_lines())
now[0] = 1012.0
event = tracker.observe(False, "ConnectionError: refused")
status = tracker.status()
check("the second failure confirms the outage", event is not None and event["event"] == "outage_began" and status["state"] == STATE_DOWN)
check("the outage is dated from the first failure", status["since"] == "1970-01-01T00:16:50Z" and event["began"] == "1970-01-01T00:16:50Z")
check("exactly one ALERT line, at ERROR, naming the dependency and the detail",
      len(alert_lines()) == 1 and "ALERT redis outage began" in alert_lines()[0] and "refused" in alert_lines()[0]
      and cap.records[-1].levelno == logging.ERROR, json.dumps(alert_lines()))
now[0] = 1020.0
tracker.observe(False, "still down")
tracker.observe(False, "still down")
check("no line per further failure", len(alert_lines()) == 1)
check("down_for_s counts from the first failure", tracker.status()["down_for_s"] == 10.0, json.dumps(tracker.status()))
check("the latest detail is reported while down", tracker.status()["detail"] == "still down")
now[0] = 1030.0
event = tracker.observe(True)
status = tracker.status()
check("recovery is immediate", event is not None and event["event"] == "outage_ended" and status["state"] == STATE_UP)
check("the duration is the whole outage", event["duration_s"] == 20.0 and status["last_outage"]["duration_s"] == 20.0)
check("the last outage keeps its first detail and both bounds",
      status["last_outage"]["detail"] == "ConnectionError: refused" and status["last_outage"]["began"].endswith("16:50Z")
      and status["last_outage"]["ended"].endswith("17:10Z"), json.dumps(status["last_outage"]))
check("the ended line is one WARNING", len(alert_lines()) == 2 and "outage ended after 20.0 s" in alert_lines()[1]
      and cap.records[-1].levelno == logging.WARNING)
check("one outage counted, nothing down now", status["outages"] == 1 and status["down_for_s"] is None)
cap.records.clear()
tracker.observe(False, "blip")
tracker.observe(True)
check("a single blip alerts nothing and counts no outage", not alert_lines() and tracker.state == STATE_UP and tracker.status()["outages"] == 1)
board = AlertBoard(("redis", "qdrant"), confirm_after=1, clock=lambda: now[0])
board.observe("qdrant", False, "timeout")
check("the board lists what is down and keeps the others", board.active() == ["qdrant"] and board.status()["active"] == ["qdrant"]
      and board.status()["redis"]["state"] == STATE_UNKNOWN and board.status()["qdrant"]["state"] == STATE_DOWN)
empty = AlertBoard(())
empty.observe_heartbeat(False, "x")
check("a board without a redis tracker ignores heartbeat observations", empty.status() == {"active": []})

print("== Part 2: the lifecycle heartbeat feeds the board")


class FakeQueue:
    def __init__(self) -> None:
        self.fail = False
        self.beats = 0

    def heartbeat(self) -> None:
        self.beats += 1
        if self.fail:
            raise ConnectionError("Error 111 connecting to 127.0.0.1:6379")

    def reconcile_targeted(self, inflight) -> dict:
        return {"resolved": 0}

    def targeted_counts(self) -> dict:
        return {}


def wait_for(predicate, seconds: float = 3.0) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return predicate()


queue = FakeQueue()
board = AlertBoard(("redis",), confirm_after=2)
life = TargetedLifecycle(queue, heartbeat_interval_s=0.05, reconcile_interval_s=5.0, on_beat=board.observe_heartbeat)
cap.records.clear()
life.start()
check("good beats read as up", wait_for(lambda: board.status()["redis"]["state"] == STATE_UP and queue.beats >= 2))
queue.fail = True
check("two failed beats make it down", wait_for(lambda: board.status()["redis"]["state"] == STATE_DOWN), json.dumps(board.status()))
check("the lifecycle still records the heartbeat error", life.heartbeat_error is not None and "ConnectionError" in life.heartbeat_error)
check("the alert carries the error text", "Error 111" in (board.status()["redis"]["detail"] or ""))
check("one ALERT began line", len([line for line in alert_lines() if "began" in line]) == 1, json.dumps(alert_lines()))
queue.fail = False
check("the next good beat ends the outage", wait_for(lambda: board.status()["redis"]["state"] == STATE_UP), json.dumps(board.status()))
check("the ended line and a duration", len([line for line in alert_lines() if "ended" in line]) == 1
      and board.status()["redis"]["last_outage"]["duration_s"] is not None)
life.stop()


def broken_observer(ok: bool, error) -> None:
    raise RuntimeError("observer bug")


life2 = TargetedLifecycle(FakeQueue(), heartbeat_interval_s=0.05, reconcile_interval_s=5.0, on_beat=broken_observer)
life2.start()
check("an observer error never stops the heartbeat", wait_for(lambda: life2.queue.beats >= 3) and life2._heartbeat.is_alive())
life2.stop()

print("== Part 3: the health surface of the real application (in-memory queue)")
from fastapi.testclient import TestClient  # noqa: E402
from app.server import main  # noqa: E402

AUTH = {"Authorization": f"Bearer {TOKEN}"}
with TestClient(main.app) as client:
    response = client.get("/health", headers=AUTH)
    check("health answers 200", response.status_code == 200, response.text[:200])
    body = response.json()
    check("alerts is present and empty on an in-memory queue", body.get("alerts") == {"active": []}, json.dumps(body.get("alerts")))
    runner = body.get("queue_runner") or {}
    check("the runner policy fields are on health",
          {"enabled", "requested", "acknowledged", "enforced"} <= set(runner) and runner["enabled"] is False
          and runner["requested"] is False and runner["enforced"] is None, json.dumps(runner))

print()
if FAILS:
    print(f"=== test_outage_alerts: FAIL ({len(FAILS)} of {CHECKS} checks): " + "; ".join(FAILS))
    raise SystemExit(1)
print(f"=== test_outage_alerts: PASS ({CHECKS} checks) ===")
