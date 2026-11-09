"""/api/modes and job routing against a stand-in orchestrator: real BFF, both on real sockets.

Proves the BFF serves the orchestrator's modes with the service token, routes a mode no file here knows
about, relays a refusal as a refusal, and falls back to its static modes whenever /capabilities can't help.

Run from the repository root with ./build.sh.
"""
from __future__ import annotations

import atexit
import os
import shutil
import socket
import sys
import tempfile
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[1]))

SERVICE_TOKEN = "service-token-for-this-test"
os.environ["ALIS_ORCH_TOKEN"] = SERVICE_TOKEN


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


ORCH_PORT, BFF_PORT = free_port(), free_port()
os.environ["ALIS_ORCH_URL"] = f"http://127.0.0.1:{ORCH_PORT}"

import store  # noqa: E402

_TMP_DB = Path(tempfile.mkdtemp(prefix="modes-live-test-")) / "uiapi.db"
atexit.register(shutil.rmtree, _TMP_DB.parent, True)
store.DB_PATH = _TMP_DB
store.Store.__init__.__defaults__ = (_TMP_DB,)

import requests  # noqa: E402
import uvicorn  # noqa: E402
from fastapi import FastAPI, Request  # noqa: E402
from fastapi.responses import JSONResponse  # noqa: E402

import main  # noqa: E402
from gateway.gateway import Gateway, InProcessOrchestratorClient  # noqa: E402
from modes import UNFLAGGED_MODES, LiveModes, clean_modes  # noqa: E402
from schemas.jobs import ApplicationType, Job  # noqa: E402

NEW_MODE = {"id": "summary_note", "label": "Summary", "application": "summary_note", "parameters": {"style": "short"},
            "blurb": "A declared capability no BFF file names.", "input": "text"}
orch = FastAPI()
state: dict = {"capabilities": {"modes": [*UNFLAGGED_MODES, NEW_MODE]}, "status": 200, "hits": 0, "auth": None, "jobs": [],
               "job_status": 202, "job_detail": None}


@orch.get("/capabilities")
async def orch_capabilities(request: Request):
    state["hits"] += 1
    state["auth"] = request.headers.get("authorization")
    return JSONResponse(state["capabilities"], status_code=state["status"])


@orch.post("/jobs")
async def orch_jobs(request: Request):
    job = await request.json()
    state["jobs"].append(job)
    if state["job_status"] != 202:
        return JSONResponse({"detail": state["job_detail"]}, status_code=state["job_status"])
    return JSONResponse({"job_id": job["job_id"]}, status_code=202)


def serve(app, port):
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(100):
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            return server
        except OSError:
            time.sleep(0.05)
    raise SystemExit(f"server on {port} did not start")


orch_server = serve(orch, ORCH_PORT)
serve(main.app, BFF_PORT)
BASE = f"http://127.0.0.1:{BFF_PORT}"
S = main.store
TOKEN = S.create_session(S.create_user("modes@organization", "pw-Modes-123!", email="modes@organization",
                                       display_name="Modes", role="member"))
AUTH = {"Authorization": f"Bearer {TOKEN}"}
live = main.live_modes
STATIC_IDS = [m["id"] for m in UNFLAGGED_MODES]


def check(name: str, cond: bool, detail: str = "") -> None:
    if not cond:
        raise AssertionError(f"FAIL [{name}] {detail}")
    print(f"  [PASS] {name}")


def api_modes() -> list[dict]:
    live._expires = float("-inf")  # the cache is tested on its own below
    r = requests.get(f"{BASE}/api/modes", timeout=30)
    assert r.status_code == 200, r.text
    return r.json()["modes"]


def post_job(mode: str):
    return requests.post(f"{BASE}/api/jobs", headers=AUTH, json={"mode": mode, "instruction": "Hello"}, timeout=30)


print("[1] live modes")
got = api_modes()
check("/api/modes serves the orchestrator's list", [m["id"] for m in got] == [*STATIC_IDS, "summary_note"], str(got)[:200])
check("the fetch carries the service token", state["auth"] == f"Bearer {SERVICE_TOKEN}", str(state["auth"]))

print("[2] routing a declared mode the BFF has no file for")
r = post_job("summary_note")
job = state["jobs"][-1]
check("a live mode can be submitted", r.status_code == 200, r.text)
check("its application and parameters reach the orchestrator",
      job["application"] == "summary_note" and job["input"]["parameters"] == {"style": "short"}, str(job)[:200])
check("built-in modes keep their wire values", post_job("research").status_code == 200
      and state["jobs"][-1]["application"] == "general_assist" and state["jobs"][-1]["input"]["parameters"] == {"mode": "research"})
check("an unknown mode is still refused here", post_job("no_such_mode").status_code == 400)

print("[3] a refusal is relayed, not reported as an outage")
state.update(job_status=422, job_detail="unknown application 'summary_note'; GET /capabilities lists the registered ones")
r = post_job("summary_note")
check("the orchestrator's 422 comes through as a 422", r.status_code == 422 and "unknown application" in r.json()["detail"], r.text)
state.update(job_status=401, job_detail="bad token")
check("its 401 is not passed off as the user's session failing", post_job("summary_note").status_code == 502)
state.update(job_status=202, job_detail=None)

print("[4] the fallback")
for label, body, status in (
    ("an orchestrator without the route (404)", {"detail": "not found"}, 404),
    ("a server error", {"detail": "boom"}, 500),
    ("a body with no modes", {"applications": []}, 200),
    ("modes of the wrong type", {"modes": "text"}, 200),
    ("an empty list", {"modes": []}, 200),
    ("only malformed rows", {"modes": [{"id": "x"}, {"id": "y", "label": "Y", "application": "y", "blurb": "b",
                                        "parameters": "not-a-dict", "input": "text"}]}, 200),
):
    state.update(capabilities=body, status=status)
    check(f"{label} -> static modes", [m["id"] for m in api_modes()] == STATIC_IDS)
state.update(capabilities={"modes": [NEW_MODE, {"id": "broken"}]}, status=200)
check("one malformed row is dropped and the good one kept", [m["id"] for m in api_modes()] == ["summary_note"])
check("a built-in id still routes when the live list omits it", post_job("research").status_code == 200)
state.update(capabilities={"modes": [*UNFLAGGED_MODES, NEW_MODE]}, status=200)

print("[5] the cache")
now = [1000.0]
hits = [0]


def counted():
    hits[0] += 1
    return {"modes": [NEW_MODE]}


cached = LiveModes(counted, ttl_live=30, ttl_down=10, clock=lambda: now[0])
cached.current(); cached.current()
check("a live list is fetched once within its TTL", hits[0] == 1)
now[0] += 31
cached.current()
check("and again once it expires", hits[0] == 2)


def down():
    hits[0] += 1
    raise ConnectionError("down")


cached = LiveModes(down, ttl_live=30, ttl_down=10, clock=lambda: now[0])
hits[0] = 0
first = cached.current(); cached.current()
check("a failure is cached too, and gives the static list", hits[0] == 1 and first == UNFLAGGED_MODES)
now[0] += 11
cached.current()
check("and retried after the shorter TTL", hits[0] == 2)
check("clean_modes takes only a dict", clean_modes(None) is None and clean_modes([NEW_MODE]) is None)

print("[6] the orchestrator goes down")
orch_server.should_exit = True
for _ in range(100):
    try:
        socket.create_connection(("127.0.0.1", ORCH_PORT), timeout=0.2).close()
        time.sleep(0.05)
    except OSError:
        break
t0 = time.time()
got = api_modes()
check("the UI still loads its modes", [m["id"] for m in got] == STATIC_IDS, str(got)[:200])
check("without stalling a page load", time.time() - t0 < 6.0, f"{time.time() - t0:.1f}s")
check("a job then reports the outage", post_job("research").status_code == 502)

print("[7] the gateway and the Job schema")
gw = Gateway({}, client=InProcessOrchestratorClient())
check("the gateway accepts a name the frontend tree has never heard of",
      gw.make_job("summary_note").application == "summary_note")
check("and still takes an ApplicationType, sending its plain name",
      gw.make_job(ApplicationType.document_read).model_dump(mode="json")["application"] == "document_read")
for bad in ("../etc", "Upper", "", "a b"):
    try:
        gw.make_job(bad)
        check(f"a malformed name is refused: {bad!r}", False)
    except ValueError:
        check(f"a malformed name is refused: {bad!r}", True)
check("the in-process echo still round-trips a plain name",
      gw.result(gw.submit_job("summary_note"))["result"]["output"]["application"] == "summary_note")
check("the Job schema no longer closes the set of names",
      "enum" not in Job.model_json_schema()["properties"]["application"])

print("test_modes_live: PASS", flush=True)
shutil.rmtree(_TMP_DB.parent, ignore_errors=True)
os._exit(0)  # the servers are daemon threads; don't wait on them
