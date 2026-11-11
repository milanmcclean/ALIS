#!/usr/bin/env python3
"""Hardware gates G2–G5 on the installed compute node, one subcommand each.

  g2  Qwen3-VL reads one synthetic sheet through the installed application: a `document_read` job on an
      isolated orchestrator instance started from the installed tree, vision backend `qwen3vl`. Passes when
      the structured output carries the planted sheet number and revision, both read by vision.
  g3  Nemotron-Parse OCR of a synthetic PDF through the installed upload path: one `POST /uploads` on an
      isolated instance, vision backend `nemotron_parse`. Passes when the sheet is read by OCR, carries the
      planted sheet number, and the planted text reached the session's disposable collection.
  g4  The embedding seam: the configured embedder and the ingest path into a disposable Qdrant collection.
      Passes on 768-d vectors, an on-topic pair above rag_min_score and an off-topic pair below it, and a
      search that ranks the paraphrase first. The curated collection is read (count) and never written.
  g5  Nemotron 120B NVFP4 on vLLM, served once with the historical v0.20.0 recipe at the documented
      utilization, bound to loopback; one bounded completion; torn down. Refused unless nothing else is
      resident and the memory is free.

The isolated instance for g2 and g3 is the installed code with its own configuration: an in-memory queue,
a disposable Qdrant, scratch paths under --scratch, a throwaway service token. It never opens the
deployment's Redis, its Qdrant or its secrets file, and it never touches the running orchestrator.

Default: print the procedure, contact nothing, exit 0. Live run: ALIS_HW_ACCEPT=owner-confirmed. Every
live run writes a JSON and a Markdown record outside the tree, after whatever it started has been torn
down, so the record holds the teardown. Exit codes: 0 pass (or procedure only), 1 fail, 2 refused before
anything was started or sent.

Run from the installed tree with its own interpreter: `.venv/bin/python scripts/quality/hardware_gates.py`.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import platform
import re
import shutil
import signal
import socket
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Callable
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parent))
from hardware_gate_g1 import (Client, _iso, _loopback, _loose, _utc, meminfo, ollama_journal,  # noqa: E402
                              ollama_ps)

TERMINAL = {"completed", "needs_review", "failed"}
FORBIDDEN_COLLECTIONS = {"mcclean_kb", "alis_kb"}
PRODUCTION_PORT = 8200
DEFAULT_OLLAMA_URL = "http://127.0.0.1:11434"

G2_SHEET, G2_REVISION = "A101", "4"
G3_SHEET, G3_TEXT = "A201", "ROOF AREA 6,100 SF"
G4_PAIRS = [["Building Alpha main roof area is 6,100 SF.", "The Alpha residence roof is 6100 square feet."],
            ["Building Alpha main roof area is 6,100 SF.", "The electrical panel is LP-1 225A."]]
G4_DIM = 768
G5_IMAGE = "vllm/vllm-openai:v0.20.0"
G5_MODEL = "nvidia/NVIDIA-Nemotron-3-Super-120B-A12B-NVFP4"
G5_SERVED_NAME = "nvidia/nemotron-3-super"
G5_UTILIZATION = "0.75"
G5_QUESTION = "What is 17 multiplied by 23? Reply with the number only."
G5_EXPECT = "391"
G5_MIN_AVAILABLE_GIB = 100.0
# The container's own environment and serve arguments, as the historical `nemotron` container ran them
# (nemotron-serve/serve_nemotron.sh). Only the host port binding differs: loopback instead of all interfaces.
G5_ENV = ["HF_HUB_OFFLINE=1", "TRANSFORMERS_OFFLINE=1", "HF_HUB_DISABLE_XET=1", "VLLM_NVFP4_GEMM_BACKEND=marlin",
          "VLLM_ALLOW_LONG_MAX_MODEL_LEN=1", "VLLM_FLASHINFER_ALLREDUCE_BACKEND=trtllm", "VLLM_USE_FLASHINFER_MOE_FP4=0"]
G5_SERVE_ARGS = ["--model", G5_MODEL, "--served-model-name", G5_SERVED_NAME, "--host", "0.0.0.0", "--port", "8000",
                 "--async-scheduling", "--dtype", "auto", "--kv-cache-dtype", "fp8", "--tensor-parallel-size", "1",
                 "--pipeline-parallel-size", "1", "--data-parallel-size", "1", "--trust-remote-code",
                 "--gpu-memory-utilization", G5_UTILIZATION, "--enable-chunked-prefill", "--max-num-seqs", "4",
                 "--max-model-len", "131072", "--moe-backend", "marlin", "--mamba_ssm_cache_dtype", "float16",
                 "--quantization", "fp4",
                 "--speculative_config", '{"method":"mtp","num_speculative_tokens":3,"moe_backend":"triton"}',
                 "--reasoning-parser-plugin", "/app/super_v3_reasoning_parser.py", "--reasoning-parser", "super_v3",
                 "--enable-auto-tool-choice", "--tool-call-parser", "qwen3_coder"]
G5_LOG_MARKERS = ("Loading weights took", "Model loading took", "GPU KV cache size", "Maximum concurrency",
                  "Available KV cache memory", "init engine", "Application startup complete", "Uvicorn running",
                  "ERROR", "Error", "out of memory", "NV_ERR", "Traceback", "Memory profiling", "Starting vLLM",
                  "Capturing CUDA", "Graph capturing finished", "model weights take")

PROCEDURES = {
    "G2": {
        "title": "Qwen3-VL reads one synthetic sheet through the installed application",
        "path": "isolated orchestrator from the installed tree (memory queue, disposable Qdrant, scratch paths, "
                "vision_backend=qwen3vl); POST /jobs application=document_read, model_tier=vision, on a rasterized "
                f"single-sheet PDF whose title block says sheet {G2_SHEET}, revision {G2_REVISION}",
        "pass": "terminal status completed or needs_review (a vision-read page flags review by design); "
                "title_block.sheet_number and revision_id present with provenance.method vision, values as planted",
        "fail": "failed; a missing or different value; no terminal status in time",
        "model": "qwen3-vl:32b-instruct-q8_0 on the deployment's Ollama",
        "side_effects": "the vision model may stay resident until Ollama's keep-alive expires; nothing in the "
                        "deployment's queue, index or uploads",
    },
    "G3": {
        "title": "Nemotron-Parse OCR of a synthetic PDF through the installed upload path",
        "path": "isolated orchestrator as for G2 with vision_backend=nemotron_parse; one POST /uploads of a "
                f"rasterized single-sheet PDF whose title block says sheet {G3_SHEET} and whose body says "
                f"{G3_TEXT!r}; the OCR guard requires nothing to answer on the heavy endpoint",
        "pass": "the upload reaches a terminal status (needs_review by design for an OCR-read sheet); the sheet "
                "row reads method ocr with text; sheet_number as planted; the planted text is in the session's "
                "disposable collection",
        "fail": "deferred, unread or failed sheet; a missing or different sheet number; text not indexed",
        "model": "the deployment's Parse service on its loopback port",
        "side_effects": "none outside the scratch directory and the disposable Qdrant",
    },
    "G4": {
        "title": "The embedding seam and the ingest path into a disposable collection",
        "path": "the installed tree's embedder (embedding_backend, embedding_endpoint, embedding_model) on the "
                "documented sentence pairs; ingest_documents into a disposable Qdrant collection; one search",
        "pass": f"every vector is {G4_DIM}-d; on-topic cosine above rag_min_score; off-topic below it; the search "
                "for the first sentence ranks its paraphrase above the off-topic sentence; the curated "
                "collection's count is unchanged",
        "fail": "any other outcome",
        "model": "nomic-embed-text:latest on the deployment's Ollama",
        "side_effects": "the embedding model resident until keep-alive expires; the disposable collection is "
                        "deleted at the end",
    },
    "G5": {
        "title": "Nemotron 120B NVFP4 served once on vLLM with the historical recipe",
        "path": f"docker run {G5_IMAGE} with the historical environment and serve arguments at "
                f"--gpu-memory-utilization {G5_UTILIZATION}, the host port bound to loopback only; wait for "
                f"GET /v1/models; one POST /v1/chat/completions ({G5_QUESTION!r}); docker stop and rm",
        "pass": f"the server lists {G5_SERVED_NAME}; the completion answers 200 with completion tokens and the "
                f"expected number {G5_EXPECT}; the container is gone and the port closed afterwards",
        "refused": f"the port already listening; any Ollama model resident; MemAvailable under "
                   f"{G5_MIN_AVAILABLE_GIB:g} GiB; the image, the weights snapshot or the parser plugin missing",
        "side_effects": "none after teardown; the weights load from the local cache only",
    },
}

Outcome = tuple[str, list[str], int]


# ---------------------------------------------------------------------------------------------- helpers
def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _listening(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=1.0):
            return True
    except OSError:
        return False


def _get_json(url: str, timeout: float = 5.0) -> tuple[int | None, Any]:
    try:
        with urlopen(Request(url, method="GET"), timeout=timeout) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8", "replace") or "null")
    except HTTPError as exc:
        return exc.code, None
    except (URLError, OSError, json.JSONDecodeError):
        return None, None


def _post_json(url: str, body: dict, timeout: float) -> tuple[int | None, Any]:
    data = json.dumps(body).encode()
    req = Request(url, data=data, method="POST", headers={"Content-Type": "application/json"})
    try:
        with urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            status = resp.status
    except HTTPError as exc:
        raw, status = exc.read(), exc.code
    except (URLError, OSError) as exc:
        return None, {"error": type(exc).__name__}
    try:
        return status, json.loads(raw.decode("utf-8", "replace") or "null")
    except json.JSONDecodeError:
        return status, {"raw": raw.decode("utf-8", "replace")[:2000]}


def cosine(a: list, b: list) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


def _qdrant_collections(url: str) -> list[str] | None:
    status, body = _get_json(url.rstrip("/") + "/collections")
    if status != 200 or not isinstance(body, dict):
        return None
    return sorted(c.get("name") for c in (body.get("result") or {}).get("collections") or [])


def _qdrant_count(url: str, collection: str) -> int | None:
    status, body = _get_json(f"{url.rstrip('/')}/collections/{collection}")
    if status != 200 or not isinstance(body, dict):
        return None
    return (body.get("result") or {}).get("points_count")


def _endpoint_key(url: str) -> tuple[str | None, int | None]:
    try:
        parsed = urlparse(url)
    except ValueError:
        return None, None
    host = "127.0.0.1" if parsed.hostname in {"localhost", "127.0.0.1", "::1"} else parsed.hostname
    return host, parsed.port


def _same_endpoint(a: str, b: str) -> bool:
    return _endpoint_key(a) == _endpoint_key(b) and _endpoint_key(a) != (None, None)


def _compact(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (text or "").lower())


def read_deployment_config(tree: Path) -> dict:
    """The installed tree's configuration as the service reads it: the Spark file plus its deploy overlay."""
    import yaml
    cfg = yaml.safe_load((tree / "config" / "config.spark.yaml").read_text(encoding="utf-8")) or {}
    overlay = tree / "config" / "deploy.yaml"
    if overlay.exists():
        cfg.update(yaml.safe_load(overlay.read_text(encoding="utf-8")) or {})
    return cfg


def isolated_config(base: dict, scratch: Path, *, vector_store_url: str, collection: str, vision_backend: str) -> dict:
    """The installed configuration with every store and path pointed at disposable places."""
    cfg = json.loads(json.dumps(base))
    scratch = Path(scratch)
    cfg.update({
        "queue_backend": "memory", "queue_url": "redis://127.0.0.1:1/",
        "queue_runner_enabled": False,
        "vector_store_backend": "qdrant", "vector_store_url": vector_store_url,
        "vector_store_collection": collection,
        "vision_backend": vision_backend,
        "source_root": str(scratch / "source"),
        "paths": {"incoming": str(scratch / "incoming"), "processed": str(scratch / "processed"),
                  "seed_staging": str(scratch / "seed_staging"), "knowledge_base": str(scratch / "knowledge_base"),
                  "logs": str(scratch / "logs"), "uploads": str(scratch / "uploads")},
        "renders_dir": str(scratch / "renders"),
        "secrets_path": str(scratch / "secrets.env"),
        "checklists_dir": "", "agent_modules": [],
        "image_refinement_enabled": False,
    })
    cfg.setdefault("airlock", {})["enabled"] = False
    cfg.setdefault("search_airlock", {})["enabled"] = False
    return cfg


def refuse_isolation(cfg: dict, deployment: dict, qdrant_url: str) -> list[str]:
    """Why the isolated configuration would touch the deployment's stores. Empty means it would not."""
    reasons = []
    if not _loopback(qdrant_url):
        reasons.append("the disposable Qdrant URL is not loopback")
    if deployment.get("vector_store_url") and _same_endpoint(qdrant_url, deployment["vector_store_url"]):
        reasons.append("the disposable Qdrant URL is the deployment's vector_store_url")
    if cfg.get("queue_backend") != "memory":
        reasons.append("the isolated queue is not the in-memory queue")
    if cfg.get("vector_store_collection") in FORBIDDEN_COLLECTIONS:
        reasons.append("the isolated collection name is a curated collection name")
    if deployment.get("vector_store_collection") and cfg.get("vector_store_collection") == deployment["vector_store_collection"]:
        reasons.append("the isolated collection name is the deployment's collection name")
    if deployment.get("secrets_path") and os.path.expanduser(str(cfg.get("secrets_path"))) == os.path.expanduser(
            str(deployment["secrets_path"])):
        reasons.append("the isolated secrets_path is the deployment's secrets file")
    if deployment.get("source_root") and str(cfg.get("source_root")) == str(deployment["source_root"]):
        reasons.append("the isolated source_root is the deployment's source root")
    return reasons


def refuse_disposable_qdrant(url: str) -> list[str]:
    collections = _qdrant_collections(url)
    if collections is None:
        return ["the disposable Qdrant did not answer GET /collections"]
    held = sorted(set(collections) & FORBIDDEN_COLLECTIONS)
    if held:
        return ["the Qdrant at that URL holds a curated collection, so it is not disposable: " + ", ".join(held)]
    return []


def make_sheet_pdf(path: Path, *, sheet: str, title: str, revision: str | None, body_lines: list[str]) -> str:
    """A single rasterized sheet: a title block in the bottom-right corner, the body in the middle, no text
    layer at all. The extractor can only read it through the vision backend. Returns its sha256."""
    import fitz
    width, height = 1224, 792
    src = fitz.open()
    page = src.new_page(width=width, height=height)
    page.draw_rect(fitz.Rect(16, 16, width - 16, height - 16), width=2)
    page.insert_text((60, 74), "SAMPLE PROJECT 2026", fontsize=34)
    page.insert_text((60, 112), "100 EXAMPLE LANE, SAMPLEVILLE", fontsize=22)
    page.insert_text((60, 142), "EXAMPLE STUDIO", fontsize=22)
    for i, line in enumerate(body_lines):
        page.insert_text((60, 230 + i * 70), line, fontsize=40)
    box = fitz.Rect(width - 560, height - 260, width - 16, height - 16)
    page.draw_rect(box, width=2)
    page.insert_text((box.x0 + 16, box.y0 + 46), f"SHEET TITLE: {title}", fontsize=28)
    page.insert_text((box.x0 + 16, box.y0 + 110), f"SHEET NO. {sheet}", fontsize=48)
    if revision is not None:
        page.insert_text((box.x0 + 16, box.y0 + 166), f"REVISION {revision}", fontsize=40)
    page.insert_text((box.x0 + 16, box.y0 + 214), "DATE 2026-01-15", fontsize=24)
    pix = page.get_pixmap(dpi=150)
    src.close()
    doc = fitz.open()
    out = doc.new_page(width=width, height=height)
    out.insert_image(out.rect, pixmap=pix)
    path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(path, deflate=True)
    doc.close()
    return hashlib.sha256(path.read_bytes()).hexdigest()


class Instance:
    """An isolated orchestrator process started from the installed tree, or an address the caller supplies."""

    def __init__(self, url: str, token: str, process: subprocess.Popen | None = None, log_path: Path | None = None,
                 log_handle=None):
        self.url, self.token, self.process, self.log_path = url, token, process, log_path
        self._log_handle = log_handle

    @classmethod
    def start(cls, tree: Path, python: str, config_path: Path, port: int, token: str, log_path: Path,
              env: dict) -> "Instance":
        child = {k: v for k, v in env.items() if k.upper() not in {
            "ALIS_QUEUE_URL", "MCCLEAN_QUEUE_URL", "REDIS_URL", "REDIS_URI", "ALIS_QDRANT_URL", "MCCLEAN_QDRANT_URL",
            "QDRANT_URL", "ALIS_ORCH_URL", "MCCLEAN_ORCH_URL", "ALIS_CONFIG", "MCCLEAN_CONFIG", "ALIS_DEBUG"}}
        child.update({"ALIS_CONFIG_PATH": str(config_path), "ALIS_IGNORE_DEPLOY_OVERLAY": "1",
                      "PYTHONPATH": str(tree), "ALIS_ORCH_TOKEN": token, "ALIS_QE": "1",
                      "PYTHONDONTWRITEBYTECODE": "1"})
        log_path.parent.mkdir(parents=True, exist_ok=True)
        handle = open(log_path, "ab")
        process = subprocess.Popen([python, "-m", "uvicorn", "app.server.main:app", "--host", "127.0.0.1",
                                    "--port", str(port), "--log-level", "info"],
                                   cwd=str(tree), env=child, stdout=handle, stderr=subprocess.STDOUT,
                                   start_new_session=True)
        return cls(f"http://127.0.0.1:{port}", token, process, log_path, handle)

    def wait_ready(self, timeout_s: float) -> tuple[bool, dict]:
        client = Client(self.url, self.token, timeout_s=5.0)
        deadline = time.monotonic() + timeout_s
        last: dict = {}
        while time.monotonic() < deadline:
            if self.process is not None and self.process.poll() is not None:
                return False, {"exited": self.process.returncode}
            try:
                status, body = client.call("GET", "/health")
                last = {"status": status, "body": body}
                if status == 200:
                    return True, last
            except URLError:
                pass
            time.sleep(1.0)
        return False, last or {"timeout": timeout_s}

    def stop(self) -> dict:
        if self.process is None:
            return {"owned": False}
        if self.process.poll() is None:
            try:
                os.killpg(self.process.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                self.process.wait(timeout=20)
            except subprocess.TimeoutExpired:
                os.killpg(self.process.pid, signal.SIGKILL)
                self.process.wait(timeout=10)
        if self._log_handle is not None:
            self._log_handle.close()
            self._log_handle = None
        return {"owned": True, "returncode": self.process.returncode}

    def log_tail(self, lines: int = 80) -> list[str]:
        if not self.log_path or not self.log_path.exists():
            return []
        text = self.log_path.read_text(encoding="utf-8", errors="replace").splitlines()
        return [line.replace(self.token, "[REDACTED]") for line in text[-lines:]]


def _redact(text: str, secrets: list[str | None]) -> str:
    for secret in secrets:
        if secret:
            text = text.replace(secret, "[REDACTED]")
    return text


def write_evidence(directory: Path, gate: str, record: dict, secrets: list[str | None]) -> tuple[Path, Path]:
    directory.mkdir(parents=True, exist_ok=True)
    stamp = record["started_utc"].replace(":", "").replace("-", "")
    stem = f"{gate}-{stamp}-{record.get('run_id') or 'not-started'}"
    json_path, md_path = directory / f"{stem}.json", directory / f"{stem}.md"
    json_path.write_text(_redact(json.dumps(record, indent=2, sort_keys=True, default=str), secrets) + "\n",
                         encoding="utf-8")
    md_path.write_text(_redact(render_markdown(gate, record), secrets), encoding="utf-8")
    return json_path, md_path


def render_markdown(gate: str, r: dict) -> str:
    mem = r.get("memory") or {}
    before, after, during = mem.get("before") or {}, mem.get("after") or {}, mem.get("during") or {}
    decision = r.get("decision") or "NOT RUN"
    lines = [f"# {gate} — {PROCEDURES[gate]['title']} — {decision}", "",
             f"- Started (UTC): {r.get('started_utc')}; finished: {r.get('finished_utc')}; elapsed {r.get('elapsed_s')} s",
             f"- Installed release: {r.get('release') or 'not recorded'}",
             f"- Node: {r.get('platform')}",
             f"- Path: {PROCEDURES[gate]['path']}",
             f"- Memory (GiB): total {before.get('MemTotal')}; available before {before.get('MemAvailable')}, "
             f"minimum during {during.get('min_available')}, after {after.get('MemAvailable')}; samples {during.get('samples', 0)}",
             f"- Resident before: {r.get('resident_before')}; after: {r.get('resident_after')}", "",
             "## Decision", "", f"**{decision}**" + (": " + "; ".join(r.get("reasons") or []) if r.get("reasons") else "."), "",
             "## Observed", "", "```", json.dumps(r.get("observed") or {}, indent=2, sort_keys=True, default=str)[:6000], "```", "",
             "## Limitations", "",
             "- Memory comes from /proc/meminfo sampled once per poll; the true peak may fall between samples. "
             "nvidia-smi reports nothing usable on the GB10's unified memory.",
             "- One run. Nothing is retried. Whatever the gate started, it stops; nothing it found running is touched.",
             "- Evidence holds what the services returned; no service token is ever written.", ""]
    return "\n".join(lines)


class Run:
    """Shared bookkeeping for one live gate: timing, memory, residency, the record, the exit."""

    def __init__(self, gate: str, args: argparse.Namespace, secrets: list[str | None]):
        self.gate, self.args, self.secrets = gate, args, secrets
        self.started = _utc()
        release = (args.release or "").strip()
        if not release and getattr(args, "deployed_from", ""):
            try:
                release = Path(args.deployed_from).read_text(encoding="utf-8").strip().splitlines()[0]
            except (OSError, IndexError):
                release = ""
        self.record: dict[str, Any] = {
            "gate": gate, "title": PROCEDURES[gate]["title"], "started_utc": _iso(self.started),
            "release": release or None, "platform": f"{platform.system()} {platform.release()} {platform.machine()}",
            "run_id": f"qe-{gate.lower()}-{self.started.strftime('%Y%m%dT%H%M%SZ').lower()}-{uuid.uuid4().hex[:6]}",
            "memory": {"before": meminfo(args.meminfo), "during": {"samples": 0, "min_available": None}, "after": None},
            "ollama_ps_before": ollama_ps(args.ollama_url), "observed": {}, "decision": None, "reasons": [],
        }
        self.record["resident_before"] = [m.get("name") for m in self.record["ollama_ps_before"].get("resident") or []]
        self._samples, self._min_available = 0, None

    def sample(self) -> None:
        current = meminfo(self.args.meminfo)
        if current and current.get("MemAvailable") is not None:
            self._samples += 1
            value = current["MemAvailable"]
            self._min_available = value if self._min_available is None else min(self._min_available, value)
            self.record["memory"]["during"] = {"samples": self._samples, "min_available": self._min_available}

    def finish(self, outcome: Outcome) -> int:
        decision, reasons, exit_code = outcome
        finished = _utc()
        r = self.record
        r["finished_utc"] = _iso(finished)
        r["elapsed_s"] = round((finished - self.started).total_seconds(), 1)
        r["memory"]["after"] = meminfo(self.args.meminfo)
        r["ollama_ps_after"] = ollama_ps(self.args.ollama_url)
        r["resident_after"] = [m.get("name") for m in r["ollama_ps_after"].get("resident") or []]
        if not self.args.no_journal:
            r["ollama_journal"] = ollama_journal(self.started, finished)
        r["decision"], r["reasons"] = decision, reasons
        json_path, md_path = write_evidence(Path(os.path.expanduser(self.args.evidence_dir)), self.gate, r, self.secrets)
        print(f"evidence: {json_path}")
        print(f"evidence: {md_path}")
        for reason in reasons:
            print(f"  reason: {reason}")
        print(f"[{'PASS' if exit_code == 0 else 'FAIL'}] {self.gate} {decision}: run {r['run_id']}, {r['elapsed_s']} s")
        return exit_code


def _guarded(body: Callable[[], Outcome], teardown: Callable[[], None]) -> Outcome:
    """Run the gate's body, then the teardown whatever happened, and return the outcome. An exception in the
    body is a failed gate with the error named; the teardown still runs."""
    try:
        return body()
    except Exception as exc:  # noqa: BLE001 — a crashed gate is a failed gate, recorded, never hidden
        return "FAIL", [f"{type(exc).__name__}: {str(exc)[:300]}"], 1
    finally:
        teardown()


def _refused(gate: str, reasons: list[str], what: str) -> int:
    for reason in reasons:
        print(f"[REFUSED] {reason}")
    print(f"[FAIL] {gate} not run: refused before {what}")
    return 2


def _poll_job(client: Client, job_id: str, run: Run, timeout_s: float, interval_s: float) -> tuple[str | None, list]:
    """Poll one job to a terminal status, sampling memory on the way. Never cancels."""
    deadline = time.monotonic() + timeout_s
    last, errors, timeline = None, 0, []
    while True:
        try:
            status, body = client.call("GET", f"/jobs/{job_id}/status")
            errors = 0
        except URLError as exc:
            errors += 1
            status, body = None, {"error": type(exc).__name__}
            run.record["observed"]["poll_errors"] = run.record["observed"].get("poll_errors", 0) + 1
            if errors >= 5:
                timeline.append({"at": _iso(_utc()), "unreachable": type(exc).__name__})
                return last, timeline
        if status == 200 and isinstance(body, dict):
            current = body.get("status")
            if current != last:
                timeline.append({"at": _iso(_utc()), "status": current, "stage": (body.get("progress") or {}).get("stage")})
                last = current
            run.record["observed"]["last_status_body"] = body
        run.sample()
        if last in TERMINAL or time.monotonic() >= deadline:
            return last, timeline
        time.sleep(interval_s)


def _fetch_result(client: Client, job_id: str, run: Run) -> tuple[dict | None, Outcome | None]:
    try:
        status, result = client.call("GET", f"/jobs/{job_id}/result")
    except URLError as exc:
        return None, ("FAIL", [f"/jobs/{{id}}/result did not answer ({type(exc).__name__})"], 1)
    run.record["result_status"] = status
    if status != 200 or not isinstance(result, dict):
        return None, ("FAIL", [f"/jobs/{{id}}/result answered {status}"], 1)
    run.record["result"] = result
    return result, None


# ---------------------------------------------------------------------------------------------- G2 / G3 shared
def _isolated_instance(gate: str, args: argparse.Namespace, run: Run, env: dict, vision_backend: str,
                       collection: str) -> tuple[Instance | None, Path, list[str]]:
    """Start (or adopt) the isolated instance. Returns (instance, scratch, refusals)."""
    scratch = Path(os.path.expanduser(args.scratch)) / run.record["run_id"]
    if args.url:
        if not args.instance_is_isolated:
            return None, scratch, ["--url names an instance this runner did not start; pass --instance-is-isolated "
                                   "only for an instance known to use disposable stores"]
        if not _loopback(args.url):
            return None, scratch, ["--url is not loopback"]
        if urlparse(args.url).port == PRODUCTION_PORT:
            return None, scratch, [f"--url is the deployment's port {PRODUCTION_PORT}; {gate} never runs on the "
                                   "production orchestrator"]
        token = (env.get("ALIS_QE_INSTANCE_TOKEN") or "").strip()
        if len(token) < 32:
            return None, scratch, ["no ALIS_QE_INSTANCE_TOKEN for the supplied instance"]
        scratch.mkdir(parents=True, exist_ok=True)
        run.record["instance"] = {"url": args.url, "started_here": False}
        run.secrets.append(token)
        return Instance(args.url, token), scratch, []
    tree = Path(os.path.expanduser(args.tree)).resolve()
    python = args.python or str(tree / ".venv" / "bin" / "python")
    reasons = []
    if not (tree / "app" / "server" / "main.py").is_file():
        reasons.append(f"--tree {tree} is not an orchestrator tree")
    if not Path(python).is_file():
        reasons.append(f"interpreter missing: {python}")
    if not args.qdrant_url:
        reasons.append("no --qdrant-url for the disposable vector store")
    if reasons:
        return None, scratch, reasons
    deployment = read_deployment_config(tree)
    cfg = isolated_config(deployment, scratch, vector_store_url=args.qdrant_url, collection=collection,
                          vision_backend=vision_backend)
    reasons = refuse_isolation(cfg, deployment, args.qdrant_url) + refuse_disposable_qdrant(args.qdrant_url)
    if reasons:
        return None, scratch, reasons
    import yaml
    scratch.mkdir(parents=True, exist_ok=True)
    for key in ("source", "incoming", "processed", "seed_staging", "knowledge_base", "logs", "uploads", "renders"):
        (scratch / key).mkdir(exist_ok=True)
    config_path = scratch / "config.isolated.yaml"
    config_path.write_text(yaml.safe_dump(cfg, sort_keys=False), encoding="utf-8")
    token = uuid.uuid4().hex + uuid.uuid4().hex[:11]
    (scratch / "secrets.env").write_text(f"ALIS_ORCH_TOKEN={token}\n", encoding="utf-8")
    os.chmod(scratch / "secrets.env", 0o600)
    port = args.port or _free_port()
    run.record["instance"] = {"url": f"http://127.0.0.1:{port}", "started_here": True, "tree": str(tree),
                              "python": python, "config": config_path.name, "scratch": str(scratch),
                              "qdrant_url": args.qdrant_url, "collection": collection, "vision_backend": vision_backend,
                              "deployment_vector_store_url": deployment.get("vector_store_url"),
                              "deployment_collection": deployment.get("vector_store_collection"),
                              "render_long_edge_px": cfg.get("vision_render_long_edge_px")}
    run.secrets.append(token)
    instance = Instance.start(tree, python, config_path, port, token, scratch / "instance.log", env)
    return instance, scratch, []


def _teardown(instance: Instance | None, run: Run, scratch: Path, keep: bool) -> None:
    if instance is None:
        return
    run.record["instance_stop"] = instance.stop()
    run.record["instance_log_tail"] = instance.log_tail()
    if instance.process is not None:
        run.record["instance"]["listening_after"] = _listening("127.0.0.1", urlparse(instance.url).port)
        if not keep and scratch.exists():
            shutil.rmtree(scratch, ignore_errors=True)
            run.record["scratch_removed"] = True


def _instance_ready(instance: Instance, run: Run, timeout_s: float) -> Outcome | None:
    if instance.process is None:
        return None
    ready, health = instance.wait_ready(timeout_s)
    run.record["health_before"] = health
    if ready:
        return None
    return "FAIL", ["the isolated instance did not answer /health in time"], 1


# ---------------------------------------------------------------------------------------------- G2
def evaluate_g2(result: dict, sheet: str, revision: str) -> tuple[bool, list[str]]:
    reasons: list[str] = []
    status = result.get("status")
    if status not in {"completed", "needs_review"}:
        failure = result.get("failure") or {}
        detail = f" ({failure.get('code')}: {failure.get('message')})" if failure else ""
        reasons.append(f"terminal status {status!r}{detail}")
    output = ((result.get("result") or {}).get("output")) or {}
    sheets = output.get("sheets") if isinstance(output, dict) else None
    if not sheets:
        reasons.append("no sheets in the document set")
        return False, reasons
    first = sheets[0] or {}
    tb = first.get("title_block") or {}

    def field(name: str) -> tuple[str | None, str | None]:
        # A ProvenancedValue serializes as {"value": ..., "provenance": {"method": ..., ...}}.
        value = tb.get(name) or {}
        if not isinstance(value, dict):
            return None, None
        provenance = value.get("provenance") if isinstance(value.get("provenance"), dict) else {}
        return value.get("value"), provenance.get("method")

    got_sheet, sheet_method = field("sheet_number")
    got_rev, rev_method = field("revision_id")
    if got_sheet is None:
        reasons.append("sheet_number absent from the title block")
    elif _compact(got_sheet) != _compact(sheet):
        reasons.append(f"sheet_number {got_sheet!r}, expected {sheet!r}")
    elif sheet_method != "vision":
        reasons.append(f"sheet_number method {sheet_method!r}, not vision")
    if got_rev is None:
        reasons.append("revision_id absent from the title block")
    elif re.sub(r"\D", "", got_rev) != revision:
        reasons.append(f"revision_id {got_rev!r}, expected {revision!r}")
    elif rev_method != "vision":
        reasons.append(f"revision_id method {rev_method!r}, not vision")
    summary = output.get("extraction_summary") or {}
    if summary.get("sheets_via_vision", 0) < 1:
        reasons.append("the extraction summary records no sheet read via vision")
    return (not reasons), reasons


def run_g2(args: argparse.Namespace, env: dict) -> int:
    run = Run("G2", args, [])
    collection = f"alis_qe_g2_{uuid.uuid4().hex[:8]}"
    instance, scratch, refusals = _isolated_instance("G2", args, run, env, "qwen3vl", collection)
    if refusals:
        return _refused("G2", refusals, "anything was started")

    def body() -> Outcome:
        not_ready = _instance_ready(instance, run, args.ready_timeout)
        if not_ready:
            return not_ready
        pdf = scratch / "source" / "plan-sheet-sample.pdf"
        sha = make_sheet_pdf(pdf, sheet=G2_SHEET, title="ROOF PLAN", revision=G2_REVISION,
                             body_lines=["ROOF PLAN", "SCALE 1/8 IN = 1 FT", "ROOF AREA 6,100 SF"])
        run.record["observed"]["document"] = {"name": pdf.name, "sha256": sha, "sheet": G2_SHEET, "revision": G2_REVISION}
        client = Client(instance.url, instance.token, timeout_s=15.0)
        now = _iso(_utc())
        job = {"job_id": run.record["run_id"], "application": "document_read", "model_tier": "vision",
               "input": {"files": [str(pdf)], "instruction": "", "parameters": {}}, "created_at": now, "updated_at": now}
        run.record["request"] = {**job, "input": {**job["input"], "files": [pdf.name]}}
        try:
            status, submitted = client.call("POST", "/jobs", job)
        except URLError as exc:
            return "FAIL", [f"POST /jobs did not answer ({type(exc).__name__}); not retried"], 1
        run.record["submit_status"], run.record["submit_body"] = status, submitted
        if status != 202:
            return "FAIL", [f"POST /jobs answered {status}; not retried"], 1
        last, timeline = _poll_job(client, run.record["run_id"], run, args.timeout, args.poll_interval)
        run.record["status_timeline"], run.record["terminal_status"] = timeline, last
        if last not in TERMINAL:
            return "FAIL", [f"no terminal status within {args.timeout:g} s (last: {last!r})"], 1
        result, failed = _fetch_result(client, run.record["run_id"], run)
        if failed:
            return failed
        output = ((result.get("result") or {}).get("output")) or {}
        first = ((output.get("sheets") or [{}])[0]) if isinstance(output, dict) else {}
        run.record["observed"].update({"terminal_status": last, "provenance_summary": result.get("provenance_summary"),
                                       "title_block": first.get("title_block"), "spaces": first.get("spaces"),
                                       "extraction_summary": output.get("extraction_summary") if isinstance(output, dict) else None,
                                       "calls": client.calls})
        ok, reasons = evaluate_g2(result, G2_SHEET, G2_REVISION)
        return ("PASS" if ok else "FAIL"), reasons, (0 if ok else 1)

    return run.finish(_guarded(body, lambda: _teardown(instance, run, scratch, args.keep_scratch)))


# ---------------------------------------------------------------------------------------------- G3
def evaluate_g3(result: dict, payload_texts: list[str] | None, sheet: str, text: str) -> tuple[bool, list[str]]:
    reasons: list[str] = []
    status = result.get("status")
    # An OCR-read upload is flagged for a person by design, so needs_review is its normal terminal status.
    if status not in {"completed", "needs_review"}:
        failure = result.get("failure") or {}
        detail = f" ({failure.get('code')}: {failure.get('message')})" if failure else ""
        reasons.append(f"terminal status {status!r}{detail}")
    output = ((result.get("result") or {}).get("output")) or {}
    rows = output.get("sheets") if isinstance(output, dict) else None
    if not rows:
        reasons.append("no sheet rows in the upload result")
        return False, reasons
    row = rows[0] or {}
    if row.get("method") != "ocr":
        reasons.append(f"sheet method {row.get('method')!r}, not ocr")
    if row.get("state") != "indexed":
        reasons.append(f"sheet state {row.get('state')!r}: {row.get('note')}")
    if not (row.get("chars") or 0):
        reasons.append("no characters were read")
    got = row.get("sheet_number")
    if _loose(str(got)) != _loose(sheet):
        reasons.append(f"sheet_number {got!r}, expected {sheet!r}")
    if payload_texts is None:
        reasons.append("the session collection could not be read")
    elif not any(_loose(text) in _loose(t) for t in payload_texts):
        reasons.append(f"the planted text {text!r} is not in the session collection ({len(payload_texts)} points)")
    return (not reasons), reasons


def _collection_texts(url: str, collection: str) -> list[str] | None:
    """Every point's text in a collection, read-only, through Qdrant's scroll API."""
    texts: list[str] = []
    offset = None
    for _ in range(100):
        status, body = _post_json(f"{url.rstrip('/')}/collections/{collection}/points/scroll",
                                  {"limit": 200, "with_payload": True, "with_vector": False,
                                   **({"offset": offset} if offset is not None else {})}, timeout=10)
        if status != 200 or not isinstance(body, dict):
            return None
        result = body.get("result") or {}
        texts += [str((p.get("payload") or {}).get("text") or "") for p in result.get("points") or []]
        offset = result.get("next_page_offset")
        if offset is None:
            return texts
    return texts


def run_g3(args: argparse.Namespace, env: dict) -> int:
    guard = args.heavy_endpoint
    if guard and _listening(urlparse(guard).hostname or "127.0.0.1", urlparse(guard).port or 8000):
        return _refused("G3", [f"something answers on the heavy endpoint {guard}; the OCR guard would defer the read"],
                        "anything was started")
    run = Run("G3", args, [])
    collection = f"alis_qe_g3_{uuid.uuid4().hex[:8]}"
    instance, scratch, refusals = _isolated_instance("G3", args, run, env, "nemotron_parse", collection)
    if refusals:
        return _refused("G3", refusals, "anything was started")
    qdrant_url = args.qdrant_url or env.get("ALIS_QE_INSTANCE_QDRANT_URL", "")

    def body() -> Outcome:
        not_ready = _instance_ready(instance, run, args.ready_timeout)
        if not_ready:
            return not_ready
        pdf = scratch / "scanned-roof-exhibit.pdf"
        sha = make_sheet_pdf(pdf, sheet=G3_SHEET, title="ROOF PLAN", revision=None,
                             body_lines=["ROOF PLAN", G3_TEXT, "SKYLIGHT CURB DETAIL 3", "FLASHING WRAPS 6 INCHES UP THE CURB"])
        session_id = f"qe-g3-{uuid.uuid4().hex[:8]}"
        run.record["observed"]["document"] = {"name": pdf.name, "sha256": sha, "sheet": G3_SHEET, "text": G3_TEXT,
                                              "session_id": session_id}
        data = pdf.read_bytes()
        req = Request(f"{instance.url}/uploads?session_id={session_id}&filename={pdf.name}", data=data, method="POST",
                      headers={"Authorization": f"Bearer {instance.token}", "Content-Type": "application/pdf",
                               "X-Upload-SHA256": sha})
        started = time.monotonic()
        try:
            with urlopen(req, timeout=60) as resp:
                status, raw = resp.status, resp.read()
        except HTTPError as exc:
            status, raw = exc.code, exc.read()
        except URLError as exc:
            return "FAIL", [f"POST /uploads did not answer ({type(exc).__name__}); not retried"], 1
        try:
            submitted = json.loads(raw.decode("utf-8", "replace") or "null")
        except json.JSONDecodeError:
            submitted = {"raw": raw.decode("utf-8", "replace")[:1000]}
        client = Client(instance.url, instance.token, timeout_s=15.0)
        client.calls.append({"at": _iso(_utc()), "method": "POST", "path": "/uploads", "status": status,
                             "ms": round((time.monotonic() - started) * 1000, 1)})
        run.record["submit_status"], run.record["submit_body"] = status, submitted
        if status != 202 or not isinstance(submitted, dict) or not submitted.get("job_id"):
            return "FAIL", [f"POST /uploads answered {status}; not retried"], 1
        job_id = submitted["job_id"]
        session_collection = submitted.get("collection")
        if session_collection in FORBIDDEN_COLLECTIONS:
            return "FAIL", [f"the upload was bound for {session_collection!r}; stopped"], 1
        last, timeline = _poll_job(client, job_id, run, args.timeout, args.poll_interval)
        run.record["status_timeline"], run.record["terminal_status"], run.record["job_id"] = timeline, last, job_id
        if last not in TERMINAL:
            return "FAIL", [f"no terminal status within {args.timeout:g} s (last: {last!r})"], 1
        result, failed = _fetch_result(client, job_id, run)
        if failed:
            return failed
        output = ((result.get("result") or {}).get("output")) or {}
        payload_texts = _collection_texts(qdrant_url, session_collection) if session_collection and qdrant_url else None
        rows = output.get("sheets") if isinstance(output, dict) else None
        run.record["observed"].update({"terminal_status": last, "summary": output.get("summary") if isinstance(output, dict) else None,
                                       "provenance_summary": result.get("provenance_summary"),
                                       "sheet_rows": rows, "session_collection": session_collection,
                                       "collection_points": None if payload_texts is None else len(payload_texts),
                                       "collection_text_excerpt": [t[:300] for t in (payload_texts or [])][:5],
                                       "calls": client.calls})
        ok, reasons = evaluate_g3(result, payload_texts, G3_SHEET, G3_TEXT)
        return ("PASS" if ok else "FAIL"), reasons, (0 if ok else 1)

    return run.finish(_guarded(body, lambda: _teardown(instance, run, scratch, args.keep_scratch)))


# ---------------------------------------------------------------------------------------------- G4
def evaluate_g4(vectors: list[list[float]], dim: int, min_score: float, hits: list[dict],
                curated_before: int | None, curated_after: int | None) -> tuple[bool, list[str], dict]:
    """vectors: embeddings of [A, A-paraphrase, off-topic]. hits: the search for A, ranked."""
    reasons: list[str] = []
    dims = sorted({len(v) for v in vectors})
    if dims != [dim]:
        reasons.append(f"vector dimensions {dims}, expected [{dim}]")
    comparable = len(vectors) == 3 and dims == [dim]
    on_topic = cosine(vectors[0], vectors[1]) if comparable else None
    off_topic = cosine(vectors[0], vectors[2]) if comparable else None
    if not comparable:
        reasons.append("the three vectors could not be compared")
    else:
        if on_topic <= min_score:
            reasons.append(f"on-topic cosine {on_topic:.4f} is not above rag_min_score {min_score}")
        if off_topic >= min_score:
            reasons.append(f"off-topic cosine {off_topic:.4f} is not below rag_min_score {min_score}")
    texts = [h.get("text") for h in hits]
    if len(hits) < 3:
        reasons.append(f"the search returned {len(hits)} hits, expected 3")
    else:
        if _loose(texts[0] or "") != _loose(G4_PAIRS[0][0]):
            reasons.append("the search did not rank the query sentence itself first")
        if _loose(texts[1] or "") != _loose(G4_PAIRS[0][1]):
            reasons.append("the search did not rank the paraphrase second")
        if _loose(texts[2] or "") != _loose(G4_PAIRS[1][1]):
            reasons.append("the search did not rank the off-topic sentence last")
    if curated_before is not None and curated_after is not None and curated_before != curated_after:
        reasons.append(f"the curated collection's count changed {curated_before} -> {curated_after}")
    measured = {"dims": dims, "on_topic_cosine": None if on_topic is None else round(on_topic, 4),
                "off_topic_cosine": None if off_topic is None else round(off_topic, 4), "rag_min_score": min_score,
                "search": [{"text": h.get("text"), "score": h.get("score")} for h in hits]}
    return (not reasons), reasons, measured


def _real_g4_deps(tree: Path, cfg: dict) -> tuple[Callable, Callable]:
    """The installed tree's embedder and Qdrant store, imported from the tree."""
    sys.path.insert(0, str(tree))
    from app.rag import make_embedder
    from training.rag.ingestion import QdrantVectorStore

    embedder = make_embedder(cfg)
    many = getattr(embedder, "embed_many", None)
    embed_fn = many if many else (lambda texts: [embedder.embed(t) for t in texts])
    return embed_fn, (lambda url, collection, dim: QdrantVectorStore(url=url, collection=collection, dim=dim))


def run_g4(args: argparse.Namespace, env: dict, deps: tuple[Callable, Callable] | None = None) -> int:
    refusals = []
    tree = Path(os.path.expanduser(args.tree)).resolve()
    if not (tree / "app" / "rag" / "embedding.py").is_file():
        refusals.append(f"--tree {tree} is not an orchestrator tree")
    if not args.qdrant_url:
        refusals.append("no --qdrant-url for the disposable vector store")
    elif not _loopback(args.qdrant_url):
        refusals.append("the disposable Qdrant URL is not loopback")
    deployment = read_deployment_config(tree) if not refusals else {}
    if deployment:
        if deployment.get("vector_store_url") and _same_endpoint(args.qdrant_url, deployment["vector_store_url"]):
            refusals.append("the disposable Qdrant URL is the deployment's vector_store_url")
        if deps is None:
            refusals += refuse_disposable_qdrant(args.qdrant_url)
    if refusals:
        return _refused("G4", refusals, "anything was sent")
    run = Run("G4", args, [])
    collection = f"alis_qe_g4_{uuid.uuid4().hex[:8]}"
    min_score = float(deployment.get("rag_min_score", 0.55))
    dim = int(deployment.get("embedding_dim") or G4_DIM)
    curated_url, curated_name = deployment.get("vector_store_url"), deployment.get("vector_store_collection")
    curated_before = _qdrant_count(curated_url, curated_name) if curated_url and curated_name and deps is None else None
    run.record["observed"].update({"embedding_backend": deployment.get("embedding_backend"),
                                   "embedding_model": deployment.get("embedding_model"),
                                   "embedding_endpoint": deployment.get("embedding_endpoint"),
                                   "collection": collection, "qdrant_url": args.qdrant_url,
                                   "curated_collection": curated_name, "curated_count_before": curated_before})
    holder: dict[str, Any] = {"store": None}

    def body() -> Outcome:
        try:
            embed_fn, store_factory = deps or _real_g4_deps(tree, deployment)
        except Exception as exc:  # noqa: BLE001 — recorded, not hidden
            return "FAIL", [f"the embedder could not be built: {type(exc).__name__}: {exc}"], 1
        sentences = [G4_PAIRS[0][0], G4_PAIRS[0][1], G4_PAIRS[1][1]]
        started = time.monotonic()
        vectors = embed_fn(sentences)
        run.sample()
        run.record["observed"]["embed_ms"] = round((time.monotonic() - started) * 1000, 1)
        store = holder["store"] = store_factory(args.qdrant_url, collection, dim)
        store.ensure_collection(dim)
        sys.path.insert(0, str(tree))
        from training.rag.ingestion import ingest_documents
        docs = [{"source": f"qe-g4/{i}.txt", "doc_type": "qe_fixture", "text": s} for i, s in enumerate(sentences)]
        summary = ingest_documents(docs, embed_fn, store, ingest_run=run.record["run_id"])
        run.sample()
        run.record["observed"]["ingest"] = summary
        query = embed_fn([sentences[0]])[0]
        hits = [{"text": (getattr(h, "payload", None) or {}).get("text"), "score": round(float(getattr(h, "score", 0.0)), 4)}
                for h in store.search(query, k=3)]
        curated_after = _qdrant_count(curated_url, curated_name) if curated_before is not None else None
        run.record["observed"]["curated_count_after"] = curated_after
        ok, reasons, measured = evaluate_g4(vectors, dim, min_score, hits, curated_before, curated_after)
        run.record["observed"].update(measured)
        return ("PASS" if ok else "FAIL"), reasons, (0 if ok else 1)

    def teardown() -> None:
        store = holder["store"]
        if store is None:
            return
        try:
            store._ensure().delete_collection(collection_name=collection)
            run.record["observed"]["collection_deleted"] = True
        except Exception as exc:  # noqa: BLE001
            run.record["observed"]["collection_deleted"] = type(exc).__name__

    return run.finish(_guarded(body, teardown))


# ---------------------------------------------------------------------------------------------- G5
def _docker(docker: str, *argv: str, timeout: float = 60) -> tuple[int, str]:
    try:
        out = subprocess.run([docker, *argv], capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 127, type(exc).__name__
    return out.returncode, (out.stdout + out.stderr).strip()


def g5_command(docker: str, name: str, port: int, hf_cache: str, plugin: str, image: str) -> list[str]:
    cmd = [docker, "run", "-d", "--name", name, "--restart", "no", "--gpus", "all"]
    for item in G5_ENV:
        cmd += ["-e", item]
    cmd += ["-v", f"{hf_cache}:/root/.cache/huggingface", "-v", f"{plugin}:/app/super_v3_reasoning_parser.py",
            "-p", f"127.0.0.1:{port}:8000", image, *G5_SERVE_ARGS]
    return cmd


def refuse_g5(args: argparse.Namespace, image_present: Callable[[str, str], bool]) -> list[str]:
    reasons = []
    if _listening("127.0.0.1", args.port):
        reasons.append(f"port {args.port} is already listening")
    ps = ollama_ps(args.ollama_url)
    if ps.get("resident"):
        reasons.append("Ollama has a model resident: " + ", ".join(m.get("name") or "?" for m in ps["resident"]))
    elif "unavailable" in ps:
        reasons.append("Ollama's /api/ps could not be read, so residency is unknown")
    mem = meminfo(args.meminfo) or {}
    if mem.get("MemAvailable") is None:
        reasons.append("MemAvailable could not be read")
    elif mem["MemAvailable"] < args.min_available_gib:
        reasons.append(f"MemAvailable {mem['MemAvailable']} GiB is under {args.min_available_gib:g} GiB")
    hf = Path(os.path.expanduser(args.hf_cache))
    snapshot = hf / "hub" / ("models--" + G5_MODEL.replace("/", "--")) / "snapshots"
    if not snapshot.is_dir() or not any(snapshot.iterdir()):
        reasons.append(f"no weights snapshot under {snapshot}")
    if not Path(os.path.expanduser(args.plugin)).is_file():
        reasons.append(f"reasoning-parser plugin missing: {args.plugin}")
    if not image_present(args.docker, args.image):
        reasons.append(f"docker image {args.image} is not present locally (nothing is pulled)")
    return reasons


def evaluate_g5(models_body: Any, completion: dict, expect: str) -> tuple[bool, list[str]]:
    reasons: list[str] = []
    ids = [m.get("id") for m in ((models_body or {}).get("data") or [])] if isinstance(models_body, dict) else []
    if G5_SERVED_NAME not in ids:
        reasons.append(f"/v1/models lists {ids}, not {G5_SERVED_NAME!r}")
    if completion.get("status") != 200:
        reasons.append(f"the completion answered {completion.get('status')}")
    body = completion.get("body") if isinstance(completion.get("body"), dict) else {}
    usage = body.get("usage") or {}
    if not (usage.get("completion_tokens") or 0):
        reasons.append("no completion tokens were generated")
    message = ((body.get("choices") or [{}])[0] or {}).get("message") or {}
    content = message.get("content") or ""
    reasoning = message.get("reasoning_content") or message.get("reasoning") or ""
    if expect not in content:
        if expect in reasoning:
            reasons.append(f"the expected number {expect} appears only in the reasoning, not in the answer")
        else:
            reasons.append(f"the expected number {expect} is not in the answer")
    if body.get("model") and body.get("model") != G5_SERVED_NAME:
        reasons.append(f"the completion names model {body.get('model')!r}")
    return (not reasons), reasons


def _logs(docker: str, name: str) -> dict:
    code, out = _docker(docker, "logs", "--tail", "600", name, timeout=60)
    lines = out.splitlines()
    marked = [line for line in lines if any(m in line for m in G5_LOG_MARKERS)]
    return {"exit": code, "total_lines": len(lines), "marked": marked[:150], "tail": lines[-40:]}


def run_g5(args: argparse.Namespace, env: dict) -> int:
    docker = args.docker

    def image_present(binary: str, image: str) -> bool:
        return _docker(binary, "image", "inspect", image, "--format", "{{.Id}}")[0] == 0

    refusals = refuse_g5(args, image_present)
    if refusals:
        return _refused("G5", refusals, "any container was started")
    run = Run("G5", args, [])
    name = f"alis-qe-g5-{run.started.strftime('%Y%m%dT%H%M%SZ').lower()}"
    cmd = g5_command(docker, name, args.port, os.path.expanduser(args.hf_cache), os.path.expanduser(args.plugin), args.image)
    run.record["observed"].update({"container": name, "image": args.image,
                                   "image_id": _docker(docker, "image", "inspect", args.image, "--format", "{{.Id}}")[1],
                                   "command": cmd, "port": args.port, "gpu_memory_utilization": G5_UTILIZATION})
    base = f"http://127.0.0.1:{args.port}"
    started = {"container": False}

    def body() -> Outcome:
        code, out = _docker(docker, *cmd[1:], timeout=120)
        run.record["observed"]["docker_run"] = {"exit": code, "output": out[:500]}
        if code != 0:
            return "FAIL", [f"docker run exited {code}: {out[:200]}"], 1
        started["container"] = True
        t_start = time.monotonic()
        deadline = t_start + args.ready_timeout
        ready, models_body = False, None
        timeline: list[dict] = []
        last_state = None
        while time.monotonic() < deadline:
            run.sample()
            state = _docker(docker, "inspect", "-f", "{{.State.Status}} {{.State.ExitCode}}", name)[1]
            if state != last_state:
                timeline.append({"at": _iso(_utc()), "container": state})
                last_state = state
            if state.startswith("exited"):
                break
            status, probe = _get_json(base + "/v1/models", timeout=5)
            if status == 200 and isinstance(probe, dict):
                ready, models_body = True, probe
                timeline.append({"at": _iso(_utc()), "server": "ready"})
                break
            time.sleep(args.poll_interval)
        run.record["observed"]["load_seconds"] = round(time.monotonic() - t_start, 1)
        run.record["observed"]["timeline"] = timeline
        run.record["observed"]["models"] = models_body
        if not ready:
            run.record["observed"]["logs"] = _logs(docker, name)
            why = "the container exited before serving" if (last_state or "").startswith("exited") \
                else f"GET /v1/models did not answer 200 within {args.ready_timeout:g} s"
            return "FAIL", [why], 1
        run.sample()
        request = {"model": G5_SERVED_NAME, "messages": [{"role": "user", "content": G5_QUESTION}],
                   "temperature": 0, "max_tokens": args.max_tokens}
        run.record["request"] = request
        t0 = time.monotonic()
        status, answer = _post_json(base + "/v1/chat/completions", request, timeout=args.completion_timeout)
        completion = {"status": status, "body": answer, "ms": round((time.monotonic() - t0) * 1000, 1)}
        run.record["observed"]["completion"] = completion
        run.sample()
        ok, reasons = evaluate_g5(models_body, completion, G5_EXPECT)
        run.record["observed"]["logs"] = _logs(docker, name)
        return ("PASS" if ok else "FAIL"), reasons, (0 if ok else 1)

    def teardown() -> None:
        if not started["container"]:
            return
        stop = _docker(docker, "stop", "-t", "60", name, timeout=120)
        rm = _docker(docker, "rm", name, timeout=60)
        run.record["observed"]["teardown"] = {"stop": stop, "rm": rm,
                                              "listening_after": _listening("127.0.0.1", args.port),
                                              "container_after": _docker(docker, "inspect", "-f", "{{.State.Status}}", name)[1][:100]}
        run.record["memory"]["after_teardown"] = meminfo(args.meminfo)

    return run.finish(_guarded(body, teardown))


# ---------------------------------------------------------------------------------------------- CLI
def parse_args(argv: list[str], env: dict) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Hardware gates G2–G5 on the installed compute node")
    sub = parser.add_subparsers(dest="gate", required=True)

    def common(p: argparse.ArgumentParser) -> None:
        p.add_argument("--evidence-dir", default=env.get("ALIS_HW_EVIDENCE_DIR")
                       or str(Path.home() / "alis-qe-evidence" / "hardware-gates"))
        p.add_argument("--release", default="", help="installed release identity for the record")
        p.add_argument("--deployed-from", default="", help="file whose first line names the installed release")
        p.add_argument("--ollama-url", default=DEFAULT_OLLAMA_URL, help="Ollama base URL for /api/ps; '' skips")
        p.add_argument("--meminfo", default="/proc/meminfo")
        p.add_argument("--no-journal", action="store_true", help="do not read Ollama's journal")
        p.add_argument("--poll-interval", type=float, default=2.0)

    def instance(p: argparse.ArgumentParser, timeout: float) -> None:
        p.add_argument("--tree", default=".", help="the installed orchestrator tree")
        p.add_argument("--python", default="", help="interpreter for the isolated instance (default <tree>/.venv/bin/python)")
        p.add_argument("--qdrant-url", default="", help="a disposable Qdrant, loopback, never the deployment's")
        p.add_argument("--scratch", default="/tmp/alis-qe-gates", help="scratch root for the isolated instance")
        p.add_argument("--port", type=int, default=0, help="isolated instance port (default: a free port)")
        p.add_argument("--ready-timeout", type=float, default=120.0)
        p.add_argument("--timeout", type=float, default=timeout, help="seconds to a terminal status")
        p.add_argument("--keep-scratch", action="store_true")
        p.add_argument("--url", default="", help="an already running isolated instance (test harness)")
        p.add_argument("--instance-is-isolated", action="store_true")

    g2 = sub.add_parser("g2", help=PROCEDURES["G2"]["title"])
    common(g2)
    instance(g2, 240.0)
    g3 = sub.add_parser("g3", help=PROCEDURES["G3"]["title"])
    common(g3)
    instance(g3, 240.0)
    g3.add_argument("--heavy-endpoint", default="http://127.0.0.1:8000/v1", help="the OCR guard's endpoint; '' skips the check")
    g4 = sub.add_parser("g4", help=PROCEDURES["G4"]["title"])
    common(g4)
    g4.add_argument("--tree", default=".")
    g4.add_argument("--qdrant-url", default="")
    g5 = sub.add_parser("g5", help=PROCEDURES["G5"]["title"])
    common(g5)
    g5.add_argument("--docker", default="docker")
    g5.add_argument("--image", default=G5_IMAGE)
    g5.add_argument("--hf-cache", default=str(Path.home() / ".cache" / "huggingface"))
    g5.add_argument("--plugin", default=str(Path.home() / "nemotron-serve" / "super_v3_reasoning_parser.py"))
    g5.add_argument("--port", type=int, default=8000)
    g5.add_argument("--ready-timeout", type=float, default=1500.0)
    g5.add_argument("--completion-timeout", type=float, default=300.0)
    g5.add_argument("--max-tokens", type=int, default=2048, help="room for the reasoning parser's thinking and the answer")
    g5.add_argument("--min-available-gib", type=float, default=G5_MIN_AVAILABLE_GIB)
    return parser.parse_args(argv)


def run(argv: list[str], env: dict | None = None, g4_deps: tuple[Callable, Callable] | None = None) -> int:
    env = dict(os.environ if env is None else env)
    args = parse_args(argv, env)
    gate = args.gate.upper()
    if env.get("ALIS_HW_ACCEPT") != "owner-confirmed":
        print(json.dumps({"authorized": False, "contacted": False, "gate": gate, "procedure": PROCEDURES[gate]}, indent=2))
        print(f"[PASS] {gate} procedure recorded; nothing contacted (ALIS_HW_ACCEPT is not owner-confirmed)")
        return 0
    if gate == "G2":
        return run_g2(args, env)
    if gate == "G3":
        return run_g3(args, env)
    if gate == "G4":
        return run_g4(args, env, g4_deps)
    return run_g5(args, env)


if __name__ == "__main__":
    raise SystemExit(run(sys.argv[1:]))
