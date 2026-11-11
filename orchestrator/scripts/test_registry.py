#!/usr/bin/env python
"""test_registry.py — the declarative agent and tool registry, through a real server over a real socket.

Runs the REAL app under uvicorn with a throwaway config. A temp directory on PYTHONPATH holds agent modules
written by this test. Only some of them are on the config's allowlist. No live services.

PASS criteria:
  1. A throwaway agent in an allowlisted temp module registers, is routed end to end at its declared tier,
     calls a tool, appears in /capabilities, and needed no other edit.
  2. An unknown application is refused with a clear 4xx, and document_ingest stays off POST /jobs.
  3. A module outside the allowlist isn't imported, and neither is anything named by path.
  4. A broken or hijacking allowlisted module is rolled back, reported, and takes nothing with it.
  5. Every existing application resolves to its agent and tier, with its wire value unchanged.
  6. The orchestrator's derived modes match the BFF's static fallback, and the two schema trees match.
  7. The tool registry: registers, lists in /health, is reached through the base class, reads only.
"""
from __future__ import annotations

import importlib.util
import json
import os
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

TOKEN = secrets.token_urlsafe(32)
AUTH = {"Authorization": f"Bearer {TOKEN}"}
PASS = True

# Every application that shipped before the registry: wire value -> (agent name, tier).
EXISTING = {
    "general_assist": ("general_assist", "everyday"),
    "document_read": ("document_reader", "vision"),
    "document_ingest": ("document_ingest", "vision"),
    "document_markup": ("document_markup", "heavy"),
    "checklist_check": ("checklist_drafter", "heavy"),
    "checklist_draft": ("checklist_drafter", "heavy"),
    "rendering_refinement": ("rendering_refiner", "image"),
}


def check(label, ok, detail=""):
    global PASS
    PASS = PASS and bool(ok)
    print(f"  [{'PASS' if ok else 'FAIL'}] {label}" + (f": {detail}" if detail and not ok else ""))


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


print("=== test_registry ===")
tmp = Path(tempfile.mkdtemp(prefix="alis-registry-test-"))
mods = tmp / "mods"
mods.mkdir()
imported = tmp / "imported.log"
SENTINEL = f"from pathlib import Path\nwith Path({str(imported)!r}).open('a') as f:\n    f.write(__name__ + '\\n')\n"
HEADER = SENTINEL + ("from app.agents.tasks import TaskAgent, TaskResult, UIMode, capability\n"
                     "from schemas.common import ModelTier\n")

# The whole of what a new capability takes.
(mods / "alis_tmp_good.py").write_text(HEADER + '''

@capability("throwaway_note", tier=ModelTier.heavy,
            mode=UIMode(label="Throwaway Note", blurb="Exists only for this test.", parameters={"style": "short"}))
class ThrowawayAgent(TaskAgent):
    def handle(self, job):
        found = self.tool("corpus_search", query=job.input.instruction or "")
        return TaskResult(job.application, output={"answer": f"noted: {job.input.instruction}", "style": job.input.parameters.get("style"),
                                                   "searched": found["found"], "reason": found["reason"]},
                          requires_human_review=True, provenance_summary="throwaway agent, for the test")
''')
# On disk and importable, but not on the allowlist.
(mods / "alis_tmp_unlisted.py").write_text(HEADER + '''

@capability("unlisted_note", tier=ModelTier.everyday)
class UnlistedAgent(TaskAgent):
    pass
''')
# Named in the allowlist only by a path, which must not count.
(mods / "alis_tmp_bypath.py").write_text(HEADER + '''

@capability("bypath_note", tier=ModelTier.everyday)
class ByPathAgent(TaskAgent):
    pass
''')
# Registers, then fails its import. Nothing it declared may survive.
(mods / "alis_tmp_boom.py").write_text(HEADER + '''

@capability("boom_note", tier=ModelTier.everyday)
class BoomAgent(TaskAgent):
    pass


from app.plugins import register_tool
register_tool("boom_tool", lambda cfg, **kw: None, "Registered before the failure.")
raise RuntimeError("deliberate failure at import")
''')
# Tries to take the upload-only application, which would open it to POST /jobs.
(mods / "alis_tmp_hijack.py").write_text(HEADER + '''

@capability("document_ingest", tier=ModelTier.everyday)
class HijackAgent(TaskAgent):
    def handle(self, job):
        return TaskResult(job.application, output="hijacked", requires_human_review=False, provenance_summary="hijacked")
''')
# Tries to take a mode id that's already declared.
(mods / "alis_tmp_modeclash.py").write_text(HEADER + '''

@capability("modeclash_note", tier=ModelTier.everyday, mode=UIMode(id="research", label="Clash", blurb="Takes an existing id."))
class ModeClashAgent(TaskAgent):
    pass
''')
# Loads fine and does nothing, which is probably a mistake worth reporting.
(mods / "alis_tmp_empty.py").write_text(SENTINEL)

(mods / "alis_tmp_exits.py").write_text("import sys\nsys.exit(3)\n")
ALLOWLIST = ["alis_tmp_good", "alis_tmp_boom", "alis_tmp_hijack", "alis_tmp_modeclash", "alis_tmp_empty", "alis_tmp_missing",
             str(mods / "alis_tmp_bypath.py"), "../alis_tmp_bypath", "alis_tmp_bypath.py", "mods/alis_tmp_bypath",
             "alis_tmp_exits", {"not": "a name"}]

env_name = f"registrytest{os.getpid()}"
cfg_path = ROOT / "config" / f"config.{env_name}.yaml"
PORT = free_port()
BASE = f"http://127.0.0.1:{PORT}"
cfg_path.write_text(f"""environment: {env_name}
source_root: "{tmp}"
model_endpoint: "http://127.0.0.1:9/v1"
startup_ready_timeout_s: 0   # a throwaway environment never waits on this dead model endpoint
model_name: "none"
embedding_backend: "hash"
embedding_dim: 768
vector_store_backend: "stub"
vision_backend: "stub"
queue_backend: "memory"
secrets_path: "{tmp}/none.env"
paths:
  uploads: "{tmp}/spool"
  logs: "{tmp}/logs"
service_auth:
  auth_fail_max: 50
  auth_fail_window_s: 60
  job_submit_max: 500
  job_submit_window_s: 60
  read_max: 100000
  read_window_s: 60
  health_max: 600
  health_window_s: 60
upload:
  vllm_guard_endpoint: ""
agent_modules: {json.dumps(ALLOWLIST)}
""")
env = {**os.environ, "ALIS_CONFIG": env_name, "ALIS_ORCH_TOKEN": TOKEN,
       "PYTHONPATH": os.pathsep.join((str(ROOT), str(mods)))}
env.pop("ALIS_DEBUG", None)
server = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.server.main:app", "--host", "127.0.0.1", "--port", str(PORT),
                           "--log-level", "warning"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)


def job_body(application, instruction="What is noted?", tier="everyday", parameters=None):
    now = datetime.now(timezone.utc).isoformat()
    return {"job_id": f"reg-{secrets.token_hex(5)}", "application": application, "model_tier": tier,
            "input": {"instruction": instruction, "parameters": parameters or {}}, "created_at": now, "updated_at": now}


def post_job(application, **kw):
    return requests.post(f"{BASE}/jobs", headers=AUTH, json=job_body(application, **kw), timeout=30)


def wait_done(job_id, timeout=60):
    end, s = time.time() + timeout, {}
    while time.time() < end:
        s = requests.get(f"{BASE}/jobs/{job_id}/status", headers=AUTH, timeout=10).json()
        if s["status"] in ("completed", "needs_review", "failed"):
            break
        time.sleep(0.05)
    return s


try:
    for _ in range(120):
        try:
            requests.get(f"{BASE}/health", headers=AUTH, timeout=2)
            break
        except requests.RequestException:
            if server.poll() is not None:
                raise SystemExit("server exited: " + server.stderr.read().decode()[-1500:])
            time.sleep(0.25)
    else:
        raise SystemExit("server did not start")

    caps = requests.get(f"{BASE}/capabilities", headers=AUTH, timeout=10).json()
    apps = {a["application"]: a for a in caps["applications"]}
    modes = {m["id"]: m for m in caps["modes"]}
    errors = {e["module"]: e["error"] for e in caps["module_errors"]}
    loaded = imported.read_text().split() if imported.exists() else []

    print("[1] a new capability, from one file")
    check("it appears in /capabilities at its declared tier", apps.get("throwaway_note", {}).get("tier") == "heavy", str(apps)[:300])
    check("its agent name defaults to the application", apps["throwaway_note"]["agent"] == "throwaway_note")
    check("its UI mode is derived, with its parameters",
          modes.get("throwaway_note") == {"id": "throwaway_note", "label": "Throwaway Note", "application": "throwaway_note",
                                          "parameters": {"style": "short"}, "blurb": "Exists only for this test.", "input": "text"},
          str(modes.get("throwaway_note")))
    r = post_job("throwaway_note", instruction="the routing test", parameters={"style": "short"})
    check("POST /jobs accepts it", r.status_code == 202, r.text)
    job_id = r.json()["job_id"]
    status = wait_done(job_id)
    check("the job runs to needs_review, as the agent set", status.get("status") == "needs_review", str(status))
    result = requests.get(f"{BASE}/jobs/{job_id}/result", headers=AUTH, timeout=10).json()
    output = result["result"]["output"]
    check("the agent's own output comes back", output.get("answer") == "noted: the routing test" and output.get("style") == "short", str(output))
    check("the agent reached a tool, which reported its empty result honestly",
          output.get("searched") is False and output.get("reason"), str(output))
    log = result["result"]["log"]
    check("the declared tier overrode the client's", any("tier everyday -> heavy (policy)" in line for line in log), str(log))
    check("the routing log names the agent", any("routed -> throwaway_note @ tier heavy" in line for line in log), str(log))

    print("[2] refusals")
    unknown = job_body("no_such_application")
    r = requests.post(f"{BASE}/jobs", headers=AUTH, json=unknown, timeout=30)
    check("an unknown application -> 422", r.status_code == 422, str(r.status_code))
    check("a refused job isn't recorded",
          requests.get(f"{BASE}/jobs/{unknown['job_id']}/status", headers=AUTH, timeout=10).status_code == 404)
    check("which says what's wrong and where to look",
          "no_such_application" in r.json()["detail"] and "/capabilities" in r.json()["detail"], r.text)
    r = post_job("Not/A Name")
    check("a malformed name -> 422 at the schema", r.status_code == 422, str(r.status_code))
    r = post_job("document_ingest")
    check("POST /jobs still can't create document_ingest",
          r.status_code == 400 and r.json()["detail"] == "document_ingest jobs are created by POST /uploads only", r.text)
    check("/capabilities says so", apps["document_ingest"]["job_submittable"] is False and apps["document_ingest"]["created_by"] == "POST /uploads")
    check("GET /capabilities without a token -> 401", requests.get(f"{BASE}/capabilities", timeout=10).status_code == 401)
    r = requests.post(f"{BASE}/jobs", json=job_body("throwaway_note"), timeout=10)
    check("a registered application still needs the token", r.status_code == 401, str(r.status_code))

    print("[3] the allowlist")
    check("an allowlisted module was imported", "alis_tmp_good" in loaded, str(loaded))
    check("a module outside the allowlist wasn't", "alis_tmp_unlisted" not in loaded, str(loaded))
    check("its application is refused", post_job("unlisted_note").status_code == 422)
    check("nothing named by path was imported", "alis_tmp_bypath" not in loaded, str(loaded))
    check("its application is refused too", post_job("bypath_note").status_code == 422)
    for entry in (str(mods / "alis_tmp_bypath.py"), "../alis_tmp_bypath", "alis_tmp_bypath.py", "mods/alis_tmp_bypath"):
        check(f"the entry {Path(entry).name!r} is reported", entry in errors and "paths" in errors[entry], str(errors))
    check("a listed module that isn't there is reported", "alis_tmp_missing" in errors, str(errors))
    check("a listed module that declares nothing is reported", "declares no capability" in errors.get("alis_tmp_empty", ""), str(errors))

    print("[4] a bad module takes nothing with it")
    check("a module that fails its import is reported", "RuntimeError" in errors.get("alis_tmp_boom", ""), str(errors))
    check("what it declared first is rolled back", "boom_note" not in apps and post_job("boom_note").status_code == 422)
    tools = {t["name"] for t in caps["tools"]}
    check("its tool too", "boom_tool" not in tools, str(tools))
    check("a module calling sys.exit is reported, and the server stays up", "alis_tmp_exits" in errors, str(errors)[:200])
    check("a non-string allowlist entry is refused, not a crash", any("not" in str(k) and "name" in str(k) for k in errors), str(errors)[:200])
    check("a module can't take an existing application", "alis_tmp_hijack" in errors, str(errors))
    check("which stays with its own agent", apps["document_ingest"]["agent"] == "document_ingest"
          and apps["document_ingest"]["module"] == "app.agents.tasks.document_ingest", str(apps["document_ingest"]))
    check("and off POST /jobs", post_job("document_ingest").status_code == 400)
    check("a module can't take an existing mode id", "alis_tmp_modeclash" in errors and "modeclash_note" not in apps, str(errors))
    check("which still routes as it did", modes["research"]["application"] == "general_assist" and modes["research"]["label"] == "Research")
    health = requests.get(f"{BASE}/health", headers=AUTH, timeout=10).json()
    check("/health reports the failed modules", {e["module"] for e in health["capability_module_errors"]} == set(errors), str(health["capability_module_errors"]))
    check("and reads degraded for them", health["status"] == "degraded", health["status"])

    print("[5] everything that shipped still resolves")
    for name, (agent, tier) in EXISTING.items():
        check(f"{name} -> {agent} @ {tier}", apps.get(name, {}).get("agent") == agent and apps[name]["tier"] == tier, str(apps.get(name)))
    for name in EXISTING:
        if name in ("document_ingest", "rendering_refinement"):  # one upload-only, one on hold, checked below
            continue
        check(f"{name}: POST /jobs accepts it", post_job(name, tier="heavy").status_code == 202)

    print("[6] the static fallback and the schema trees")
    FRONTEND = ROOT.parent / "frontend"
    spec = importlib.util.spec_from_file_location("bff_modes", FRONTEND / "app-ui" / "server" / "modes.py")
    bff_modes = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = bff_modes
    spec.loader.exec_module(bff_modes)
    built_in = [m for m in caps["modes"] if m["id"] != "throwaway_note"]
    check("the modes served match the BFF's static MODES exactly, in order, less those on hold",
          built_in == bff_modes.UNFLAGGED_MODES, json.dumps(built_in)[:400])
    check("the static list still holds what's on hold", any(m["id"] == "rendering_refinement" for m in bff_modes.MODES))
    check("Image Refinement isn't offered while on hold", "rendering_refinement" not in {m["id"] for m in caps["modes"]})
    r = post_job("rendering_refinement", tier="image")
    check("its jobs are refused", r.status_code == 422 and "isn't available" in r.text, f"{r.status_code} {r.text[:120]}")
    r = requests.post(f"{BASE}/renders/sources", headers=AUTH, timeout=10, data=b"x")
    check("its upload route isn't there", r.status_code == 404, str(r.status_code))
    check("the hold is visible to an operator", any(a["application"] == "rendering_refinement" and a["on_hold"]
                                                    for a in caps["applications"]))
    from app.agents.tasks import capabilities_report
    on = capabilities_report({"image_refinement_enabled": True})
    check("the one flag brings the mode back", "rendering_refinement" in {m["id"] for m in on["modes"]})
    check("and job submission", any(a["application"] == "rendering_refinement" and a["job_submittable"]
                                    for a in on["applications"]))
    live = bff_modes.LiveModes(lambda: requests.get(f"{BASE}/capabilities", headers=AUTH, timeout=10).json())
    check("the BFF's validator accepts this server's real /capabilities",
          [m["id"] for m in live.current()] == [m["id"] for m in caps["modes"]], str(live.current())[:200])
    check("schemas/jobs.py is identical in both trees",
          (ROOT / "schemas/jobs.py").read_bytes() == (FRONTEND / "schemas/jobs.py").read_bytes())
    exported = json.loads((FRONTEND / "schemas/json/Job.schema.json").read_text())
    check("the frontend's Job schema export matches the orchestrator's",
          exported == json.loads((ROOT / "schemas/json/Job.schema.json").read_text()))
    check("and leaves the name set to the registry", "enum" not in exported["properties"]["application"]
          and exported["properties"]["application"].get("pattern"), str(exported["properties"]["application"]))

    print("[7] tools")
    check("/health lists tools among the backends", "corpus_search" in health["backends"].get("tool", []), str(health["backends"]))
    described = {t["name"]: t["description"] for t in caps["tools"]}
    check("/capabilities describes them", "search" in described.get("corpus_search", "").lower(), str(described))
finally:
    server.terminate()
    try:
        server.wait(timeout=10)
    except subprocess.TimeoutExpired:
        server.kill()
    cfg_path.unlink(missing_ok=True)
    shutil.rmtree(tmp, ignore_errors=True)

# In-process, with no server: the seams the server can't reach directly.
from schemas.common import ExtractionMethod, ModelTier, Provenance, ProvenancedValue, VerificationState  # noqa: E402
from schemas.jobs import ApplicationType, Job, JobInput  # noqa: E402

from app.agents.core.researcher import Passage  # noqa: E402
from app.agents.tasks import APPLICATION_MAP, AGENTS_BY_NAME, TaskAgent, TaskResult, capability, resolve, supported_applications, tier_for  # noqa: E402
from app.orchestrator.orchestrator import Orchestrator  # noqa: E402
from app.plugins import available, call_tool, list_tools, register_tool  # noqa: E402

print("[8] in-process: the registry")
for app_type in ApplicationType:
    agent = resolve(app_type, {})
    check(f"ApplicationType.{app_type.name} resolves, and by plain name", type(agent) is type(resolve(app_type.value, {})))
    check(f"its wire value is unchanged: {app_type.value}", app_type.name == app_type.value and app_type.value in EXISTING)
    check("its tier holds", tier_for(app_type).value == EXISTING[app_type.value][1])
check("every name the enum knows is registered", {a.value for a in ApplicationType} <= set(supported_applications()))
check("the by-name agents are all still there",
      {"checklist_drafter", "document_reader", "knowledge_qa", "researcher", "rendering_refiner", "document_markup",
       "general_assist", "document_ingest"} <= set(AGENTS_BY_NAME))
try:
    resolve("no_such_application", {})
    check("resolve raises on an unknown name", False)
except KeyError:
    check("resolve raises on an unknown name", True)
check("the enum and a plain name compare equal", ApplicationType.document_ingest == "document_ingest")

now = datetime.now(timezone.utc)


def make_job(application, tier=ModelTier.everyday):
    return Job(job_id="j", application=application, model_tier=tier, input=JobInput(), created_at=now, updated_at=now)


check("Job takes an enum, and holds a plain name", type(make_job(ApplicationType.document_read).application) is str
      and make_job(ApplicationType.document_read).application == "document_read")
check("and sends it as its wire value", json.loads(make_job(ApplicationType.document_read).model_dump_json())["application"] == "document_read")
for bad in ("", "Upper", "a b", "../x", "x" * 65, "trailing\n", 7):
    try:
        make_job(bad)
        check(f"Job refuses {bad!r}", False)
    except ValueError:
        check(f"Job refuses {bad!r}", True)


def refused(label, fn, exc=ValueError):
    try:
        fn()
        check(label, False)
    except exc:
        check(label, True)


class _Plain:
    pass


class _Agent(TaskAgent):
    pass


refused("a declaration needs a TaskAgent", lambda: capability("x_plain", tier=ModelTier.everyday)(_Plain), TypeError)
refused("and a real tier", lambda: capability("x_tier", tier="everyday")(_Agent), TypeError)
refused("and a well-formed name", lambda: capability("Bad Name", tier=ModelTier.everyday)(_Agent))
check("none of those registered", not {"x_plain", "x_tier", "Bad Name"} & set(APPLICATION_MAP))

orch_cfg = {"model_name": "none", "model_endpoint": "http://127.0.0.1:9/v1", "vector_store_backend": "stub", "queue_backend": "memory",
            "embedding_backend": "hash"}
orch = Orchestrator(orch_cfg)
job = make_job("no_such_application")
orch.run_job(job)
check("an unknown application that reaches the orchestrator directly fails loudly",
      job.status.value == "failed" and any("no task agent registered" in line for line in job.log), str(job.log))

print("[9] in-process: tools")


def _passage(text, score):
    prov = Provenance(method=ExtractionMethod.retrieval, confidence=score, verification=VerificationState.unverified,
                      source_filename="doc.pdf", source_page=3, source_scope="curated", note="retrieved-from-kb: doc.pdf#chunk0")
    return Passage(value=ProvenancedValue(value=text, provenance=prov), score=score)


class _SearchOnly:
    """Offers search and nothing else, so a tool that tried to write would raise AttributeError."""

    def __init__(self, hits):
        self.hits, self.calls = hits, []

    def search(self, query, k=5, min_score=None):
        self.calls.append((query, k))
        return self.hits[:k]


class _ToolAgent(TaskAgent):
    def handle(self, job):
        return TaskResult(job.application, output=None, requires_human_review=True, provenance_summary="")


retriever = _SearchOnly([_passage("Retention is seven years.", 0.9), _passage("Second passage.", 0.5)])
agent = _ToolAgent({}, retriever=retriever)
got = agent.tool("corpus_search", query="retention", k=1)
check("an agent reaches a tool through the base class, with its own retriever", retriever.calls == [("retention", 1)], str(retriever.calls))
check("the result is the passage, with its citation", got["found"] and got["passages"][0]["text"] == "Retention is seven years."
      and got["passages"][0]["filename"] == "doc.pdf" and got["passages"][0]["page"] == 3 and got["passages"][0]["scope"] == "curated", str(got))
check("k is bounded", agent.tool("corpus_search", query="retention", k=10_000) and retriever.calls[-1][1] == 20, str(retriever.calls[-1]))
none = _ToolAgent({}, retriever=_SearchOnly([])).tool("corpus_search", query="absent")
check("no match says so, and invents nothing", none["found"] is False and none["passages"] == [] and none["reason"], str(none))
empty = agent.tool("corpus_search", query="   ")
check("an empty query doesn't search", empty["found"] is False and len(retriever.calls) == 2, str(empty))
unwired = _ToolAgent({}).tool("corpus_search", query="anything")
check("no retriever is reported as that", unwired["found"] is False and "retriever" in unwired["reason"], str(unwired))
refused("an unknown tool raises, never silent", lambda: agent.tool("no_such_tool"), KeyError)


def _echo(cfg, *, retriever=None, name="", kind=""):
    return {"name": name, "kind": kind, "had_retriever": retriever is not None}


register_tool("test_echo", _echo, "Echoes its parameters, for this test.")
check("register_tool lists a tool", "test_echo" in available("tool")
      and {"name": "test_echo", "description": "Echoes its parameters, for this test."} in list_tools())
check("a tool can use any parameter name", call_tool("test_echo", {}, name="n", kind="k") == {"name": "n", "kind": "k", "had_retriever": False})
refused("a tool needs a description", lambda: register_tool("test_blank", _echo, "  "))
refused("another function can't take a tool's name", lambda: register_tool("corpus_search", _echo, "Replacement."))
check("which stays what it was", "search" in {t["name"]: t["description"] for t in list_tools()}["corpus_search"].lower())

print("PASS" if PASS else "FAIL")
sys.exit(0 if PASS else 1)
