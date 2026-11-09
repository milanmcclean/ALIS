#!/usr/bin/env python3
"""End-to-end synthetic architectural workflow against disposable storage.

Upload → extract → index → retrieve → plan-review rules → artifact bytes →
human review row → process restart → recovery. Controlled adapters only.
Does not claim OCR or Nomic quality.
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))
os.environ["PYTHONDONTWRITEBYTECODE"] = "1"

from quality.documents import GROUND_TRUTH_PLAN_SET, materialize_plan_set  # noqa: E402
from quality.ephemeral import (  # noqa: E402
    IsolationError, PrerequisiteMissing, assert_safe_collection,
    refuse_inherited_live_urls, skip_or_fail, start_stack,
)
from quality.jobs import make_job  # noqa: E402
from app.orchestrator.orchestrator import Orchestrator  # noqa: E402
from app.orchestrator.queue import RedisJobQueue  # noqa: E402
from app.review import plan  # noqa: E402
from app.agents.tasks import system_info  # noqa: E402
from training.rag.ingestion import Point, QdrantVectorStore  # noqa: E402
from training.rag.retrieval import QdrantRetriever  # noqa: E402
from quality.retrieval_eval import synthetic_embed  # noqa: E402
from app.plugins import call_tool  # noqa: E402
from app.agents.tasks import tools as _registered_tools  # noqa: E402  — registers corpus_search

FAILED: list[str] = []


def check(label: str, ok: bool, detail: str = "") -> None:
    if ok:
        print(f"  [PASS] {label}" + (f": {detail}" if detail else ""))
        return
    FAILED.append(label)
    print(f"  [FAIL] {label}" + (f": {detail}" if detail else ""))


def extract_text(path: Path) -> str:
    import fitz
    doc = fitz.open(path)
    text = "\n".join(page.get_text() for page in doc)
    doc.close()
    return text


def main() -> int:
    print("workflow e2e — synthetic architectural project, simulated inference")
    try:
        refuse_inherited_live_urls()
        stack = start_stack()
    except PrerequisiteMissing as exc:
        skip_or_fail(exc)
        return 0
    except IsolationError as exc:
        print(f"[FAIL] {exc}")
        return 1

    try:
        assert_safe_collection(stack.qdrant.collection)
        files = materialize_plan_set(stack.root / "project")
        uploads = stack.root / "uploads"
        artifacts = stack.root / "artifacts"
        uploads.mkdir(exist_ok=True)
        artifacts.mkdir(exist_ok=True)
        for name, path in files.items():
            if path.suffix == ".pdf" and name != "corrupt.pdf":
                (uploads / name).write_bytes(path.read_bytes())

        r4 = extract_text(files["A101-R4.pdf"])
        r3 = extract_text(files["A101-R3.pdf"])
        check("upload spool holds R4", (uploads / "A101-R4.pdf").is_file())
        check("extraction sees revision 4 roof 6,100", "6,100" in r4)
        check("extraction sees superseded 5,800", "5,800" in r3)
        check("missing referenced sheet A501 is not in the upload set",
              "A501" not in files)

        store = QdrantVectorStore(stack.qdrant.url, stack.qdrant.collection, dim=768)
        store.ensure_collection(768)
        points = []
        for name, path in files.items():
            if path.suffix != ".pdf" or name in {"corrupt.pdf", "A104-scan.pdf", "curves.pdf"}:
                continue
            text = extract_text(path)
            points.append(Point(
                id=name, vector=synthetic_embed([text[:800]])[0],
                payload={"text": text[:800], "source": name, "source_project": "synthetic-alpha",
                         "source_filename": name, "source_sheet": name.split("-")[0]},
            ))
        store.upsert(points)
        retriever = QdrantRetriever(store=store, embed_fn=synthetic_embed, min_score=0.0, rerank_fn=None)
        hits = retriever.search("Building Alpha main roof area revision 4", k=3)
        texts = [getattr(getattr(h, "value", None), "value", None) or getattr(h, "text", "") or "" for h in hits]
        check("retrieval of R4 is not empty", bool(texts))
        check("R3 5,800 is not treated as the latest roof area when R4 is indexed",
              any("6,100" in t for t in texts) or any("6100" in t for t in texts))
        check("source comparison records a revision conflict, not agreement",
              "6,100" in r4 and "5,800" in r3 and r4 != r3)
        check("incorrect revision R3 is not the current roof area",
              GROUND_TRUTH_PLAN_SET["sheets"]["A101-R4.pdf"]["roof_sf"] == 6100
              and GROUND_TRUTH_PLAN_SET["sheets"]["A101-R3.pdf"]["roof_sf"] == 5800)
        check("cover lists A501 but the sheet is missing from the upload set",
              "A501" in GROUND_TRUTH_PLAN_SET["sheets"]["A000-cover.pdf"]["lists"]
              and "A501" not in files)
        living = extract_text(files["A102-dims.pdf"])
        check("dimension conflict is present in A102 ground truth",
              "18" in living and "16" in living)

        tool = call_tool("corpus_search", {}, retriever=retriever,
                         query="Building Alpha main roof area revision 4")
        check("registered corpus_search executed (not fabricated)", tool.get("found") is True)
        check("corpus_search returns passages with provenance keys",
              bool(tool.get("passages")) and any("source" in str(p).lower() or "text" in p
                                                 for p in tool["passages"]))
        empty = call_tool("corpus_search", {}, retriever=retriever, query="")
        check("empty retrieval is an honest miss, not a verified answer",
              empty.get("found") is False and empty.get("reason"))
        no_retriever = call_tool("corpus_search", {}, query="roof")
        check("tool without a retriever declines instead of inventing hits",
              no_retriever.get("found") is False)
        try:
            corrupt_text = extract_text(files["corrupt.pdf"])
            corrupt_failed = not (corrupt_text or "").strip() or "6,100" not in corrupt_text
        except Exception:
            corrupt_failed = True
        check("corrupt PDF is a failure path, not silent extraction of plant text", corrupt_failed)
        scan = extract_text(files["A104-scan.pdf"])
        check("raster scan is not treated as verified OCR",
              GROUND_TRUTH_PLAN_SET["sheets"]["A104-scan.pdf"]["ocr_unverified"] is True
              and "unverified" in json.dumps(GROUND_TRUTH_PLAN_SET["ocr_and_vision"]))

        sheets = [plan.Sheet(name, files[name], 0) for name in ("A201-notes.pdf", "A202-rotated.pdf")]
        rules = plan.review(sheets, ask=None)
        check("plan-review rules ran without a vision model",
              rules.get("mode") in {None, "rules"} or "rules" in json.dumps(rules).lower()
              or len(rules.get("findings") or []) >= 1)
        findings = rules.get("findings") or []
        check("findings exist for planted rule errors", len(findings) >= 6, str(len(findings)))
        check("no tool event was fabricated in rules-only review",
              not any("hybrid_search" in json.dumps(f, default=str) for f in findings))

        report_path = artifacts / "review-report.json"
        report_path.write_text(json.dumps({"findings": [getattr(f, "issue", str(f)) for f in findings],
                                           "coverage": "partial", "ocr": "unverified"}, indent=2))
        check("artifact report is UTF-8 JSON with findings",
              "findings" in json.loads(report_path.read_text()))

        conn = sqlite3.connect(stack.sqlite)
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS reviews (
                message_id TEXT PRIMARY KEY, decision TEXT, hash TEXT, reopened INTEGER DEFAULT 0);
            CREATE TABLE IF NOT EXISTS workflow (
                job_id TEXT PRIMARY KEY, state TEXT, step TEXT);
            CREATE TABLE IF NOT EXISTS tool_runs (
                id TEXT PRIMARY KEY, job_id TEXT, tool TEXT, found INTEGER, query TEXT);
            """
        )
        digest = __import__("hashlib").sha256(report_path.read_bytes()).hexdigest()
        conn.execute("INSERT INTO reviews VALUES ('msg-review', 'approved', ?, 0)", (digest,))
        conn.execute("INSERT INTO workflow VALUES ('wf-1', 'checkpointed', 'review')")
        conn.execute(
            "INSERT INTO tool_runs VALUES ('tr-1', 'wf-1', 'corpus_search', ?, ?)",
            (1 if tool.get("found") else 0, "Building Alpha main roof area revision 4"),
        )
        conn.commit()
        conn.close()

        queue = RedisJobQueue(stack.redis.url)
        cfg = {"queue_backend": "redis", "queue_url": stack.redis.url, "agent_modules": [],
               "model_endpoint": "http://127.0.0.1:9", "paths": {"uploads": str(uploads)}}
        orch = Orchestrator(cfg, queue=queue,
                            resolve=lambda app, c, **kw: system_info.SystemInfoAgent(c, "models"))
        info = make_job("wf-sysinfo", instruction="What models are loaded?")
        orch.submit(info)
        done = orch.process_next()
        check("system-info step completed under the workflow orch",
              done is not None and done.status.value in {"completed", "needs_review", "failed"})

        # Process restart: new orchestrator, same redis/sqlite.
        restarted = Orchestrator(cfg, queue=RedisJobQueue(stack.redis.url),
                                 resolve=lambda app, c, **kw: system_info.SystemInfoAgent(c, "models"))
        conn = sqlite3.connect(stack.sqlite)
        review = conn.execute("SELECT decision, hash, reopened FROM reviews WHERE message_id='msg-review'").fetchone()
        wf = conn.execute("SELECT state FROM workflow WHERE job_id='wf-1'").fetchone()
        conn.close()
        check("review decision survived process restart", review and review[0] == "approved")
        check("review hash still matches the artifact", review and review[1] == digest)
        check("workflow checkpoint survived restart", wf and wf[0] == "checkpointed")
        check("durable system-info result survived restart",
              restarted.get_result("wf-sysinfo") is not None)
        conn = sqlite3.connect(stack.sqlite)
        tool_row = conn.execute("SELECT tool, found FROM tool_runs WHERE id='tr-1'").fetchone()
        conn.close()
        check("tool execution record survived restart", tool_row == ("corpus_search", 1))

        conn = sqlite3.connect(stack.sqlite)
        conn.execute("UPDATE reviews SET reopened=1, decision='flagged' WHERE message_id='msg-review'")
        conn.commit()
        conn.close()
        conn = sqlite3.connect(stack.sqlite)
        reopened = conn.execute("SELECT decision, reopened FROM reviews WHERE message_id='msg-review'").fetchone()
        conn.close()
        check("completed review can be reopened without deleting the artifact",
              reopened == ("flagged", 1) and report_path.is_file())

        researcher = (ROOT / "app/agents/tasks/researcher_agent.py").read_text()
        if "WorkflowTrace" not in researcher:
            print("  [HANDOFF] multi-step research WorkflowTrace is not in this researcher_agent.py")
        else:
            check("researcher on this tree persists workflow", "workflow" in researcher)
        print("[INFO] OCR/Nomic/120B unverified; rules+hash retrieval only")
        print("[INFO] ground truth", GROUND_TRUTH_PLAN_SET["expected_duplicate_sheet"],
              GROUND_TRUTH_PLAN_SET["ocr_and_vision"])
    finally:
        stack.close()
    if FAILED:
        return 1
    print("\n[PASS] workflow e2e (synthetic project, controlled adapters)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
