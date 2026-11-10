"""test_hardware_gate_g1.py: the G1 runner submits once, judges a grounded answer, and leaves evidence.

Runs scripts/quality/hardware_gate_g1.py in-process against a scripted stand-in for the orchestrator's
HTTP contract (health, models, submit, status, result). No model, no Redis, no production host. What is
under test is the gate's own behaviour: what it refuses to send, how it decides, that it never retries
or cancels, and that the evidence it writes never carries the token. Run with ./build.sh.
"""
from __future__ import annotations

import contextlib
import io
import json
import re
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from quality import hardware_gate_g1 as gate  # noqa: E402

PASS = True


def check(label, ok, detail=""):
    global PASS
    PASS = PASS and bool(ok)
    print(f"  [{'PASS' if ok else 'FAIL'}] {label}" + (f": {detail}" if detail else ""))


TOKEN = "qe-g1-test-token-0123456789abcdef0123456789"
MODEL = gate.DEFAULT_MODEL
QUESTION = "What is the main roof area of Building Alpha in the QE fixture?"
GROUNDED = {
    "status": "completed", "requires_human_review": False, "cancel_requested": False,
    "provenance_summary": f"answered from 1 source(s): ['retrieved-from-kb: alpha.pdf#chunk3']; model: {MODEL}",
    "failure": None,
    "result": {"output": {"answer": "The main roof area of Building Alpha is 6,100 SF, per sheet A101.",
                          "sources": ["retrieved-from-kb: alpha.pdf#chunk3"],
                          "citations": [{"scope": "curated", "filename": "alpha.pdf", "page": 1, "score": 0.81}]},
               "detail": "grounded answer", "log": ["routed -> knowledge_qa @ tier everyday"]},
}
NOT_FOUND = {
    "status": "needs_review", "requires_human_review": True, "cancel_requested": False,
    "provenance_summary": f"not found: 0 passages retrieved; model: {MODEL}", "failure": None,
    "result": {"output": {"answer": gate.NOT_FOUND_PREFIX + " in the organization's records that answers this, "
                                    "so there is no grounded answer. Flagged for review: the answer may still be "
                                    "there, worded differently.",
                          "sources": [], "citations": [], "searched": []},
               "detail": "not found - flagged for review", "log": ["ungrounded synthesis refused: 0 grounding passages"]},
}

LOG: list[tuple] = []
SCN: dict = {}


def reset(**scenario):
    LOG.clear()
    SCN.clear()
    SCN.update({"health_status": 200, "submit_status": 202, "status_sequence": ["queued", "running", "completed"],
                "result": GROUNDED, "polls": 0, "loaded": False,
                "ps": [{"name": MODEL, "size": 32_480_000_000, "size_vram": 32_480_000_000}]})
    SCN.update(scenario)


class Stub(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        return

    def _send(self, code, body):
        blob = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(blob)))
        self.end_headers()
        self.wfile.write(blob)

    def _authed(self):
        return self.headers.get("Authorization") == f"Bearer {TOKEN}"

    def do_GET(self):  # noqa: N802
        path = urlparse(self.path).path
        LOG.append(("GET", path, self.headers.get("Authorization")))
        if path == "/api/ps":
            return self._send(200, {"models": SCN["ps"]})
        if not self._authed():
            return self._send(401, {"detail": "unauthorized"})
        if path == "/health":
            return self._send(SCN["health_status"], {"status": "ok", "services": {"redis": "up"}})
        if path == "/models":
            return self._send(200, {"models": [{"name": MODEL, "loaded": SCN["loaded"], "size_gb": 32.5}],
                                    "memory_total_gb": 121.7, "memory_available_gb": 115.8, "default": MODEL})
        m = re.match(r"^/jobs/([^/]+)/status$", path)
        if m:
            seq = SCN["status_sequence"]
            status = seq[min(SCN["polls"], len(seq) - 1)]
            SCN["polls"] += 1
            if status in gate.TERMINAL:
                SCN["loaded"] = True
            return self._send(200, {"job_id": m.group(1), "status": status,
                                    "requires_human_review": SCN["result"].get("requires_human_review", False),
                                    "cancel_requested": False})
        m = re.match(r"^/jobs/([^/]+)/result$", path)
        if m:
            return self._send(200, dict(SCN["result"], job_id=m.group(1)))
        return self._send(404, {"detail": "not found"})

    def do_POST(self):  # noqa: N802
        path = urlparse(self.path).path
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length).decode() or "{}") if length else {}
        LOG.append(("POST", path, self.headers.get("Authorization"), body))
        if not self._authed():
            return self._send(401, {"detail": "unauthorized"})
        if path == "/jobs":
            status = SCN["submit_status"]
            if status == 202:
                return self._send(202, {"job_id": body.get("job_id")})
            return self._send(status, {"detail": "scripted refusal"})
        if path.endswith("/cancel"):
            return self._send(200, {"state": "requested"})
        return self._send(404, {"detail": "not found"})


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


server = Server(("127.0.0.1", 0), Stub)
threading.Thread(target=server.serve_forever, daemon=True).start()
URL = f"http://127.0.0.1:{server.server_address[1]}"

WORK = Path(tempfile.mkdtemp(prefix="alis-g1-test-"))
MEMINFO = WORK / "meminfo"
MEMINFO.write_text("MemTotal:       133815308 kB\nMemFree:        120000000 kB\nMemAvailable:   127402000 kB\n")
EVIDENCE = WORK / "evidence"
BASE_ENV = {"ALIS_HW_ACCEPT": "owner-confirmed", "ALIS_ORCH_TOKEN": TOKEN}
BASE_ARGS = ["--url", URL, "--question", QUESTION, "--expect", "6,100 SF", "--evidence-dir", str(EVIDENCE),
             "--meminfo", str(MEMINFO), "--poll-interval", "0.05", "--no-journal", "--ollama-url", URL]


def run(args=None, env=None):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        rc = gate.run(BASE_ARGS if args is None else args, BASE_ENV if env is None else env)
    return rc, out.getvalue()


def posts():
    return [entry for entry in LOG if entry[0] == "POST" and entry[1] == "/jobs"]


def cancels():
    return [entry for entry in LOG if entry[0] == "POST" and entry[1].endswith("/cancel")]


def latest_evidence():
    files = sorted(EVIDENCE.glob("G1-*.json"), key=lambda p: p.stat().st_mtime_ns)
    record = json.loads(files[-1].read_text())
    return record, files[-1], files[-1].with_suffix(".md")


print("=== test_hardware_gate_g1 ===")

print("-- refusals before any request")
reset()
rc, out = run(env={"ALIS_ORCH_TOKEN": TOKEN})
check("without owner confirmation it prints the procedure and contacts nothing", rc == 0 and "procedure" in out and not LOG)

reset()
rc, out = run(["--url", "http://192.0.2.10:8200"] + BASE_ARGS[2:])
check("a non-loopback URL is refused", rc == 2 and "not loopback" in out and not LOG)

for echo in ("Reply with exactly SPARK-QE-G2-OK and no other words.", "Say exactly: hello", "Respond only with exactly OK",
             "Please repeat this exactly: 6,100 SF", "what is spark-qe-g2-ok"):
    reset()
    rc, out = run(["--url", URL, "--question", echo, "--expect", "OK-TOKEN"] + BASE_ARGS[6:])
    check(f"an echo instruction is refused unsent: {echo[:40]!r}", rc == 2 and "exact-echo" in out and not LOG)
check("a question that merely contains 'say exactly' is not an echo",
      not gate.looks_like_echo("Does the specification say exactly how many stalls are required?"))
check("the real question is not an echo", not gate.looks_like_echo(QUESTION))

reset()
rc, out = run(["--url", URL, "--question", "Is the roof area 6,100 SF?", "--expect", "6,100 SF"] + BASE_ARGS[6:])
check("an expected token inside the question is refused", rc == 2 and "already appear in the question" in out and not LOG)

reset()
rc, out = run(env={"ALIS_HW_ACCEPT": "owner-confirmed"})
check("no token: refused", rc == 2 and "no service token" in out and not LOG)
reset()
rc, out = run(env={"ALIS_HW_ACCEPT": "owner-confirmed", "ALIS_ORCH_TOKEN": "short"})
check("a short token: refused", rc == 2 and "too short" in out and not LOG)

secrets = WORK / "secrets.txt"
secrets.write_text("\n".join(["# comment", "OTHER_KEY=abc", f'ALIS_ORCH_TOKEN="{TOKEN}"', ""]))
check("the token is read from a KEY=VALUE secrets file", gate.read_token(str(secrets), {}) == TOKEN)
bare = WORK / "token.txt"
bare.write_text(TOKEN + "\n")
check("or from a file holding only the token", gate.read_token(str(bare), {}) == TOKEN)
other = WORK / "other.txt"
other.write_text("OTHER_KEY=abc\n")
check("a file without the key yields nothing", gate.read_token(str(other), {}) is None)
check("a missing file yields nothing", gate.read_token(str(WORK / "absent"), {}) is None)

print("-- a grounded answer passes")
reset()
rc, out = run()
record, json_path, md_path = latest_evidence()
check("exit 0 and [PASS]", rc == 0 and "[PASS] G1 PASS" in out, "" if rc == 0 else out[-300:])
check("exactly one submission, no cancel", len(posts()) == 1 and not cancels())
sent = posts()[0][3]
check("the job is general_assist in knowledge_qa mode on the requested model",
      sent["application"] == "general_assist" and sent["model_tier"] == "everyday"
      and sent["input"]["parameters"] == {"mode": "knowledge_qa", "model": MODEL}
      and sent["input"]["instruction"] == QUESTION and sent["job_id"].startswith("qe-g1-"))
check("the submission carried the bearer token", posts()[0][2] == f"Bearer {TOKEN}")
check("evidence JSON and Markdown exist", json_path.is_file() and md_path.is_file())
check("the decision is recorded", record["decision"] == "PASS" and record["reasons"] == []
      and record["terminal_status"] == "completed" and record["job_id"] == sent["job_id"])
check("status timeline recorded", [s["status"] for s in record["status_timeline"]] == ["queued", "running", "completed"])
mem = record["memory"]
check("memory before/during/after from meminfo",
      mem["before"]["MemTotal"] == 127.62 and mem["during"]["samples"] >= 1 and mem["during"]["min_available"] == 121.5
      and mem["after"]["MemAvailable"] == 121.5)
check("residency before/after from Ollama and /models",
      record["resident_before"] == [MODEL] and record["resident_after"] == [MODEL]
      and record["loaded_before"] == [] and record["loaded_after"] == [MODEL])
check("the answer, sources and provenance are in the record",
      record["answer"].startswith("The main roof area") and record["sources"] and f"model: {MODEL}" in record["provenance_summary"])
for path in (json_path, md_path):
    text = path.read_text()
    check(f"{path.suffix} evidence never carries the token or an Authorization header",
          TOKEN not in text and "Authorization" not in text and "Bearer" not in text)
check("the Markdown record states the decision and the question",
      "— PASS" in md_path.read_text() and QUESTION in md_path.read_text())

print("-- loose token matching")
ok, reasons = gate.evaluate(GROUNDED, ["6100 sf", "sheet A101"], MODEL)
check("commas, case and spacing do not matter", ok and reasons == [])
ok, reasons = gate.evaluate(GROUNDED, ["6,200 SF"], MODEL)
check("a wrong number fails", not ok and any("missing" in r for r in reasons))

print("-- refusals and failures are failures, with reasons")
reset(status_sequence=["running", "needs_review"], result=NOT_FOUND)
rc, out = run()
record, _, _ = latest_evidence()
check("the not-found refusal fails the gate", rc == 1 and record["decision"] == "FAIL")
joined = " | ".join(record["reasons"])
check("with every reason named", "not completed" in joined and "flagged" in joined and "not-found message" in joined
      and "no citations" in joined and "missing" in joined, joined)
check("still one submission, no cancel", len(posts()) == 1 and not cancels())

ungrounded_token = json.loads(json.dumps(GROUNDED))
ungrounded_token["result"]["output"]["answer"] = "The roof area is 5,900 SF per sheet A101."
reset(result=ungrounded_token)
rc, out = run()
record, _, _ = latest_evidence()
check("a cited answer without the expected token fails", rc == 1 and any("missing" in r for r in record["reasons"]))

no_model = json.loads(json.dumps(GROUNDED))
no_model["provenance_summary"] = "answered from 1 source(s): ['retrieved-from-kb: alpha.pdf#chunk3']"
reset(result=no_model)
rc, out = run()
record, _, _ = latest_evidence()
check("a result whose provenance lacks the requested model fails", rc == 1 and any("provenance" in r for r in record["reasons"]))

partial = json.loads(json.dumps(GROUNDED))
partial.update({"status": "needs_review", "requires_human_review": True})
ok, reasons = gate.evaluate(partial, ["6,100 SF"], MODEL)
check("a flagged partial answer does not pass", not ok and any("flagged" in r for r in reasons))

print("-- transport outcomes")
reset(submit_status=429)
rc, out = run()
record, _, _ = latest_evidence()
check("a 429 on submit fails and is not retried", rc == 1 and len(posts()) == 1 and record["submit_status"] == 429
      and not [e for e in LOG if e[0] == "GET" and "/status" in e[1]])

reset(status_sequence=["running"])
rc, out = run(BASE_ARGS + ["--timeout", "0.5"])
record, _, _ = latest_evidence()
check("no terminal status within the timeout fails, leaves the job, never cancels",
      rc == 1 and record["reasons"][0].startswith("no terminal status") and len(posts()) == 1 and not cancels()
      and record["terminal_status"] == "running")

reset()
rc, out = run(env={"ALIS_HW_ACCEPT": "owner-confirmed", "ALIS_ORCH_TOKEN": "wrong-token-0123456789abcdef0123456789"})
record, _, _ = latest_evidence()
check("a rejected token fails at /health and nothing is submitted",
      rc == 1 and "/health answered 401" in record["reasons"][0] and not posts())

reset(health_status=503)
rc, out = run()
check("an unhealthy orchestrator is not given a job", rc == 1 and not posts())

server.shutdown()
print(f"\n=== test_hardware_gate_g1: {'PASS' if PASS else 'FAIL'} ===")
sys.exit(0 if PASS else 1)
