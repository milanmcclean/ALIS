"""The BFF relays the orchestrator's admission gate: a 503 with a reason (maintenance, or the node
still starting) reaches the user in the orchestrator's words with its Retry-After, and /api/status
tells the UI whether new work is admitted and why. Orchestrator transport stubbed.

Run from the repository root with ./build.sh.
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[1]))

import store  # noqa: E402

store.DB_PATH = Path(tempfile.mkdtemp(prefix="gate-relay-test-")) / "uiapi.db"
store.Store.__init__.__defaults__ = (store.DB_PATH,)

import os  # noqa: E402
os.environ.setdefault("ALIS_ORCH_TOKEN", "test-only-token")

import main  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

S = main.store
client = TestClient(main.app)
PASSED: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    if not ok:
        raise SystemExit(f"FAIL: {name} {detail}")
    PASSED.append(name)
    print(f"  ok  {name}")


class FakeResponse:
    """The slice of requests.Response the relay reads."""

    def __init__(self, status: int, body=None, headers=None):
        self.status_code = status
        self._body = body
        self.headers = headers or {}

    def json(self):
        if self._body is None:
            raise ValueError("not json")
        return self._body


class FakeHTTPError(Exception):
    def __init__(self, response: FakeResponse):
        super().__init__(f"HTTP {response.status_code}")
        self.response = response


ann = S.create_user("ann", "correct-horse-battery", email="ann@example.com", display_name="Ann")
ANN = S.create_session(ann)
AUTH = {"Authorization": f"Bearer {ANN}"}
_answer: dict = {}


def _submit(*_a, **_k):
    raise _answer["error"]


main.gateway.submit_job = _submit

# ── a maintenance refusal reaches the user in the operator's words ───────────────────────────────
reason = "The compute node is in maintenance: swapping the model. New work isn't accepted until it finishes; work already running completes."
_answer["error"] = FakeHTTPError(FakeResponse(503, {"detail": reason}, {"Retry-After": "30"}))
r = client.post("/api/jobs", headers=AUTH, json={"mode": "knowledge_qa", "instruction": "during maintenance"})
check("a 503 with a reason is relayed as 503", r.status_code == 503, f"{r.status_code} {r.text[:200]}")
check("the detail is the orchestrator's own sentence", r.json()["detail"] == reason, r.text[:200])
check("Retry-After is passed through", r.headers.get("Retry-After") == "30", str(dict(r.headers)))
convs = client.get("/api/conversations", headers=AUTH).json()["conversations"]
check("the refusal is kept in the conversation as a failed assistant turn", len(convs) == 1, str(convs)[:200])
cid = convs[0]["id"]
messages = client.get(f"/api/conversations/{cid}", headers=AUTH).json().get("messages", [])
failed = [m for m in messages if m.get("role") == "assistant"]
check("that turn carries the reason and the failed status",
      bool(failed) and failed[-1]["content"] == reason and failed[-1].get("meta", {}).get("status") == "failed",
      str(failed)[:300])

# ── a starting refusal likewise ──────────────────────────────────────────────────────────────────
starting = "The compute node is starting and waiting on model, embedding. Try again shortly."
_answer["error"] = FakeHTTPError(FakeResponse(503, {"detail": starting}, {"Retry-After": "5"}))
r = client.post("/api/jobs", headers=AUTH, json={"mode": "knowledge_qa", "instruction": "while starting"})
check("a starting refusal is relayed with its short Retry-After",
      r.status_code == 503 and r.json()["detail"] == starting and r.headers.get("Retry-After") == "5", f"{r.status_code} {r.text[:200]}")

# ── a 503 without a reason is still an outage, and the other refusals are unchanged ──────────────
_answer["error"] = FakeHTTPError(FakeResponse(503, None))
r = client.post("/api/jobs", headers=AUTH, json={"mode": "knowledge_qa", "instruction": "bare 503"})
check("a 503 without a JSON reason stays the generic 502 outage",
      r.status_code == 502 and r.json()["detail"] == "The orchestrator is unavailable.", f"{r.status_code} {r.text[:200]}")
_answer["error"] = FakeHTTPError(FakeResponse(503, {"detail": "   "}))
r = client.post("/api/jobs", headers=AUTH, json={"mode": "knowledge_qa", "instruction": "blank 503"})
check("a 503 with a blank reason stays the generic 502 outage", r.status_code == 502, f"{r.status_code} {r.text[:200]}")
_answer["error"] = FakeHTTPError(FakeResponse(429, {"detail": "job_submit rate limit — slow down"}, {"Retry-After": "7"}))
r = client.post("/api/jobs", headers=AUTH, json={"mode": "knowledge_qa", "instruction": "capped"})
check("a 429 is still relayed as 429 with its detail", r.status_code == 429 and "rate limit" in r.json()["detail"], f"{r.status_code} {r.text[:200]}")
_answer["error"] = FakeHTTPError(FakeResponse(500, {"detail": "boom"}))
r = client.post("/api/jobs", headers=AUTH, json={"mode": "knowledge_qa", "instruction": "server error"})
check("a 500 is still the generic 502 outage, never the orchestrator's text",
      r.status_code == 502 and r.json()["detail"] == "The orchestrator is unavailable.", f"{r.status_code} {r.text[:200]}")
_answer["error"] = ConnectionError("refused")
r = client.post("/api/jobs", headers=AUTH, json={"mode": "knowledge_qa", "instruction": "down"})
check("a connection failure is still the generic 502 outage", r.status_code == 502, f"{r.status_code} {r.text[:200]}")

# ── /api/status tells the UI about admission, and only what a user may know ──────────────────────
_health: dict = {}
main.gateway.health = lambda: _health

_health.clear()
_health.update({"status": "ok", "queue": {"pending": 0, "statuses": {"queued": 0, "running": 0}},
                "gate": {"admitting": False, "refusing": "maintenance",
                         "readiness": {"phase": "ready", "waiting_on": [], "required": ["redis"], "since": "x"},
                         "maintenance": {"active": True, "reason": "swapping the model", "since": "2026-01-01T00:00:00+00:00",
                                         "until": "2026-01-01T01:00:00+00:00", "by": "operator"}}})
r = client.get("/api/status", headers=AUTH)
gate = r.json()["gate"]
check("maintenance: admitting false, phase, reason and until are exposed",
      r.status_code == 200 and gate == {"admitting": False, "phase": "ready",
                                        "maintenance": {"reason": "swapping the model", "until": "2026-01-01T01:00:00+00:00"}},
      r.text[:300])
check("who set the flag and the node's internals are not exposed", "by" not in str(gate) and "required" not in str(gate) and "since" not in str(gate))

_health.clear()
_health.update({"status": "degraded", "queue": {"pending": 0, "statuses": {}},
                "gate": {"admitting": False, "refusing": "starting",
                         "readiness": {"phase": "starting", "waiting_on": ["model"]}, "maintenance": None}})
gate = client.get("/api/status", headers=AUTH).json()["gate"]
check("starting: admitting false, phase starting, no maintenance",
      gate == {"admitting": False, "phase": "starting", "maintenance": None}, str(gate))

_health.clear()
_health.update({"status": "ok", "queue": {"pending": 2, "statuses": {"queued": 1, "running": 1}}})
body = client.get("/api/status", headers=AUTH).json()
check("an orchestrator without a gate reports gate None and the queue as before",
      body["gate"] is None and body["queue"] == {"queued": 1, "running": 1} and body["pending"] == 2, str(body))

_health.clear()
_health.update({"status": "ok", "gate": {"admitting": "yes", "readiness": "starting", "maintenance": {"reason": None}}})
gate = client.get("/api/status", headers=AUTH).json()["gate"]
check("malformed gate fields are tolerated and typed",
      gate == {"admitting": True, "phase": None, "maintenance": {"reason": "maintenance", "until": None}}, str(gate))


# ── /api/status relays dependency outages, without the node's failure details ────────────────────
_health.clear()
_health.update({"status": "degraded", "queue": {"pending": 0, "statuses": {}},
                "alerts": {"active": ["redis"],
                           "redis": {"state": "down", "since": "2026-01-01T00:00:00Z", "down_for_s": 42.5, "consecutive_failures": 21,
                                     "detail": "Error 111 connecting to 127.0.0.1:6379", "outages": 1,
                                     "last_outage": {"began": "2026-01-01T00:00:00Z", "ended": None, "duration_s": None, "detail": "x"}}}})
body = client.get("/api/status", headers=AUTH).json()
check("an active queue-store outage is exposed with its duration",
      body["alerts"] == {"active": ["redis"], "queue": {"state": "down", "downForS": 42.5}}, str(body["alerts"]))
check("the failure detail, counts and history stay on the node",
      "6379" not in str(body) and "consecutive" not in str(body) and "last_outage" not in str(body))

_health.clear()
_health.update({"status": "ok", "queue": {"pending": 0, "statuses": {}},
                "alerts": {"active": [], "redis": {"state": "up", "since": "2026-01-01T00:01:00Z", "down_for_s": None,
                                                   "consecutive_failures": 0, "detail": None, "outages": 1, "last_outage": {}}}})
body = client.get("/api/status", headers=AUTH).json()
check("a recovered queue store reads up with nothing active",
      body["alerts"] == {"active": [], "queue": {"state": "up", "downForS": None}}, str(body["alerts"]))

_health.clear()
_health.update({"status": "ok", "queue": {"pending": 0, "statuses": {}}, "alerts": {"active": []}})
check("an in-memory queue has no queue-store entry",
      client.get("/api/status", headers=AUTH).json()["alerts"] == {"active": [], "queue": None})

_health.clear()
_health.update({"status": "ok", "queue": {"pending": 0, "statuses": {}}})
check("an orchestrator without alerts reports alerts None", client.get("/api/status", headers=AUTH).json()["alerts"] is None)

_health.clear()
_health.update({"status": "ok", "alerts": {"active": [7, "redis", None], "redis": {"state": 3, "down_for_s": "soon"}}})
body = client.get("/api/status", headers=AUTH).json()
check("malformed alert fields are tolerated and typed", body["alerts"] == {"active": ["redis"], "queue": None}, str(body["alerts"]))


def _down():
    raise ConnectionError("down")


main.gateway.health = _down
body = client.get("/api/status", headers=AUTH).json()
check("a down orchestrator reports down with gate and alerts None",
      body == {"orchestrator": "down", "queue": None, "gate": None, "alerts": None}, str(body))

print(f"=== test_submission_gate_relay: PASS ({len(PASSED)} checks) ===")
