#!/usr/bin/env python3
"""Hardware gate G1: Qwen3 30B answers one grounded question through the installed orchestrator.

The gate is the installed application, not raw Ollama: one `general_assist` job in `knowledge_qa`
mode, which always retrieves before it answers. G1 passes when the job completes, the answer carries
every expected token, and it cites at least one source. An instruction such as "Reply with exactly
<token>" can never pass and is refused here before anything is sent: nothing is retrieved for it,
and plain chat refuses an ungrounded answer by design (app/agents/tasks/general_assist.py). The
2026-11-09 run failed on exactly that, and said nothing about the model or the hardware.

Default: print the procedure, contact nothing, exit 0.
Live run: ALIS_HW_ACCEPT=owner-confirmed, a loopback --url, and the service token (env ALIS_ORCH_TOKEN
or --token-file). Exactly one POST /jobs, never retried. Every live run writes an evidence record
(JSON and Markdown) outside the tree. The token is never written or printed.

Memory evidence comes from /proc/meminfo sampled while the job runs, plus the orchestrator's /models
and Ollama's /api/ps before and after: nvidia-smi reports nothing usable on the GB10's unified memory.

Standard library only, so this file runs on the node as `python3 scripts/quality/hardware_gate_g1.py`.
Exit codes: 0 pass (or procedure only), 1 fail, 2 refused before any request was sent.
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import re
import subprocess
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

GATE = "G1"
TITLE = "Qwen3 30B grounded chat through the installed orchestrator"
DEFAULT_MODEL = "qwen3:30b-a3b-instruct-2507-q8_0"
DEFAULT_TIMEOUT_S = 180
DEFAULT_OLLAMA_URL = "http://127.0.0.1:11434"
TERMINAL = {"completed", "needs_review", "failed"}
NOT_FOUND_PREFIX = "Retrieval found nothing"
# scripts/gen_service_token.py yields 43 characters; anything materially shorter is not a service token.
MIN_TOKEN_LEN = 32
_ECHO = re.compile(r"\b(?:reply|respond|answer|say|print|output|return|repeat)\b[^.?!]{0,40}\bexactly\b", re.I)
_ECHO_TOKEN = re.compile(r"\bSPARK-QE-", re.I)
_JOURNAL_MARKERS = ("llama_model_loader", "model loaded", "offloaded", "system memory", "new model will fit",
                    "/v1/chat/completions", "/v1/embeddings", "/api/chat", "/api/embed", "load_tensors",
                    "loaded runners", "unloading", "gpu memory")

PROCEDURE = {
    "gate": GATE,
    "title": TITLE,
    "path": "POST /jobs on the installed orchestrator: application=general_assist, parameters.mode=knowledge_qa",
    "pass": "status completed; every --expect token in the answer; citations and sources nonempty; "
            "provenance names the requested model",
    "fail": "needs_review or failed; the not-found message; a missing token; no citations; no terminal status "
            "within the timeout",
    "invalid": "an exact-echo instruction, or an expected token that already appears in the question; "
               "refused before any request is sent",
    "question": "a fact the configured index holds: a planted fixture in an isolated index "
                "(docs/LANE3_INFERENCE_QUALIFICATION.md, M1), or, with the owner's approval, one read-only "
                "question answerable from the production index",
    "authorization": "ALIS_HW_ACCEPT=owner-confirmed, loopback --url, token from env ALIS_ORCH_TOKEN or --token-file",
    "submissions": "exactly one; a 409/429/5xx is recorded and never retried",
    "timeout_s": DEFAULT_TIMEOUT_S,
    "evidence": "JSON + Markdown under --evidence-dir (default ~/alis-qe-evidence/hardware-gates): request, "
                "status timeline, result, /proc/meminfo before/during/after, /models and Ollama /api/ps before/after, "
                "Ollama journal lines for the window when readable; never the token",
    "side_effects": "one job record and result in the orchestrator's queue store; the chat model may stay resident "
                    "until Ollama's keep-alive expires",
    "not_done_here": "no Redis, Qdrant or SQLite access; no cancel; no model unload; no restart",
}


def _utc() -> datetime:
    return datetime.now(timezone.utc)


def _iso(ts: datetime) -> str:
    return ts.isoformat(timespec="seconds").replace("+00:00", "Z")


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").lower()).strip()


def _loose(text: str) -> str:
    return _norm(text).replace(",", "")


def _loopback(url: str) -> bool:
    try:
        return urlparse(url).hostname in {"127.0.0.1", "localhost", "::1"}
    except ValueError:
        return False


def looks_like_echo(instruction: str) -> bool:
    """An instruction that asks the model to repeat a fixed string. Nothing is retrieved for it.

    Imperatives such as "Reply with exactly X" are echoes; a question that happens to contain
    "say exactly" is not, so a question mark clears the imperative form. The old gate token
    is refused in any form.
    """
    text = instruction or ""
    if _ECHO_TOKEN.search(text):
        return True
    return bool(_ECHO.search(text)) and "?" not in text


def validate(question: str, expects: list[str], url: str, token: str | None) -> list[str]:
    """Why a live run must not start. Empty means it may."""
    reasons = []
    if not url:
        reasons.append("no orchestrator URL (--url or ALIS_HW_ACCEPT_URL)")
    elif not _loopback(url):
        reasons.append("the orchestrator URL is not loopback; G1 runs on the node")
    if not (question or "").strip():
        reasons.append("no --question")
    elif looks_like_echo(question):
        reasons.append("exact-echo instructions are invalid for general_assist: nothing is retrieved for them "
                       "and ungrounded output is refused by design")
    tokens = [t for t in expects if (t or "").strip()]
    if not tokens:
        reasons.append("no --expect token; the answer must be checkable")
    inside = [t for t in tokens if _loose(t) in _loose(question)]
    if inside:
        reasons.append("expected token(s) already appear in the question, so an echo would pass: "
                       + ", ".join(repr(t) for t in inside))
    if not token:
        reasons.append("no service token (env ALIS_ORCH_TOKEN or --token-file)")
    elif len(token) < MIN_TOKEN_LEN:
        reasons.append("the service token is too short to be one")
    return reasons


def read_token(path: str | None, env: dict) -> str | None:
    """The service token from --token-file (a KEY=VALUE secrets file or a bare token) or the environment."""
    if path:
        try:
            text = Path(os.path.expanduser(path)).read_text(encoding="utf-8")
        except OSError:
            return None
        for raw in text.splitlines():
            line = raw.strip()
            if line.startswith("ALIS_ORCH_TOKEN="):
                return line.split("=", 1)[1].strip().strip('"').strip("'") or None
        lines = [line.strip() for line in text.splitlines() if line.strip() and not line.strip().startswith("#")]
        return lines[0] if len(lines) == 1 and "=" not in lines[0] else None
    return (env.get("ALIS_ORCH_TOKEN") or "").strip() or None


def evaluate(result: dict, expects: list[str], model: str | None) -> tuple[bool, list[str]]:
    """The G1 decision on a GET /jobs/{id}/result body. Reasons are empty exactly when it passes."""
    reasons: list[str] = []
    status = result.get("status")
    failure = result.get("failure") or {}
    body = result.get("result") or {}
    output = body.get("output") if isinstance(body, dict) else None
    output = output if isinstance(output, dict) else {}
    answer = output.get("answer") if isinstance(output.get("answer"), str) else ""
    sources = output.get("sources") or []
    citations = output.get("citations") or []
    if status != "completed":
        detail = f" ({failure.get('code')}: {failure.get('message')})" if failure else ""
        reasons.append(f"terminal status {status!r}, not completed{detail}")
    if result.get("requires_human_review"):
        reasons.append("flagged for human review")
    if not answer.strip():
        reasons.append("empty answer")
    elif answer.startswith(NOT_FOUND_PREFIX):
        reasons.append("the not-found message: nothing grounded answered the question")
    missing = [t for t in expects if _loose(t) not in _loose(answer)]
    if missing:
        reasons.append("expected token(s) missing from the answer: " + ", ".join(repr(t) for t in missing))
    if not citations:
        reasons.append("no citations")
    if not sources:
        reasons.append("no sources")
    provenance = result.get("provenance_summary") or ""
    if model and f"model: {model}" not in provenance:
        reasons.append(f"provenance does not name the requested model {model!r}")
    return (not reasons), reasons


class Client:
    """Bearer-token JSON calls. Returns (status, body); a transport failure raises URLError."""

    def __init__(self, base: str, token: str, timeout_s: float = 10.0):
        self.base = base.rstrip("/")
        self._token = token
        self.timeout_s = timeout_s
        self.calls: list[dict] = []

    def call(self, method: str, path: str, body: dict | None = None) -> tuple[int, Any]:
        data = json.dumps(body).encode() if body is not None else None
        headers = {"Authorization": f"Bearer {self._token}", "Accept": "application/json"}
        if data is not None:
            headers["Content-Type"] = "application/json"
        req = Request(self.base + path, data=data, method=method, headers=headers)
        started = time.monotonic()
        try:
            with urlopen(req, timeout=self.timeout_s) as resp:
                status, raw = resp.status, resp.read()
        except HTTPError as exc:
            status, raw = exc.code, exc.read()
        self.calls.append({"at": _iso(_utc()), "method": method, "path": path, "status": status,
                           "ms": round((time.monotonic() - started) * 1000, 1)})
        try:
            return status, json.loads(raw.decode("utf-8", "replace") or "null")
        except json.JSONDecodeError:
            return status, {"raw": raw.decode("utf-8", "replace")[:2000]}


def meminfo(path: str) -> dict | None:
    """MemTotal / MemAvailable in GiB, or None where /proc/meminfo does not exist."""
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError:
        return None
    values = {}
    for line in text.splitlines():
        key, _, rest = line.partition(":")
        if key in {"MemTotal", "MemAvailable", "MemFree"}:
            try:
                values[key] = round(int(rest.split()[0]) / (1024 * 1024), 2)
            except (IndexError, ValueError):
                continue
    return values or None


def ollama_ps(url: str) -> dict:
    """Ollama's resident models, read-only. Unreachable is recorded, not fatal."""
    if not url:
        return {"skipped": True, "reason": "no Ollama URL"}
    try:
        with urlopen(Request(url.rstrip("/") + "/api/ps", method="GET"), timeout=5) as resp:
            body = json.loads(resp.read().decode("utf-8", "replace") or "{}")
    except (URLError, HTTPError, json.JSONDecodeError, OSError) as exc:
        return {"unavailable": type(exc).__name__}
    resident = []
    for model in body.get("models") or []:
        resident.append({"name": model.get("name"), "size_gb": round((model.get("size") or 0) / 1e9, 1),
                         "size_vram_gb": round((model.get("size_vram") or 0) / 1e9, 1),
                         "expires_at": model.get("expires_at")})
    return {"resident": resident}


def ollama_journal(since: datetime, until: datetime) -> dict:
    """Ollama's journal lines for the window, filtered to loads, memory and inference calls. Best effort."""
    try:
        out = subprocess.run(["journalctl", "-u", "ollama", "--no-pager", "-o", "short-iso",
                              "--since", since.astimezone().strftime("%Y-%m-%d %H:%M:%S"),
                              "--until", until.astimezone().strftime("%Y-%m-%d %H:%M:%S")],
                             capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"unavailable": type(exc).__name__}
    if out.returncode != 0:
        return {"unavailable": f"journalctl exit {out.returncode}", "stderr": out.stderr.strip()[:300]}
    lines = [line for line in out.stdout.splitlines() if any(m in line for m in _JOURNAL_MARKERS)]
    return {"lines": lines[:200], "truncated": len(lines) > 200, "total_lines": len(out.stdout.splitlines())}


def _loaded_names(models_body: Any) -> list[str]:
    if not isinstance(models_body, dict):
        return []
    return sorted(m.get("name") for m in models_body.get("models") or [] if isinstance(m, dict) and m.get("loaded"))


def _redact(text: str, token: str | None) -> str:
    return text.replace(token, "[REDACTED]") if token else text


def write_evidence(directory: Path, record: dict, token: str | None) -> tuple[Path, Path]:
    directory.mkdir(parents=True, exist_ok=True)
    stamp = record["started_utc"].replace(":", "").replace("-", "")
    stem = f"{GATE}-{stamp}-{record.get('job_id') or 'not-submitted'}"
    json_path = directory / f"{stem}.json"
    md_path = directory / f"{stem}.md"
    json_path.write_text(_redact(json.dumps(record, indent=2, sort_keys=True), token) + "\n", encoding="utf-8")
    md_path.write_text(_redact(render_markdown(record), token), encoding="utf-8")
    return json_path, md_path


def render_markdown(r: dict) -> str:
    mem = r.get("memory") or {}
    before, after = mem.get("before") or {}, mem.get("after") or {}
    during = mem.get("during") or {}
    decision = r.get("decision") or "NOT RUN"
    lines = [
        f"# {GATE} — {TITLE} — {decision}",
        "",
        f"- Started (UTC): {r.get('started_utc')}; finished: {r.get('finished_utc')}",
        f"- Installed release: {r.get('release') or 'not recorded'}",
        f"- Node: {r.get('platform')}",
        f"- Path: `POST /jobs` general_assist, mode knowledge_qa, on the installed orchestrator",
        f"- Model requested: `{r.get('model')}`; provenance: {r.get('provenance_summary') or 'none'}",
        f"- Question: {r.get('question')!r}",
        f"- Expected token(s): {', '.join(repr(t) for t in r.get('expects') or [])}",
        f"- Job id: {r.get('job_id') or 'not submitted'}; submit HTTP {r.get('submit_status')}; "
        f"terminal status: {r.get('terminal_status') or 'none'}; elapsed: {r.get('elapsed_s')} s",
        f"- Memory (GiB): total {before.get('MemTotal')}; available before {before.get('MemAvailable')}, "
        f"minimum during {during.get('min_available')}, after {after.get('MemAvailable')}; "
        f"samples {during.get('samples', 0)}",
        f"- Resident before: {r.get('resident_before')}; after: {r.get('resident_after')}",
        "",
        "## Decision",
        "",
        f"**{decision}**" + (": " + "; ".join(r.get("reasons") or []) if r.get("reasons") else "."),
        "",
        "## Answer",
        "",
        "```",
        (r.get("answer") or "(none)")[:4000],
        "```",
        "",
        f"Sources: {json.dumps(r.get('sources') or [])}",
        "",
        "## Limitations",
        "",
        "- Memory comes from /proc/meminfo sampled once per poll; the true peak may fall between samples. "
        "nvidia-smi reports nothing usable on the GB10's unified memory.",
        "- One submission, no retry, no cancel. A job that never reached a terminal status is left as found.",
        f"- Evidence files hold the result as returned; the service token is never written.",
        "",
    ]
    return "\n".join(lines)


def parse_args(argv: list[str], env: dict) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=f"Hardware gate {GATE}: {TITLE}")
    parser.add_argument("--url", default=(env.get("ALIS_HW_ACCEPT_URL") or "").strip(),
                        help="installed orchestrator base URL, loopback only (default ALIS_HW_ACCEPT_URL)")
    parser.add_argument("--question", default="", help="one question the configured index can answer")
    parser.add_argument("--expect", action="append", default=[], help="a token the answer must contain (repeatable)")
    parser.add_argument("--model", default=DEFAULT_MODEL, help="the model the job must run on")
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT_S, help="seconds to a terminal status")
    parser.add_argument("--poll-interval", type=float, default=1.0)
    parser.add_argument("--token-file", default=None, help="secrets file (KEY=VALUE) or a file holding only the token")
    parser.add_argument("--evidence-dir", default=env.get("ALIS_HW_EVIDENCE_DIR")
                        or str(Path.home() / "alis-qe-evidence" / "hardware-gates"))
    parser.add_argument("--release", default="", help="installed release identity for the record")
    parser.add_argument("--deployed-from", default="", help="file whose first line names the installed release")
    parser.add_argument("--ollama-url", default=DEFAULT_OLLAMA_URL, help="Ollama base URL for /api/ps; '' skips")
    parser.add_argument("--meminfo", default="/proc/meminfo")
    parser.add_argument("--no-journal", action="store_true", help="do not read Ollama's journal")
    return parser.parse_args(argv)


def run(argv: list[str], env: dict | None = None) -> int:
    env = dict(os.environ if env is None else env)
    args = parse_args(argv, env)
    if env.get("ALIS_HW_ACCEPT") != "owner-confirmed":
        print(json.dumps({"authorized": False, "contacted": False, "procedure": PROCEDURE}, indent=2))
        print(f"[PASS] {GATE} procedure recorded; nothing contacted (ALIS_HW_ACCEPT is not owner-confirmed)")
        return 0

    token = read_token(args.token_file, env)
    refusals = validate(args.question, args.expect, args.url, token)
    if refusals:
        for reason in refusals:
            print(f"[REFUSED] {reason}")
        print(f"[FAIL] {GATE} not run: inputs refused before any request")
        return 2

    started = _utc()
    release = args.release.strip()
    if not release and args.deployed_from:
        try:
            release = Path(args.deployed_from).read_text(encoding="utf-8").strip().splitlines()[0]
        except (OSError, IndexError):
            release = ""
    record: dict[str, Any] = {
        "gate": GATE, "title": TITLE, "started_utc": _iso(started), "release": release or None,
        "platform": f"{platform.system()} {platform.release()} {platform.machine()}",
        "orchestrator_url": args.url, "model": args.model, "question": args.question, "expects": args.expect,
        "timeout_s": args.timeout, "job_id": None, "submit_status": None, "terminal_status": None,
        "status_timeline": [], "memory": {"before": meminfo(args.meminfo), "during": {"samples": 0}, "after": None},
        "decision": None, "reasons": [],
    }
    client = Client(args.url, token)
    evidence_dir = Path(os.path.expanduser(args.evidence_dir))

    def finish(decision: str, reasons: list[str], exit_code: int) -> int:
        finished = _utc()
        record["finished_utc"] = _iso(finished)
        record["elapsed_s"] = round((finished - started).total_seconds(), 1)
        record["memory"]["after"] = meminfo(args.meminfo)
        record["ollama_ps_after"] = ollama_ps(args.ollama_url)
        record["resident_after"] = [m.get("name") for m in record["ollama_ps_after"].get("resident") or []]
        try:
            status, models_after = client.call("GET", "/models")
            record["models_after"] = {"status": status, "body": models_after}
            record["loaded_after"] = _loaded_names(models_after)
        except URLError as exc:
            record["models_after"] = {"unavailable": type(exc).__name__}
        if not args.no_journal:
            record["ollama_journal"] = ollama_journal(started, finished)
        record["decision"], record["reasons"], record["calls"] = decision, reasons, client.calls
        json_path, md_path = write_evidence(evidence_dir, record, token)
        print(f"evidence: {json_path}")
        print(f"evidence: {md_path}")
        for reason in reasons:
            print(f"  reason: {reason}")
        print(f"[{'PASS' if exit_code == 0 else 'FAIL'}] {GATE} {decision}: job {record.get('job_id')}, "
              f"terminal status {record.get('terminal_status')}, {record['elapsed_s']} s")
        return exit_code

    # Before: health, residency, memory.
    try:
        status, health = client.call("GET", "/health")
    except URLError as exc:
        record["health_before"] = {"unavailable": type(exc).__name__}
        return finish("FAIL", [f"the orchestrator did not answer /health ({type(exc).__name__})"], 1)
    record["health_before"] = {"status": status, "body": health}
    if status != 200:
        return finish("FAIL", [f"/health answered {status}; not submitting"], 1)
    try:
        status, models_before = client.call("GET", "/models")
        record["models_before"] = {"status": status, "body": models_before}
        record["loaded_before"] = _loaded_names(models_before)
    except URLError as exc:
        record["models_before"] = {"unavailable": type(exc).__name__}
    record["ollama_ps_before"] = ollama_ps(args.ollama_url)
    record["resident_before"] = [m.get("name") for m in record["ollama_ps_before"].get("resident") or []]

    # Submit exactly once.
    job_id = f"qe-g1-{started.strftime('%Y%m%dT%H%M%SZ').lower()}-{uuid.uuid4().hex[:6]}"
    now = _iso(started)
    job = {"job_id": job_id, "application": "general_assist", "model_tier": "everyday",
           "input": {"files": [], "instruction": args.question,
                     "parameters": {"mode": "knowledge_qa", "model": args.model}},
           "created_at": now, "updated_at": now}
    record["request"] = job
    try:
        status, body = client.call("POST", "/jobs", job)
    except URLError as exc:
        record["submit_status"] = None
        return finish("FAIL", [f"POST /jobs did not answer ({type(exc).__name__}); not retried"], 1)
    record["submit_status"], record["submit_body"] = status, body
    if status != 202:
        return finish("FAIL", [f"POST /jobs answered {status}; not retried"], 1)
    record["job_id"] = (body or {}).get("job_id") or job_id
    job_id = record["job_id"]

    # Poll to a terminal status, sampling memory and residency on the way.
    deadline = time.monotonic() + args.timeout
    last_status, consecutive_errors, min_available, samples, last_ps = None, 0, None, 0, 0.0
    ps_during: list[dict] = []
    while True:
        try:
            status, body = client.call("GET", f"/jobs/{job_id}/status")
            consecutive_errors = 0
        except URLError as exc:
            consecutive_errors += 1
            if consecutive_errors >= 5:
                record["terminal_status"] = last_status
                return finish("FAIL", [f"/jobs/{{id}}/status unreachable five times running ({type(exc).__name__})"], 1)
            status, body = None, None
        if status == 200 and isinstance(body, dict):
            current = body.get("status")
            if current != last_status:
                record["status_timeline"].append({"at": _iso(_utc()), "status": current})
                last_status = current
        elif status is not None:
            record["status_timeline"].append({"at": _iso(_utc()), "http": status})
        sample = meminfo(args.meminfo)
        if sample and sample.get("MemAvailable") is not None:
            samples += 1
            available = sample["MemAvailable"]
            min_available = available if min_available is None else min(min_available, available)
        if args.ollama_url and time.monotonic() - last_ps >= 5.0:
            last_ps = time.monotonic()
            snapshot = ollama_ps(args.ollama_url)
            if not ps_during or snapshot != ps_during[-1]["ps"]:
                ps_during.append({"at": _iso(_utc()), "ps": snapshot})
        record["memory"]["during"] = {"samples": samples, "min_available": min_available}
        record["ollama_ps_during"] = ps_during
        if last_status in TERMINAL:
            break
        if time.monotonic() >= deadline:
            record["terminal_status"] = last_status
            return finish("FAIL", [f"no terminal status within {args.timeout:g} s (last: {last_status!r}); "
                                   "the job was left as found"], 1)
        time.sleep(args.poll_interval)
    record["terminal_status"] = last_status

    try:
        status, result = client.call("GET", f"/jobs/{job_id}/result")
    except URLError as exc:
        return finish("FAIL", [f"/jobs/{{id}}/result did not answer ({type(exc).__name__})"], 1)
    record["result_status"], record["result"] = status, result
    if status != 200 or not isinstance(result, dict):
        return finish("FAIL", [f"/jobs/{{id}}/result answered {status}"], 1)
    output = ((result.get("result") or {}).get("output")) or {}
    if isinstance(output, dict):
        record["answer"] = output.get("answer")
        record["sources"] = output.get("sources")
        record["citations"] = output.get("citations")
    record["provenance_summary"] = result.get("provenance_summary")
    ok, reasons = evaluate(result, args.expect, args.model)
    return finish("PASS" if ok else "FAIL", reasons, 0 if ok else 1)


if __name__ == "__main__":
    raise SystemExit(run(sys.argv[1:]))
