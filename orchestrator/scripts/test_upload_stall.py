"""test_upload_stall.py: a file that stalls extraction can't hold up the ingest lane.

Uses a real PDF with junk after its end, which makes pdfplumber's parser take minutes, so the real worker
processes really do stall. Nothing is mocked but the OCR model and the index. No live services.

PASS criteria:
  - With the second look's limit in force, the slow sheet goes on to OCR, and the set finishes quickly.
  - When no sheet finishes within the stall limit, the workers are killed, the stuck sheet is reported,
    and the rest of the set is kept.
  - Discarding an upload mid-read kills its workers within seconds.
"""
import multiprocessing
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.uploads import policy, sessions  # noqa: E402
from app.uploads.pipeline import UploadCancelled, UploadPipeline  # noqa: E402
from schemas.common import ModelTier  # noqa: E402
from schemas.jobs import ApplicationType, Job, JobInput  # noqa: E402

PASS = True
JUNK_MB = 128


def check(label, ok, detail=""):
    global PASS
    PASS = PASS and bool(ok)
    print(f"  [{'PASS' if ok else 'FAIL'}] {label}" + (f": {detail}" if detail else ""), flush=True)


class Vision:
    def read_blind_page(self, page):
        return SimpleNamespace(resolved=True, ocr_text="SKYLIGHT CURB DETAIL read by OCR. " * 4, note="",
                               fields={}, spaces=[], title_block={}, callouts=[], confidence=0.9)


def workers_gone(seconds=15):
    deadline = time.time() + seconds
    while multiprocessing.active_children() and time.time() < deadline:
        time.sleep(0.1)
    return not multiprocessing.active_children()


def job_for(cfg, source, sid, upload_id):
    folder = policy.uploads_root(cfg) / sid / upload_id
    folder.mkdir(parents=True, exist_ok=True)
    spooled = folder / source.name
    shutil.copyfile(source, spooled)
    now = datetime.now(timezone.utc)
    job = Job(job_id=f"doc-{upload_id}", application=ApplicationType.document_ingest, model_tier=ModelTier.everyday,
              created_at=now, updated_at=now, input=JobInput(files=[str(spooled)], parameters={
                  "session_id": sid, "upload_id": upload_id, "filename": source.name, "kind": "pdf", "sha256": "0" * 64}))
    sessions.add_upload(cfg, SimpleNamespace(session_id=sid, upload_id=upload_id, filename=source.name, kind="pdf",
                                             path=spooled, size=spooled.stat().st_size, sha256="0" * 64), job.job_id)
    return job, spooled


def states(pipe):
    return {r["page"]: r["state"] for r in pipe.sheets.values()}


def main() -> int:
    print("=== test_upload_stall ===")
    tmp = Path(tempfile.mkdtemp(prefix="alis-stall-test-"))
    base = {"environment": "stalltest", "embedding_backend": "hash", "embedding_dim": 768, "vector_store_backend": "stub",
            "vision_backend": "stub", "rag_min_score": 0.05, "paths": {"uploads": str(tmp / "spool")}}
    try:
        sample = tmp / "sample.pdf"
        subprocess.run([sys.executable, str(ROOT / "scripts" / "make_sample_document.py"), str(sample)], check=True,
                       capture_output=True)
        slow = tmp / "slow.pdf"
        with open(slow, "wb") as f:
            f.write(sample.read_bytes())
            f.truncate(JUNK_MB * 1024 ** 2)

        print("[1] the second look runs out of time, and the sheet goes to OCR")
        cfg = {**base, "upload": {"vllm_guard_endpoint": "", "extract_workers": 2, "text_recheck_timeout_s": 1}}
        job, _ = job_for(cfg, slow, "conv-stallrecheck01", "up-recheck")
        pipe = UploadPipeline(cfg, job, on_progress=lambda: None, vision=Vision())
        started = time.time()
        pipe.run()
        took = time.time() - started
        check("the set finishes well before the parser would", took < 60, f"{took:.0f}s")
        check("every sheet is indexed", set(states(pipe).values()) == {"indexed"}, str(states(pipe)))
        check("the slow sheet was read by OCR", pipe.summary.sheets_via_vision == 1)
        check("no worker is left", workers_gone())

        print("[2] nothing finishes within the stall limit")
        cfg = {**base, "upload": {"vllm_guard_endpoint": "", "extract_workers": 2, "text_recheck_timeout_s": 9999,
                                  "extract_stall_timeout_s": 3}}
        job, _ = job_for(cfg, slow, "conv-stalllimit0001", "up-stall")
        pipe = UploadPipeline(cfg, job, on_progress=lambda: None, vision=Vision())
        started = time.time()
        pipe.run()
        took = time.time() - started
        rows = states(pipe)
        stuck = [p for p, s in rows.items() if s == "failed"]
        check("it's stopped, not waited out", took < 60, f"{took:.0f}s")
        check("the stuck sheet is reported", stuck == [5], str(rows))
        check("with the reason", "took too long" in pipe.sheets[5]["note"], pipe.sheets[5]["note"])
        check("the other sheets are kept", sum(s == "indexed" for s in rows.values()) == 4, str(rows))
        check("the workers are gone", workers_gone())

        print("[3] discarding an upload mid-read")
        cfg = {**base, "upload": {"vllm_guard_endpoint": "", "extract_workers": 2, "text_recheck_timeout_s": 9999,
                                  "extract_stall_timeout_s": 9999}}
        job, spooled = job_for(cfg, slow, "conv-stallcancel001", "up-cancel")
        pipe = UploadPipeline(cfg, job, on_progress=lambda: None, vision=Vision())
        outcome = {}

        def run():
            try:
                pipe.run()
                outcome["result"] = "finished"
            except UploadCancelled:
                outcome["result"] = "cancelled"

        thread = threading.Thread(target=run)
        thread.start()
        time.sleep(4)
        check("it's still reading when discarded", thread.is_alive() and bool(multiprocessing.active_children()))
        started = time.time()
        spooled.unlink()
        thread.join(30)
        check("the run ends within seconds", not thread.is_alive() and time.time() - started < 15,
              f"{time.time() - started:.1f}s")
        check("as cancelled", outcome.get("result") == "cancelled", str(outcome))
        check("and its workers are gone", workers_gone())
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print(f"\n=== test_upload_stall: {'PASS' if PASS else 'FAIL'} ===")
    return 0 if PASS else 1


if __name__ == "__main__":
    raise SystemExit(main())
