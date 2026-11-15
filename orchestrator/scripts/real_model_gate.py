#!/usr/bin/env python3
"""Bounded real-model gate for the answer path. Run from a STAGED copy of the tree, never the production run tree.

It ingests ONE document into ONE throwaway upload session through the real ingest pipeline, asks a fixed list
of questions through the same code the UI's Grounded Q&A reaches (general_assist -> knowledge_qa, with the
retriever chosen exactly as the orchestrator chooses it), judges every final answer against criteria loaded
from a file, and removes the session again.

Modes
  --preflight   read-only: checks only; uploads nothing, asks nothing
  --execute     the real run (needs authorization for the node it runs on)

The questions and their pass criteria are NOT in this file. They are loaded from --criteria, a JSON file kept
with the private evidence (it quotes the document under test). This script is generic.

What it touches when executed
  - spool files and a session manifest under THIS tree's uploads area (it aborts if that area is outside the
    tree it runs from, or if the tree is the production run tree);
  - one `alis_session_conv-gate...` vector collection, created by the ingest and dropped in `finally`;
  - the model, embedding and (for sheets with no text layer) parse endpoints named by the config, read through
    the config loader and never written to.
What it never does
  - it builds no queue object, submits nothing, claims nothing and writes no job or result record: every Redis
    command this process issues other than DBSIZE is refused and counted, and the count must end at zero;
  - it never opens, searches or drops any other session, and never writes to the curated collection (it requires
    that collection to exist already, so the retriever's ensure-collection is a no-op).

Conversation context: the BFF sends each message as its own job carrying only that message's text and the
conversation's session id (frontend/app-ui/server/main.py, submit_job); no earlier turn is passed to the
orchestrator. A follow-up is therefore reproduced here as the next job on the same session, nothing more.

Exit code: 0 every case passed and cleanup verified; 1 a case failed; 2 aborted, or a cleanup assertion failed.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import re
import sys
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

TREE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TREE))

# The production run tree, which the gate refuses to run from: ALIS_PRODUCTION_TREE, else the documented
# deployment target (deploy/redeploy-orchestrator.sh). --forbid-root adds more.
DEFAULT_FORBIDDEN_ROOTS = (os.environ.get("ALIS_PRODUCTION_TREE") or os.path.expanduser("~/alis-orchestrator"),)
EVIDENCE_FLAGS_ON = ("ALIS_EVIDENCE_TABLES", "ALIS_EVIDENCE_CONTRACT", "ALIS_LEXICAL_MUTATION_AWARE")
MUST_STAY_OFF = ("direct_document", "project_revision")
SESSION_PREFIX = "conv-gate"


class Abort(BaseException):
    """The run cannot proceed, or could not be verified clean."""


def fail(msg: str) -> None:
    raise Abort(msg)


# --------------------------------------------------------------------------------------------- guards
class RedisGuard:
    """Refuses every Redis command from this process except DBSIZE, and counts the refusals."""

    ALLOWED = {"DBSIZE"}

    def __init__(self):
        self.refused: list = []
        self._orig = None

    def install(self) -> None:
        import redis
        self._orig = redis.Redis.execute_command
        guard = self

        def execute_command(client, *args, **kw):
            name = str(args[0]).upper() if args else ""
            if name not in guard.ALLOWED:
                guard.refused.append(name)
                raise RuntimeError(f"real_model_gate refuses Redis command {name!r}: this run must not touch the queue")
            return guard._orig(client, *args, **kw)

        redis.Redis.execute_command = execute_command

    def remove(self) -> None:
        if self._orig is not None:
            import redis
            redis.Redis.execute_command = self._orig
            self._orig = None


class ModelCalls:
    """Counts model calls and stops the run when the budget is spent."""

    def __init__(self, budget: int):
        self.budget, self.count, self._orig = budget, 0, None

    def install(self) -> None:
        from app.agents.core import base
        self._orig = base.LLMClient.complete_meta
        counter = self

        def complete_meta(client, *a, **kw):
            if counter.count >= counter.budget:
                raise Abort(f"model-call budget of {counter.budget} reached; stopping rather than load the shared model")
            counter.count += 1
            return counter._orig(client, *a, **kw)

        base.LLMClient.complete_meta = complete_meta

    def remove(self) -> None:
        if self._orig is not None:
            from app.agents.core import base
            base.LLMClient.complete_meta = self._orig
            self._orig = None


def imported_from() -> dict:
    """Where the code under test was imported from, and proof it is this tree."""
    import app
    import app.agents.core.executor as executor
    import app.agents.tasks.knowledge_qa as knowledge_qa
    import app.evidence.calc as calc
    import app.query_scope as query_scope
    import app.uploads.pipeline as pipeline
    import config.loader as loader
    files = {m.__name__: str(Path(m.__file__).resolve())
             for m in (app, executor, knowledge_qa, calc, query_scope, pipeline, loader)}
    outside = {k: v for k, v in files.items() if not v.startswith(str(TREE) + os.sep)}
    if outside:
        fail(f"modules were imported from outside the staged tree {TREE}: {outside}")
    return files


def snapshot(cfg: dict) -> dict:
    """Read-only view of what must not change: runner policy, Redis key count, vector collections."""
    import redis
    import requests
    from app.orchestrator.runner_policy import runner_policy

    policy = runner_policy(cfg, os.environ)
    dbsize = redis.Redis.from_url(cfg["queue_url"], socket_timeout=5).dbsize()
    base = str(cfg["vector_store_url"]).rstrip("/")
    curated = cfg.get("vector_store_collection", "alis_kb")
    names = sorted(c["name"] for c in requests.get(f"{base}/collections", timeout=10).json()["result"]["collections"])
    points = (requests.get(f"{base}/collections/{curated}", timeout=10).json()["result"]["points_count"]
              if curated in names else None)
    return {"runner_enabled": bool(policy["enabled"]), "redis_dbsize": dbsize, "collections": names,
            "curated_collection": curated, "curated_points": points}


def sha256_of(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def load_criteria(path: str) -> dict:
    try:
        crit = json.loads(Path(path).read_text(encoding="utf-8"))
    except OSError as e:
        fail(f"criteria file not readable: {e}")
    except ValueError as e:
        fail(f"criteria file is not valid JSON: {e}")
    cases = crit.get("cases")
    if not isinstance(cases, list) or not cases:
        fail("criteria file has no cases")
    seen = set()
    for c in cases:
        if not isinstance(c, dict) or not c.get("id") or not str(c.get("prompt") or "").strip():
            fail(f"criteria case needs an id and a prompt: {str(c)[:80]}")
        if c["id"] in seen:
            fail(f"criteria case id {c['id']!r} is used twice")
        seen.add(c["id"])
        if not isinstance(c.get("expect"), dict) or not c["expect"]:
            fail(f"criteria case {c['id']!r} has no expectations: a case that cannot fail proves nothing")
        unknown = set(c["expect"]) - set(CHECKS)
        if unknown:
            fail(f"criteria case {c['id']!r} uses unknown expectation(s): {sorted(unknown)}")
    return crit


def preflight(args, cfg: dict) -> tuple:
    """Every check that needs no write. Returns (snapshot, criteria, imported files)."""
    files = imported_from()
    print("code under test imported from:")
    for name, path in files.items():
        print(f"  {name}: {path}")
    forbidden = [os.path.realpath(p) for p in args.forbid_root]
    if os.path.realpath(str(TREE)) in forbidden:
        fail(f"this is the production run tree ({TREE}); run from a staged copy")

    from app.evidence.config import flag
    from app.uploads.policy import uploads_root
    flags = {name: flag(cfg, name) for name in ("deterministic_tables", "evidence_contract", "lexical_mutation_aware",
                                                 *MUST_STAY_OFF)}
    print("evidence flags in effect:", json.dumps(flags))
    for name in MUST_STAY_OFF:
        if flags[name]:
            fail(f"evidence flag {name} reads ON; it must stay off")
    root = Path(os.path.realpath(uploads_root(cfg)))
    if not str(root).startswith(os.path.realpath(str(TREE)) + os.sep):
        fail(f"the uploads area {root} is outside the staged tree; this run must not write into another tree's data")
    print(f"uploads area: {root}")

    crit = load_criteria(args.criteria)
    if not os.path.isfile(args.pdf):
        fail(f"document not found: {args.pdf}")
    digest = sha256_of(args.pdf)
    want = (crit.get("document") or {}).get("sha256")
    if want and want != digest:
        fail(f"document sha256 {digest[:16]}... is not the one the criteria were written for ({want[:16]}...)")
    print(f"document: {os.path.basename(args.pdf)} ({os.path.getsize(args.pdf)} bytes, sha256 {digest[:16]}...)"
          f"{' - matches the criteria' if want else ' - criteria name no sha256'}")
    if os.path.exists(args.out) and not os.path.isdir(args.out):
        fail(f"--out is not a directory: {args.out}")

    before = snapshot(cfg)
    print("before:", json.dumps(before))
    if before["runner_enabled"]:
        fail("the queue runner is enabled; this procedure requires it off")
    if before["curated_points"] is None:
        fail(f"curated collection {before['curated_collection']!r} does not exist; refusing to run (the retriever "
             "would create it)")
    print(f"criteria: {len(crit['cases'])} case(s); model-call budget {args.max_model_calls}")
    return before, crit, files


# --------------------------------------------------------------------------------------------- ingest
def ingest(cfg: dict, sid: str, pdf: str, timeout_s: float) -> dict:
    """Spool the file and run the real per-sheet pipeline in this process (no queue, no job record)."""
    from app.agents.tasks.document_ingest import DocumentIngestAgent
    from app.uploads import sessions
    from app.uploads.spool import spool_stream
    from schemas.common import ModelTier
    from schemas.jobs import ApplicationType, Job, JobInput

    async def body():
        with open(pdf, "rb") as f:
            for block in iter(lambda: f.read(1 << 20), b""):
                yield block

    spooled = asyncio.run(spool_stream(cfg, body(), session_id=sid, filename=os.path.basename(pdf),
                                       content_length=os.path.getsize(pdf)))
    now = datetime.now(timezone.utc)
    job = Job(job_id=f"gate-ingest-{uuid.uuid4().hex[:12]}", application=ApplicationType.document_ingest,
              model_tier=ModelTier.vision, created_at=now, updated_at=now,
              input=JobInput(files=[str(spooled.path)], parameters={
                  "session_id": sid, "upload_id": spooled.upload_id, "filename": spooled.filename,
                  "kind": spooled.kind, "sha256": spooled.sha256, "size": spooled.size}))
    sessions.add_upload(cfg, spooled, job.job_id)          # the session manifest only; not a queue record
    box: dict = {}

    def run():
        try:
            box["result"] = DocumentIngestAgent(cfg).handle(job)
        except BaseException as e:  # noqa: BLE001 - reported by the caller
            box["error"] = e

    t0 = time.time()
    worker = threading.Thread(target=run, name="gate-ingest", daemon=True)
    worker.start()
    worker.join(timeout_s)
    if worker.is_alive():
        fail(f"ingest did not finish within {timeout_s:.0f}s")
    if "error" in box:
        fail(f"ingest failed: {box['error']!r}")
    res = box["result"]
    cov = sessions.coverage(cfg, sid) or {}
    rec = (sessions.read(cfg, sid) or {}).get("uploads", {}).get(spooled.upload_id, {})
    rows = (res.output or {}).get("sheets") or [] if isinstance(res.output, dict) else []
    info = {"upload_id": spooled.upload_id, "sha256": spooled.sha256, "state": rec.get("state"),
            "sheets_total": cov.get("sheets_total"), "sheets_indexed": cov.get("sheets_indexed"),
            "pending": cov.get("pending"), "detail": res.detail, "provenance_summary": res.provenance_summary,
            "sheets_via_ocr": sum(1 for r in rows if r.get("method") == "ocr"),
            "sheets_via_text_layer": sum(1 for r in rows if r.get("method") == "vector"),
            "chunks": sum(int(r.get("chunks") or 0) for r in rows), "seconds": round(time.time() - t0, 1)}
    if res.detail != "document ingested" or rec.get("state") != "complete" or cov.get("pending"):
        fail(f"ingest did not complete: {info}")
    if not cov.get("sheets_indexed") or cov.get("sheets_indexed") != cov.get("sheets_total"):
        fail(f"ingest did not index every sheet: {info}")
    return info


# --------------------------------------------------------------------------------------------- one question
def ask(cfg: dict, case: dict, sid, curated, model) -> dict:
    """One question as one job, handled the way Orchestrator.run_job handles it - minus the queue."""
    from types import SimpleNamespace

    from app.agents.core.base import MODEL_CHOICE
    from app.agents.tasks import resolve, system_info, tier_for
    from app.orchestrator import models
    from app.orchestrator.admission import admission_for
    from app.orchestrator.orchestrator import Orchestrator
    from schemas.common import ModelTier
    from schemas.jobs import Job

    parameters = {}
    if case.get("mode"):
        parameters["mode"] = case["mode"]
    if model:
        parameters["model"] = model
    if case.get("session", True) and sid:
        parameters["session_id"] = sid
    now = datetime.now(timezone.utc)
    job = Job(job_id=f"gate-{uuid.uuid4().hex[:12]}", application="general_assist", model_tier=ModelTier.everyday,
              created_at=now, updated_at=now, input={"instruction": case["prompt"], "parameters": parameters})
    job.model_tier = tier_for(job.application) or job.model_tier
    shell = SimpleNamespace(cfg=cfg, retriever=curated, _DOCUMENT_RESTRICTED=Orchestrator._DOCUMENT_RESTRICTED)
    t0 = time.time()
    agent = system_info.for_job(job, cfg) or resolve(job.application, cfg,
                                                     retriever=Orchestrator._retriever_for(shell, job))
    uses_model = getattr(agent, "uses_model", True)
    chosen = models.choice_for(cfg, parameters.get("model")) if uses_model else None
    token = MODEL_CHOICE.set(chosen)
    try:
        if uses_model:
            with admission_for(cfg).lease(float(cfg.get("model_admission_timeout_s", 300.0))):
                result = agent.handle(job)
        else:
            result = agent.handle(job)
    finally:
        MODEL_CHOICE.reset(token)
    if uses_model:
        Orchestrator._note_session_coverage(shell, job, result)
    out = result.output if isinstance(result.output, dict) else {"answer": str(result.output or "")}
    log = [str(x) for x in (getattr(result, "log", None) or [])]
    evidence = [x for x in log if x.startswith("evidence:")]
    return {"id": case["id"], "title": case.get("title", ""), "prompt": case["prompt"], "parameters": parameters,
            "agent": getattr(agent, "name", type(agent).__name__),
            "answer": out.get("answer") or "", "requires_human_review": bool(result.requires_human_review),
            "detail": result.detail, "provenance_summary": result.provenance_summary,
            "sources": list(out.get("sources") or []), "citations": list(out.get("citations") or []),
            "searched": list(out.get("searched") or []), "log": log, "evidence": evidence,
            "evidence_outcome": evidence_outcome(evidence, result.detail),
            "latency_s": round(time.time() - t0, 2)}


def evidence_outcome(evidence: list, detail: str = "") -> str:
    text = " ".join(evidence)
    if "REFUSED" in text:
        return "refused"
    if "WITHHELD" in text:
        return "withheld"
    if "check FAILED" in text or "the model's wording was not used" in text or "draft was empty or truncated" in text \
            or "was not used)" in text:
        return "replaced"
    if "verified in the final answer" in text:
        return "verified"
    if "not found in the uploaded passages" in text:
        return "unverified-figures-noted"
    if detail == "account access guidance":
        return "account-guidance"
    if detail == "feedback acknowledged":
        return "feedback-guidance"
    return "plain" if evidence else "none-recorded"


# --------------------------------------------------------------------------------------------- criteria
def _all(needles, text):
    missing = [n for n in needles if n.lower() not in text.lower()]
    return (not missing, f"missing {missing}")


def _none(needles, text):
    found = [n for n in needles if n.lower() in text.lower()]
    return (not found, f"contains {found}")


def _ordered(needles, text):
    low, at = text.lower(), -1
    for n in needles:
        i = low.find(n.lower(), at + 1)
        if i < 0:
            return False, f"{n!r} is missing or out of order"
        at = i
    return True, ""


def _groups(groups, text):
    bad = [g for g in groups if not any(n.lower() in text.lower() for n in g)]
    return (not bad, f"none of {bad[0]} present" if bad else "")


CHECKS = {
    "must_contain": lambda v, r: _all(v, r["answer"]),
    "must_contain_any": lambda v, r: _groups(v, r["answer"]),
    "must_not_contain": lambda v, r: _none(v, r["answer"]),
    "ordered": lambda v, r: _ordered(v, r["answer"]),
    "regex": lambda v, r: (lambda miss: (not miss, f"no match for {miss}"))([p for p in v if not re.search(p, r["answer"], re.S)]),
    "not_regex": lambda v, r: (lambda hit: (not hit, f"matches {hit}"))([p for p in v if re.search(p, r["answer"], re.S)]),
    "review": lambda v, r: (r["requires_human_review"] is bool(v), f"requires_human_review is {r['requires_human_review']}"),
    "citations_scope": lambda v, r: (bool(r["citations"]) and all(c.get("scope") == v for c in r["citations"]),
                                      f"citation scopes {sorted({str(c.get('scope')) for c in r['citations']}) or 'none'}"),
    "cited_pages": lambda v, r: (set(v) <= {c.get("page") for c in r["citations"]},
                                 f"cited pages {sorted({c.get('page') for c in r['citations'] if c.get('page') is not None})}"),
    "no_sources": lambda v, r: ((not r["sources"] and not r["citations"]) is bool(v),
                                f"{len(r['sources'])} source(s), {len(r['citations'])} citation(s)"),
    "evidence_outcome_any": lambda v, r: (r["evidence_outcome"] in v, f"evidence outcome is {r['evidence_outcome']!r}"),
    "detail_any": lambda v, r: (r["detail"] in v, f"detail is {r['detail']!r}"),
    "agent": lambda v, r: (r["agent"] == v, f"agent is {r['agent']!r}"),
    "answer_differs_from_case": lambda v, r: (True, ""),      # resolved in evaluate_all (needs the other record)
}


def evaluate(case: dict, record: dict) -> list:
    """The failing details for one case; empty means PASS. Two checks apply to every case regardless of criteria."""
    failures = []
    if not record["answer"].strip():
        failures.append("the answer is empty")
    from app.evidence import boundary
    run = boundary.leaked_internal(record["answer"], quoted_by_user=(case["prompt"],))
    if run and record["answer"] != boundary.WITHHELD:
        failures.append(f"the answer repeats internal instruction text: {run!r}")
    for name, value in case["expect"].items():
        ok, why = CHECKS[name](value, record)
        if not ok:
            failures.append(f"{name}: {why}")
    return failures


def evaluate_all(cases: list, records: list) -> None:
    by_id = {r["id"]: r for r in records}
    for case, rec in zip(cases, records):
        failures = evaluate(case, rec)
        other = case["expect"].get("answer_differs_from_case")
        if other is not None and (other not in by_id or by_id[other]["answer"] == rec["answer"]):
            failures.append(f"answer_differs_from_case: same answer as case {other!r} (or that case did not run)")
        rec["failures"], rec["verdict"] = failures, ("PASS" if not failures else "FAIL")


def summary_text(run: dict) -> str:
    lines = [f"real-model gate  {run['started']}  session {run['session_id']}",
             f"document {run['document']['filename']}  sha256 {run['document']['sha256'][:16]}...",
             f"ingest: {json.dumps(run.get('ingest'))}",
             f"model calls: {run['model_calls']}   redis commands refused: {run['redis_refused']}", ""]
    for r in run["cases"]:
        lines.append(f"[{r['verdict']}] case {r['id']}  {r['title']}  ({r['latency_s']}s, review={r['requires_human_review']}, "
                     f"evidence={r['evidence_outcome']}, detail={r['detail']!r})")
        for f in r["failures"]:
            lines.append(f"       FAILED: {f}")
        for e in r["evidence"]:
            lines.append(f"       {e}")
        lines.append("       prompt: " + r["prompt"].replace("\n", " ")[:300])
        lines.append("       answer: " + r["answer"].replace("\n", "\n               "))
        lines.append("")
    lines.append("cleanup: " + ("verified" if not run["cleanup_problems"] else "; ".join(run["cleanup_problems"])))
    lines.append(f"RESULT: {run['result']}")
    return "\n".join(lines) + "\n"


# --------------------------------------------------------------------------------------------- main
def parse_args(argv):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--preflight", action="store_true", help="read-only checks; uploads nothing, asks nothing")
    mode.add_argument("--execute", action="store_true", help="the real run")
    ap.add_argument("--pdf", required=True, help="the document to ingest")
    ap.add_argument("--out", required=True, help="directory for the result files (private: they quote the document)")
    ap.add_argument("--criteria", required=True, help="JSON file with the questions and pass criteria")
    ap.add_argument("--config", help="config file to load read-only (sets ALIS_CONFIG_PATH; the deploy overlay is "
                                     "then skipped). Default: this tree's config for ALIS_CONFIG")
    ap.add_argument("--only", help="comma-separated case ids to run (default: every case, in file order)")
    ap.add_argument("--model", help="model name to request, as the BFF passes the user's selection (default: none)")
    ap.add_argument("--ingest-timeout", type=float, default=600.0)
    ap.add_argument("--max-model-calls", type=int, default=30)
    ap.add_argument("--forbid-root", action="append", default=list(DEFAULT_FORBIDDEN_ROOTS),
                    help="a tree this must never run from (repeatable)")
    return ap.parse_args(argv)


def main(argv=None) -> int:
    args = parse_args(argv)
    if args.config:
        os.environ["ALIS_CONFIG_PATH"] = args.config
    os.environ.setdefault("ALIS_CONFIG", "spark")
    for name in EVIDENCE_FLAGS_ON:      # the production service sets these in its environment
        os.environ.setdefault(name, "1")
    redis_guard, calls = RedisGuard(), ModelCalls(args.max_model_calls)
    try:
        from config.loader import load_config
        cfg = load_config()
        print(f"config: environment {cfg.get('_environment')!r}, project root {cfg.get('_project_root')}")
        redis_guard.install()
        before, crit, files = preflight(args, cfg)
        if args.preflight:
            print("PREFLIGHT OK - nothing uploaded, nothing asked")
            return 0
        return execute(args, cfg, before, crit, files, redis_guard, calls)
    except Abort as e:
        print(f"ABORT: {e}")
        return 2
    finally:
        calls.remove()
        redis_guard.remove()


def execute(args, cfg, before, crit, files, redis_guard, calls) -> int:
    from app.uploads import sessions
    from app.uploads.policy import session_collection, uploads_root

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    sid = f"{SESSION_PREFIX}{stamp.lower()}{uuid.uuid4().hex[:8]}"
    if sessions.read(cfg, sid) is not None or session_collection(cfg, sid) in before["collections"] \
            or (uploads_root(cfg) / sid).exists():
        fail(f"session {sid} already exists")
    os.makedirs(args.out, exist_ok=True)
    name = f"real-model-gate-{stamp}-{sid[-8:]}"        # unique per run, like the session id
    json_path = os.path.join(args.out, f"{name}.json")
    text_path = os.path.join(args.out, f"{name}.summary.txt")
    for p in (json_path, text_path):
        if os.path.exists(p):
            fail(f"output already exists: {p}")

    run = {"started": stamp, "session_id": sid, "tree": str(TREE), "imported_from": files,
           "config_environment": cfg.get("_environment"), "model_requested": args.model,
           "document": {"filename": os.path.basename(args.pdf), "sha256": sha256_of(args.pdf)},
           "before": before, "cases": [], "ingest": None, "aborted": None}
    cases = crit["cases"]
    if args.only:
        wanted = [x.strip() for x in args.only.split(",") if x.strip()]
        unknown = [x for x in wanted if x not in {c["id"] for c in cases}]
        if unknown:
            fail(f"--only names unknown case id(s): {unknown}")
        cases = [c for c in cases if c["id"] in wanted]
    run["only"] = args.only
    try:
        try:
            calls.install()
            run["ingest"] = ingest(cfg, sid, args.pdf, args.ingest_timeout)
            print(f"ingest: {json.dumps(run['ingest'])}; session {sid}")
            from training.rag.retrieval import make_retriever
            curated = make_retriever(cfg)
            for case in cases:                       # strictly one at a time: the office shares these models
                print(f"case {case['id']}: asking ...", flush=True)
                run["cases"].append(ask(cfg, case, sid, curated, args.model))
        except Abort as e:
            run["aborted"] = str(e)
        except Exception as e:  # noqa: BLE001 - recorded; cleanup and the report still happen
            run["aborted"] = f"{type(e).__name__}: {e}"
    finally:
        try:
            sessions.drop(cfg, sid)
            print(f"temporary session {sid} dropped")
        except Exception as e:  # noqa: BLE001 - reported below, never masks the run's own outcome
            print(f"WARNING: cleanup of {sid} failed: {e!r} - remove it manually")

    after = snapshot(cfg)
    problems = []
    if after["runner_enabled"]:
        problems.append("queue runner policy reads enabled after the run")
    if after["collections"] != before["collections"]:
        problems.append(f"vector collections changed: {sorted(set(after['collections']) ^ set(before['collections']))}")
    if after["curated_points"] != before["curated_points"]:
        problems.append(f"curated point count changed: {before['curated_points']} -> {after['curated_points']}")
    if (uploads_root(cfg) / sid).exists():
        problems.append("temporary spool directory still present")
    if redis_guard.refused:
        problems.append(f"this process attempted Redis command(s): {sorted(set(redis_guard.refused))}")

    evaluate_all(cases[:len(run["cases"])], run["cases"])
    failed = [r["id"] for r in run["cases"] if r["verdict"] == "FAIL"]
    not_run = [c["id"] for c in cases[len(run["cases"]):]]
    run.update(after=after, cleanup_problems=problems, model_calls=calls.count, redis_refused=len(redis_guard.refused),
               redis_dbsize_note=(f"{before['redis_dbsize']} -> {after['redis_dbsize']} (other processes may write; "
                                  "this process issued no write)"),
               cases_not_run=not_run)
    if run["aborted"] or problems:
        run["result"] = "ABORTED" if run["aborted"] else "CLEANUP NOT VERIFIED"
        code = 2
    elif failed:
        run["result"], code = f"FAIL ({len(failed)} of {len(cases)}: {', '.join(failed)})", 1
    else:
        run["result"], code = f"PASS ({len(cases)} of {len(cases)})", 0
    with open(json_path, "x", encoding="utf-8") as f:           # 'x': never overwrite an earlier record
        json.dump(run, f, default=str, indent=2, ensure_ascii=False)
    with open(text_path, "x", encoding="utf-8") as f:
        f.write(summary_text(run))
    print(f"after:  {json.dumps(after)}")
    for r in run["cases"]:
        print(f"  [{r['verdict']}] case {r['id']} {r['title']} ({r['latency_s']}s, evidence={r['evidence_outcome']})"
              + "".join(f"\n         FAILED: {x}" for x in r["failures"]))
    if not_run:
        print(f"  NOT RUN: {', '.join(not_run)}")
    if run["aborted"]:
        print(f"ABORT: {run['aborted']}")
    for p in problems:
        print(f"CLEANUP PROBLEM: {p}")
    print(f"model calls: {calls.count}; results: {json_path}")
    print(f"RESULT: {run['result']}")
    return code


if __name__ == "__main__":
    sys.exit(main())
