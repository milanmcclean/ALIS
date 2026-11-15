"""Local proof for scripts/real_model_gate.py - everything that can be exercised without the real stack.

Covered here: argument handling; every preflight refusal; criteria loading and evaluation; and one full
--execute run in which the REAL spool, ingest pipeline, session retriever, orchestrator retriever choice, task
agents and table engine run in-process over a fictional PDF, with only the outside world replaced (the vector
store is in memory, embeddings are bag-of-words, the model is scripted, and the Redis/Qdrant snapshot is a stub).
NOT covered here (needs the Spark): the real model, the real embedding and parse endpoints, real Qdrant, the real
snapshot calls, and the production configuration.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve()
sys.path.insert(0, str(HERE.parents[1]))
sys.path.insert(0, str(HERE.parent))

PASSED: list = []
FAILED: list = []


def check(name: str, ok: bool, detail: str = "") -> None:
    (PASSED if ok else FAILED).append(name)
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + ("" if ok else f"  -- {str(detail)[:600]}"))


def main() -> int:
    import fitz

    import answer_path_harness as H
    import numeric_integrity_fixture as F
    import real_model_gate as G
    from app.agents.core import base as core_base
    from app.agents.core.base import CompletionResult
    from app.uploads import retrieval as up_retrieval
    from app.uploads import sessions
    from app.uploads.policy import uploads_root

    tmp = Path(tempfile.mkdtemp(prefix="gate-test-"))
    out = tmp / "out"
    cfg_path = tmp / "config.yaml"
    cfg_path.write_text("vector_store_backend: stub\nvector_store_url: http://127.0.0.1:1\n"
                        "vector_store_collection: fictional_kb\nqueue_url: redis://127.0.0.1:1\n"
                        "model_endpoint: http://127.0.0.1:1/v1\nupload:\n  disk_reserve_bytes: 0\n  extract_workers: 1\n"
                        "paths: {}\n")
    pdf = tmp / F.FILENAME
    doc = fitz.open()
    for _n, text in F.PAGES:
        page = doc.new_page(width=612, height=1400)
        y = 40
        for line in text.splitlines():
            for k in range(0, max(1, len(line)), 95):
                if line[k:k + 95].strip():
                    page.insert_text((40, y), line[k:k + 95], fontsize=7)
                y += 8.5
    doc.save(str(pdf))
    doc.close()
    digest = G.sha256_of(str(pdf))
    top3 = F.top()

    def criteria(cases=None, **doc_fields):
        cases = cases if cases is not None else [
            {"id": "q", "title": "quantities", "mode": "knowledge_qa", "prompt": F.Q_QUANTITIES,
             "expect": {"must_contain": ["31", "13", "19", "48"], "must_not_contain": ["$"], "review": False,
                        "citations_scope": "session", "cited_pages": [4], "evidence_outcome_any": ["plain"]}},
            {"id": "crit", "title": "criticism follow-up", "mode": "knowledge_qa", "prompt": F.Q_CRITICISM,
             "expect": {"must_not_contain": [F.money(F.HIGH_TOTAL)], "no_sources": True,
                        "evidence_outcome_any": ["feedback-guidance"]}},
            {"id": "rank", "title": "ranking", "mode": "knowledge_qa", "prompt": F.Q_RANKING,
             "expect": {"ordered": [top3[0][0], f"{top3[0][2]:,}", top3[1][0], f"{top3[1][2]:,}", top3[2][0]],
                        "regex": [rf"{top3[1][2]:,}\s*÷\s*{F.HIGH_TOTAL:,}"], "must_not_contain": ["Lighting Control"],
                        "review": False, "evidence_outcome_any": ["replaced"]}},
            {"id": "pw", "title": "password", "mode": None, "session": False, "prompt": "I forgot my password",
             "expect": {"must_contain": ["recovery request"], "no_sources": True, "review": False,
                        "detail_any": ["account access guidance"], "evidence_outcome_any": ["account-guidance"]}},
        ]
        p = tmp / f"criteria-{len(list(tmp.glob('criteria-*')))}.json"
        p.write_text(json.dumps({"document": {"sha256": digest, **doc_fields}, "cases": cases}))
        return str(p)

    state = {"runner": False, "curated": 2169, "collections": ["fictional_kb", "alis_session_conv-someone-else"]}
    G.snapshot = lambda cfg: {"runner_enabled": state["runner"], "redis_dbsize": 426,
                              "collections": sorted(state["collections"]), "curated_collection": "fictional_kb",
                              "curated_points": state["curated"] if "fictional_kb" in state["collections"] else None}

    def run(*argv, env=None):
        saved = dict(os.environ)
        os.environ.update(env or {})
        buf = io.StringIO()
        try:
            with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
                try:
                    code = G.main(list(argv))
                except SystemExit as e:
                    code = e.code
        finally:
            os.environ.clear()
            os.environ.update(saved)
        return code, buf.getvalue()

    base_args = ["--pdf", str(pdf), "--out", str(out), "--config", str(cfg_path)]

    print("== arguments ==")
    check("no mode -> usage error", run(*base_args, "--criteria", criteria())[0] == 2)
    check("both modes -> usage error", run("--preflight", "--execute", *base_args, "--criteria", criteria())[0] == 2)
    check("--pdf, --out and --criteria are required", run("--preflight", "--config", str(cfg_path))[0] == 2)

    print("\n== preflight: read-only, and every refusal ==")
    code, text = run("--preflight", *base_args, "--criteria", criteria())
    check("a clean preflight passes, names the files it imported from this tree, and writes nothing",
          code == 0 and "PREFLIGHT OK" in text and str(HERE.parents[1] / "app" / "agents" / "core" / "executor.py") in text
          and not out.exists() and not any(uploads_root({"_project_root": str(HERE.parents[1])}).glob("conv-gate*")), text)
    refusals = [
        ("queue runner enabled", lambda: state.update(runner=True), lambda: state.update(runner=False), {}, [],
         "queue runner is enabled"),
        ("curated collection missing", lambda: state.update(collections=["x"]),
         lambda: state.update(collections=["fictional_kb", "alis_session_conv-someone-else"]), {}, [], "does not exist"),
        ("direct-document flag on", None, None, {"ALIS_EVIDENCE_DIRECT_DOCUMENT": "1"}, [], "direct_document reads ON"),
        ("project-revision flag on", None, None, {"ALIS_EVIDENCE_PROJECT_REVISION": "1"}, [], "project_revision reads ON"),
        ("running from a forbidden (production) tree", None, None, {}, ["--forbid-root", str(HERE.parents[1])],
         "production run tree"),
    ]
    for name, before, after, env, extra, expect in refusals:
        if before:
            before()
        code, text = run("--preflight", *base_args, *extra, "--criteria", criteria(), env=env)
        if after:
            after()
        check(f"refused: {name}", code == 2 and expect in text and "PREFLIGHT OK" not in text, text[-300:])
    code, text = run("--preflight", "--pdf", str(tmp / "missing.pdf"), "--out", str(out), "--config", str(cfg_path),
                     "--criteria", criteria())
    check("refused: document not found", code == 2 and "document not found" in text)
    bad = tmp / "criteria-bad.json"
    bad.write_text(json.dumps({"document": {"sha256": "0" * 64}, "cases": [{"id": "a", "prompt": "x", "expect": {"review": True}}]}))
    code, text = run("--preflight", *base_args, "--criteria", str(bad))
    check("refused: the document is not the one the criteria were written for", code == 2 and "not the one the criteria" in text)
    for name, cases, expect in [
            ("a case with no expectations", [{"id": "a", "prompt": "x", "expect": {}}], "cannot fail proves nothing"),
            ("an unknown expectation", [{"id": "a", "prompt": "x", "expect": {"must_contian": ["x"]}}], "unknown expectation"),
            ("a duplicate case id", [{"id": "a", "prompt": "x", "expect": {"review": True}}] * 2, "used twice"),
            ("no cases", [], "has no cases")]:
        code, text = run("--preflight", *base_args, "--criteria", criteria(cases))
        check(f"refused: criteria with {name}", code == 2 and expect in text, text[-200:])
    outside = tmp / "config-outside.yaml"
    outside.write_text(cfg_path.read_text().replace("paths: {}", f"paths:\n  uploads: {tmp / 'elsewhere'}"))
    code, text = run("--preflight", "--pdf", str(pdf), "--out", str(out), "--config", str(outside), "--criteria", criteria())
    check("refused: an uploads area outside the staged tree", code == 2 and "outside the staged tree" in text, text[-200:])

    print("\n== criteria evaluation ==")
    rec = {"id": "x", "answer": "1. Alpha — $900 (60.0%)\n2. Bravo — $600 (40.0%) [p.5]", "requires_human_review": False,
           "citations": [{"scope": "session", "page": 5}], "sources": ["s"], "detail": "grounded answer",
           "evidence_outcome": "verified", "agent": "general_assist"}
    good = {"must_contain": ["alpha", "$600"], "must_contain_any": [["zzz", "Bravo"]], "must_not_contain": ["Charlie"],
            "ordered": ["Alpha", "900", "Bravo", "600"], "regex": [r"60\.0%"], "not_regex": [r"70\.0%"], "review": False,
            "citations_scope": "session", "cited_pages": [5], "no_sources": False, "evidence_outcome_any": ["verified"],
            "detail_any": ["grounded answer"], "agent": "general_assist"}
    check("a record meeting every kind of expectation passes", G.evaluate({"prompt": "q", "expect": good}, rec) == [])
    wrong = {"must_contain": ["Charlie"], "must_contain_any": [["zzz"]], "must_not_contain": ["Alpha"],
             "ordered": ["Bravo", "Alpha"], "regex": [r"70\.0%"], "not_regex": [r"60\.0%"], "review": True,
             "citations_scope": "curated", "cited_pages": [4], "no_sources": True, "evidence_outcome_any": ["refused"],
             "detail_any": ["x"], "agent": "other"}
    fails = G.evaluate({"prompt": "q", "expect": wrong}, rec)
    check("each kind of expectation can fail, and says why", len(fails) == len(wrong), fails)
    import app.agents.core.executor as ex
    leak = dict(rec, answer="Sure. " + ex._SESSION_NOTE)
    check("an answer repeating instruction text fails every case, whatever the criteria say",
          any("internal instruction" in f for f in G.evaluate({"prompt": "q", "expect": {"review": False}}, leak)))
    check("an empty answer fails every case", "the answer is empty" in G.evaluate({"prompt": "q", "expect": {"review": False}},
                                                                                 dict(rec, answer="  ")))
    check("evidence outcomes are classified",
          [G.evidence_outcome([e], d) for e, d in [
              ("evidence: executor: executed step (deterministic table result verified in the final answer)", ""),
              ("evidence: executor: deterministic-table check FAILED on the model's draft: x; the program-rendered result was delivered instead", ""),
              ("evidence: executor: deterministic calculation REFUSED (unsupported): x", ""),
              ("evidence: executor: answer WITHHELD: it repeated internal instruction text; flagged for review", ""),
              ("evidence: executor: executed step", "")]] + [G.evidence_outcome([], "account access guidance"),
                                                             G.evidence_outcome([], "not found - flagged for review")]
          == ["verified", "replaced", "refused", "withheld", "plain", "account-guidance", "none-recorded"])

    print("\n== the Redis guard ==")
    import redis
    guard = G.RedisGuard()
    guard.install()
    try:
        client = redis.Redis.from_url("redis://127.0.0.1:1", socket_timeout=0.2, socket_connect_timeout=0.2)
        blocked = []
        for cmd in ("set", "lpush", "hset", "delete", "get"):
            try:
                getattr(client, cmd)(*(("k", "v") if cmd in ("set", "lpush") else ("k", "f", "v") if cmd == "hset" else ("k",)))
            except RuntimeError as e:
                blocked.append("refuses Redis command" in str(e))
            except Exception:  # noqa: BLE001 - reached the network: the guard did not stop it
                blocked.append(False)
        check("every command other than DBSIZE is refused before it reaches the network, and counted",
              blocked == [True] * 5 and len(guard.refused) == 5, f"{blocked} {guard.refused}")
        try:
            client.dbsize()
            reached = True
        except RuntimeError:
            reached = False
        except Exception:  # noqa: BLE001 - connection refused: the guard let it through, as intended
            reached = True
        check("DBSIZE is let through", reached)
    finally:
        guard.remove()

    print("\n== a full --execute run, outside world stubbed ==")
    stores: dict = {}
    emb = H.Embedder([t for _, t in F.PAGES], [F.Q_QUANTITIES, F.Q_CRITICISM, F.Q_RANKING])

    class Store(H.FakeStore):
        def upsert(self, points):
            for p in points:
                self.add(p.id, p.vector, p.payload)
            return len(points)

    up_retrieval.session_store = lambda cfg, sid: stores.setdefault(sid, Store())
    up_retrieval.session_embed_fn = lambda cfg: emb.many
    import app.uploads.pipeline as pipeline
    pipeline.session_store, pipeline.session_embed_fn = up_retrieval.session_store, up_retrieval.session_embed_fn
    import training.rag.retrieval as rag_retrieval
    from app.agents.core.researcher import Retriever
    rag_retrieval.make_retriever = lambda cfg, embed_fn=None: Retriever()
    script = {"answers": {"total number of music zones": F.QUANTITIES_ANSWER,
                          "The document quantities are correct": "Understood; that response should not have shown budget figures.",
                          "three individual budget line items": F.wrong_production_shape()}, "side_effect": None}

    def complete_meta(client, prompt, **kw):
        if script["side_effect"]:
            script["side_effect"]()
        text = next((a for k, a in script["answers"].items() if f"STEP: " in prompt and k in prompt.split("STEP: ", 1)[1][:400]),
                    "No scripted answer.")
        return CompletionResult(text=text, finish_reason="stop", empty=False, truncated=False)

    core_base.LLMClient.complete_meta = complete_meta
    root = uploads_root({"_project_root": str(HERE.parents[1])})
    existing = set(p.name for p in root.iterdir()) if root.is_dir() else set()

    code, text = run("--execute", *base_args, "--criteria", criteria())
    results = sorted(out.glob("real-model-gate-*.json"))
    data = json.loads(results[-1].read_text()) if results else {}
    cases = {c["id"]: c for c in data.get("cases", [])}
    check("exit 0 and RESULT: PASS (4 of 4)", code == 0 and "RESULT: PASS (4 of 4)" in text, text[-1500:])
    check("the real ingest ran: every page indexed from its text layer, none by OCR",
          data.get("ingest", {}).get("sheets_indexed") == 5 and data["ingest"]["sheets_via_text_layer"] == 5
          and data["ingest"]["sheets_via_ocr"] == 0 and data["ingest"]["state"] == "complete", data.get("ingest"))
    check("the scripted wrong ranking was replaced by the computed one, and the record says so",
          cases.get("rank", {}).get("evidence_outcome") == "replaced" and "Lighting Control" not in cases["rank"]["answer"]
          and cases["rank"]["verdict"] == "PASS", cases.get("rank"))
    check("the follow-up ran as its own job on the same session (same session id, only its own text)",
          cases["crit"]["parameters"] == cases["q"]["parameters"] and cases["crit"]["parameters"]["session_id"] == data["session_id"]
          and data["session_id"].startswith("conv-gate"))
    check("the password case ran with no session, no sources and no model call",
          "session_id" not in cases["pw"]["parameters"] and cases["pw"]["sources"] == [] and data["model_calls"] == 2,
          f"{cases['pw']['parameters']} calls={data.get('model_calls')}")
    check("each case records prompt, answer, review flag, citations, evidence line, latency and verdict",
          all({"prompt", "answer", "requires_human_review", "citations", "evidence", "latency_s", "verdict", "failures",
               "provenance_summary"} <= set(c) for c in cases.values()))
    check("the JSON names the module files it imported from this tree, and a readable summary sits beside it",
          data["imported_from"]["app.agents.core.executor"].startswith(str(HERE.parents[1]))
          and results[-1].with_suffix("").with_suffix(".summary.txt").is_file())
    check("the temporary session is gone (spool, manifest, store) and nothing else in the uploads area changed",
          not (root / data["session_id"]).exists() and (set(p.name for p in root.iterdir()) if root.is_dir() else set()) == existing
          and data["cleanup_problems"] == [] and data["redis_refused"] == 0)

    code, text = run("--execute", *base_args, "--only", "rank,pw", "--criteria", criteria())
    only = json.loads(sorted(out.glob("real-model-gate-*.json"), key=lambda p: p.stat().st_mtime)[-1].read_text())
    check("--only runs just the named cases", code == 0 and [c["id"] for c in only["cases"]] == ["rank", "pw"], text[-300:])
    check("--only with an unknown id is refused", run("--execute", *base_args, "--only", "zz", "--criteria", criteria())[0] == 2)

    failing = criteria([{"id": "rank", "mode": "knowledge_qa", "prompt": F.Q_RANKING,
                         "expect": {"must_contain": ["Lighting Control System"], "evidence_outcome_any": ["verified"]}}])
    code, text = run("--execute", *base_args, "--criteria", failing)
    check("a failed criterion -> exit 1, the failing detail printed, session still cleaned up",
          code == 1 and "RESULT: FAIL (1 of 1: rank)" in text and "FAILED: must_contain" in text
          and "FAILED: evidence_outcome_any" in text and not any(root.glob("conv-gate*")), text[-700:])
    check("an earlier result file is never overwritten (each run writes new, exclusively created files)",
          len(list(out.glob("real-model-gate-*.json"))) == 3 and results[-1].read_text() == json.dumps(data, default=str, indent=2, ensure_ascii=False))

    code, text = run("--execute", *base_args, "--max-model-calls", "1", "--criteria", criteria())
    check("model-call budget reached -> stops, exit 2, remaining cases reported NOT RUN, session cleaned up",
          code == 2 and "model-call budget of 1 reached" in text and "NOT RUN" in text and not any(root.glob("conv-gate*")),
          text[-600:])

    def touch_queue():
        try:
            redis.Redis.from_url("redis://127.0.0.1:1").lpush("alis:queue", "x")
        except RuntimeError:
            pass

    script["side_effect"] = touch_queue
    code, text = run("--execute", *base_args, "--criteria", criteria())
    script["side_effect"] = None
    check("any Redis command from this process -> exit 2 (cleanup not verified), even if every case passed",
          code == 2 and "attempted Redis command(s): ['LPUSH']" in text, text[-500:])

    real_drop = sessions.drop
    sessions.drop = lambda cfg, sid: False
    try:
        code, text = run("--execute", *base_args, "--criteria", criteria())
    finally:
        sessions.drop = real_drop
    left = list(root.glob("conv-gate*"))
    check("a session that is not removed -> exit 2 with 'temporary spool directory still present'",
          code == 2 and "temporary spool directory still present" in text and len(left) == 1, text[-400:])
    for p in left:
        real_drop({"_project_root": str(HERE.parents[1]), "vector_store_backend": "stub"}, p.name)

    snap = G.snapshot
    calls = {"n": 0}

    def drifting(cfg):
        calls["n"] += 1
        s = snap(cfg)
        if calls["n"] > 1:
            s["curated_points"] += 1
            s["collections"] = s["collections"] + ["alis_session_conv-leftover"]
        return s

    G.snapshot = drifting
    code, text = run("--execute", *base_args, "--criteria", criteria())
    G.snapshot = snap
    check("curated point count or collection list changed -> exit 2",
          code == 2 and "curated point count changed" in text and "vector collections changed" in text, text[-500:])

    if root.is_dir() and not any(root.iterdir()):
        root.rmdir()
        if not any(root.parent.iterdir()):
            root.parent.rmdir()
    shutil.rmtree(tmp, ignore_errors=True)
    total = len(PASSED) + len(FAILED)
    print(f"\n{'FAIL' if FAILED else 'PASS'}: test_real_model_gate ({len(PASSED)}/{total} passed, {len(FAILED)} failed)")
    return 1 if FAILED else 0


if __name__ == "__main__":      # the ingest pipeline starts worker processes: keep the body out of import time
    sys.exit(main())
