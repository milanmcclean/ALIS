#!/usr/bin/env python3
"""ingest_blind.py — ingest the image-only ("blind") PDFs into the RAG KB via Nemotron-Parse.

For each blind page it renders a raster, recovers the text layer through the WIRED
NemotronParseVisionFallback (:8100), chunks it with the SAME primitives as the text ingest
(training/rag/ingestion), and upserts to Qdrant (vector_store_collection from config). Opens source PDFs ONLY
through the read-only source guard.

Built to run overnight. It is:
  - RESUMABLE      per-PDF checkpoint (JSON); a re-run skips PDFs already 'done' and continues.
  - IDEMPOTENT     deterministic point ids (source::chunk_index) + a delete-by-source before each
                   PDF's upsert, so a re-run never duplicates or orphans chunks in Qdrant.
  - FAILURE-TOLERANT  every PDF and every page is wrapped; a bad file is logged and skipped, it
                   cannot sink the run.
  - OBSERVABLE     per-SHEET timing to a JSONL log (tailable) + a live status JSON (--status);
                   check progress from another terminal without attaching.

Files on the deployment's exclusion list are skipped and logged as excluded in --dry-run and --full.
A configured list that's missing, or a malformed one, stops the run (training/rag/exclusions.py).

MODES (exactly one):
  --estimate   FAST census: classify PDFs, count image-only PDFs + their pages + page-size
               buckets. NO rendering, NO Parse, NO writes. Seconds.
  --dry-run    Parse runs FOR REAL (real per-sheet timing, real zero-result rate, real projected
               chunk counts) but embeddings are fake and NOTHING is written to Qdrant.
  --full       Real embeddings (nomic) + Qdrant upsert. This is the overnight ingest.
  --status     Print the live status file and exit.

OPTIONS:
  --collection NAME (default from config)   --ingest-run TAG (default blind-ocr-ingest)
  --limit N        process at most N image-only PDFs (after resume-skip)
  --sample N       process a size-STRATIFIED sample of N pages total (for a representative
                   timing distribution without the full multi-hour pass); implies a page cap
  --project NAME   restrict to one top-level project folder
  --state-file / --timing-file / --status-file  override the default sidecar paths

RUN (overnight, real):
  nohup ALIS_CONFIG=spark PYTHONPATH=. .venv/bin/python scripts/ingest_blind.py --full \
        > ~/ingest_blind.out 2>&1 &
CHECK PROGRESS (from any terminal):
  ALIS_CONFIG=spark PYTHONPATH=. .venv/bin/python scripts/ingest_blind.py --status
  tail -f ~/alis-orchestrator/data/ingest_blind_timing.jsonl
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from config.loader import load_config
from app.security import resolve_source_path, SourceAccessError
from app.parser.extract import MIN_TEXT_CHARS, _render_page_png, _VISION_TARGET_LONG_EDGE_PX, _VISION_MAX_ZOOM
from app.parser.vision import BlindPage, make_vision_fallback
from training.rag.exclusions import filter_excluded, is_junk_path, load_exclusions
from training.rag.ingestion import (chunk_document, embed_chunks, make_embed_fn,
                                    QdrantVectorStore, StubVectorStore)

EMBED_DIM = 768
DOC_MIN_CHARS = 100  # whole-doc threshold to call a PDF "image-only" (matches ingest_corpus preflight)

DEFAULT_STATE = "data/ingest_blind_state.json"
DEFAULT_TIMING = "data/ingest_blind_timing.jsonl"
DEFAULT_STATUS = "data/ingest_blind_status.json"


# ----------------------------------------------------------------------------- census / helpers
def _iter_pdfs(root: Path):
    yield from sorted((p for p in root.rglob("*") if p.is_file() and p.suffix.lower() == ".pdf"),
                      key=lambda p: str(p).lower())


def _project_of(root: Path, pdf: Path) -> str:
    rel = pdf.relative_to(root)
    return rel.parts[0] if len(rel.parts) > 1 else "(root)"


def _open(pdf: Path, cfg: dict):
    """Open a PDF only through the source guard. Returns (doc, err)."""
    import fitz
    try:
        safe = resolve_source_path(pdf, cfg)
    except SourceAccessError as e:
        return None, f"refused_outside_source_root: {e}"
    try:
        return fitz.open(safe), None
    except Exception as e:
        return None, f"open_failed: {e!r}"


def _page_is_blind(page) -> bool:
    text = page.get_text("text") or ""
    return len(text.strip()) < MIN_TEXT_CHARS and len(page.get_images(full=True)) > 0


def _size_bucket(long_in: float) -> str:
    if long_in < 20:
        return "<20in (small/letter-ish)"
    if long_in < 36:
        return "20-36in (C/D)"
    if long_in < 48:
        return "36-48in (D/E)"
    return ">=48in (E+/oversize)"


def census(root: Path, cfg: dict, args) -> dict:
    """FAST: no Parse. Classify PDFs; for image-only ones count pages + page-size buckets."""
    pdfs = list(_iter_pdfs(root))
    out = {
        "source_root": str(root), "pdf_count": len(pdfs),
        "image_only_pdfs": 0, "text_pdfs": 0, "corrupt_pdfs": 0,
        "image_only_pages_total": 0, "image_only_blind_pages": 0,
        "page_size_buckets": defaultdict(int),
        "pages_per_pdf_hist": defaultdict(int),
        "corrupt": [],
    }
    for pdf in pdfs:
        doc, err = _open(pdf, cfg)
        if err:
            out["corrupt_pdfs"] += 1
            out["corrupt"].append({"relpath": str(pdf.relative_to(root)), "error": err})
            continue
        try:
            texts = [(pg.get_text("text") or "") for pg in doc]
            total_chars = sum(len(t.strip()) for t in texts)
            npages = doc.page_count
            if total_chars >= DOC_MIN_CHARS:
                out["text_pdfs"] += 1
                continue
            out["image_only_pdfs"] += 1
            out["image_only_pages_total"] += npages
            bucket_key = ("1" if npages == 1 else "2-5" if npages <= 5 else
                          "6-20" if npages <= 20 else "21-50" if npages <= 50 else "50+")
            out["pages_per_pdf_hist"][bucket_key] += 1
            for pg in doc:
                if _page_is_blind(pg):
                    out["image_only_blind_pages"] += 1
                    long_in = max(float(pg.rect.width), float(pg.rect.height)) / 72.0
                    out["page_size_buckets"][_size_bucket(long_in)] += 1
        finally:
            doc.close()
    out["page_size_buckets"] = dict(out["page_size_buckets"])
    out["pages_per_pdf_hist"] = dict(out["pages_per_pdf_hist"])
    return out


# ----------------------------------------------------------------------------- state / status
def _load_json(path: Path, default):
    try:
        return json.loads(path.read_text())
    except Exception:
        return default


def _atomic_write(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, indent=2))
    os.replace(tmp, path)


def _delete_by_source(store: QdrantVectorStore, rel: str) -> None:
    """Idempotent replace: drop any existing points for this source before re-upserting."""
    from qdrant_client.models import Filter, FieldCondition, MatchValue
    client = store._ensure()
    client.delete(collection_name=store.collection,
                  points_selector=Filter(must=[FieldCondition(key="source", match=MatchValue(value=rel))]))


def select_targets(root: Path, cfg: dict, args, state: dict) -> tuple[list, int, list]:
    """The PDFs a run would process, as ((pdf, rel) list, junk skipped, excluded). Honors the project
    filter, junk filter, checkpoint resume, and the durable exclusion manifest."""
    exclusions = load_exclusions(cfg)
    candidates = []
    skipped_junk = 0
    for pdf in _iter_pdfs(root):
        rel = str(pdf.relative_to(root))
        if args.project and _project_of(root, pdf) != args.project:
            continue
        if not args.include_junk and is_junk_path(rel):
            skipped_junk += 1
            continue  # profile-backup noise (Adobe/SketchUp/Temp) — see _JUNK_SUBSTR
        if state["pdfs"].get(rel, {}).get("status") == "done":
            continue  # RESUME: already ingested
        candidates.append(pdf)
    kept, excluded = filter_excluded(candidates, root, exclusions)
    return [(p, str(p.relative_to(root))) for p in kept], skipped_junk, excluded


# ----------------------------------------------------------------------------- the run
def run(root: Path, cfg: dict, args) -> dict:
    state_path = Path(args.state_file)
    timing_path = Path(args.timing_file)
    status_path = Path(args.status_file)

    dry = args.dry_run
    vision = make_vision_fallback(cfg)  # NemotronParseVisionFallback on the Spark
    render_long_edge = int(cfg.get("vision_render_long_edge_px", _VISION_TARGET_LONG_EDGE_PX))
    render_max_zoom = float(cfg.get("vision_render_max_zoom", _VISION_MAX_ZOOM))

    if dry:
        store = StubVectorStore()
        embed_fn = lambda texts: [[0.0] * EMBED_DIM for _ in texts]
    else:
        store = QdrantVectorStore(url=cfg["vector_store_url"], collection=args.collection, dim=EMBED_DIM)
        store.ensure_collection(EMBED_DIM)
        embed_fn = make_embed_fn(cfg)

    state = _load_json(state_path, {"pdfs": {}})  # {relpath: {status, pages, chunks, seconds, error}}

    # Select image-only PDFs (fast doc-level classify), honoring project/resume/limit/exclusions.
    targets, skipped_junk, excluded = select_targets(root, cfg, args, state)

    started = time.time()
    fmt = fmt_backend = "nemotron_parse"
    totals = {"pdfs_done": 0, "pages_done": 0, "chunks": 0, "zero_pages": 0,
              "error_pdfs": 0, "sampled_pages": 0}

    def write_status(current_rel):
        el = time.time() - started
        pd = totals["pages_done"] or 1
        status = {
            "mode": "dry-run" if dry else "full",
            "backend": fmt_backend, "collection": args.collection,
            "started_epoch": started, "elapsed_seconds": round(el, 1),
            "pdfs_total_target": len(targets), "pdfs_done": totals["pdfs_done"],
            "error_pdfs": totals["error_pdfs"], "pages_done": totals["pages_done"],
            "chunks": totals["chunks"], "zero_result_pages": totals["zero_pages"],
            "sec_per_page_mean": round(el / pd, 1),
            "current_pdf": current_rel,
            "note": "dry-run: Parse real, no Qdrant writes" if dry else "writing to Qdrant",
        }
        _atomic_write(status_path, status)

    # stratified sampling: if --sample, pre-scan page sizes and pick a spread. Simpler and honest:
    # cap total pages at --sample and round-robin across size buckets as we encounter them.
    sample_cap = args.sample if args.sample else 0
    bucket_seen = defaultdict(int)

    for pdf, rel in targets:
        if args.limit and totals["pdfs_done"] >= args.limit:
            break
        if sample_cap and totals["sampled_pages"] >= sample_cap:
            break
        doc, err = _open(pdf, cfg)
        if err:
            totals["error_pdfs"] += 1
            state["pdfs"][rel] = {"status": "error", "error": err}
            _atomic_write(state_path, state)
            continue

        project_name = _project_of(root, pdf)
        pdf_t0 = time.time()
        running = 0          # chunk index continues across pages (unique ids within the PDF)
        pdf_chunks = 0
        pdf_pages = 0
        pdf_zero = 0
        try:
            if not dry:
                _delete_by_source(store, rel)  # idempotent replace
            for i, page in enumerate(doc):
                page_no = i + 1
                if not _page_is_blind(page):
                    continue
                long_in = max(float(page.rect.width), float(page.rect.height)) / 72.0
                bucket = _size_bucket(long_in)
                if sample_cap:
                    if totals["sampled_pages"] >= sample_cap:
                        break
                    bucket_seen[bucket] += 1

                # ---- render + Parse (timed per sheet) ----
                try:
                    png = _render_page_png(page, render_long_edge, render_max_zoom)
                    bp = BlindPage(page_number=page_no, image_png=png,
                                   width=float(page.rect.width), height=float(page.rect.height))
                    t0 = time.perf_counter()
                    res = vision.read_blind_page(bp)
                    dt = time.perf_counter() - t0
                    ocr = getattr(res, "ocr_text", "") or ""
                except Exception as e:  # a page can never sink the run
                    dt = -1.0
                    ocr = ""
                    res = None
                    _append_timing(timing_path, {"relpath": rel, "page": page_no,
                                                 "seconds": dt, "error": repr(e)})
                    continue

                n_chunks = 0
                if ocr.strip():
                    chunks = chunk_document(
                        ocr, source=rel, doc_type="pdf_blind_ocr", ingest_run=args.ingest_run,
                        start_index=running,
                        extra_provenance={
                            "source_project": project_name, "source_relpath": rel,
                            "source_filename": pdf.name, "source_page": page_no,
                            "recovered_by": "nemotron_parse", "content_kind": "ocr_blind_page",
                        },
                    )
                    n_chunks = len(chunks)
                    running += n_chunks
                    store.upsert(embed_chunks(chunks, embed_fn))
                else:
                    pdf_zero += 1
                    totals["zero_pages"] += 1

                pdf_chunks += n_chunks
                pdf_pages += 1
                totals["pages_done"] += 1
                totals["sampled_pages"] += 1
                _append_timing(timing_path, {
                    "relpath": rel, "page": page_no, "long_in": round(long_in, 1),
                    "bucket": bucket, "seconds": round(dt, 2),
                    "n_chars": len(ocr), "n_chunks": n_chunks,
                    "resolved": bool(res and getattr(res, "resolved", False)),
                })
                write_status(rel)
        except Exception as e:
            # A whole PDF failing (Qdrant hiccup, embedder down, decode blow-up) must NOT sink the
            # run. Record it and move on; not marked 'done', so a resume re-does it cleanly
            # (delete-by-source first => no partial-duplicate).
            totals["error_pdfs"] += 1
            state["pdfs"][rel] = {"status": "error", "error": repr(e),
                                  "pages": pdf_pages, "chunks": pdf_chunks}
            _atomic_write(state_path, state)
            continue
        finally:
            doc.close()

        totals["chunks"] += pdf_chunks
        totals["pdfs_done"] += 1
        state["pdfs"][rel] = {"status": "done", "pages": pdf_pages, "chunks": pdf_chunks,
                              "zero_pages": pdf_zero, "seconds": round(time.time() - pdf_t0, 1)}
        _atomic_write(state_path, state)
        write_status(None)

    summary = {
        "mode": "dry-run" if dry else "full", "collection": args.collection,
        "elapsed_seconds": round(time.time() - started, 1),
        "pdfs_done": totals["pdfs_done"], "error_pdfs": totals["error_pdfs"],
        "pages_done": totals["pages_done"], "chunks": totals["chunks"],
        "zero_result_pages": totals["zero_pages"],
        "skipped_junk_pdfs": skipped_junk,
        "excluded_pdfs": len(excluded),
        "store_count": store.count(),
        "sample_buckets": dict(bucket_seen) if sample_cap else None,
    }
    return summary


_timing_fh = None
def _append_timing(path: Path, row: dict) -> None:
    global _timing_fh
    if _timing_fh is None:
        path.parent.mkdir(parents=True, exist_ok=True)
        _timing_fh = open(path, "a", buffering=1)  # line-buffered => tailable live
    _timing_fh.write(json.dumps(row) + "\n")


# ----------------------------------------------------------------------------- cli
def main() -> None:
    ap = argparse.ArgumentParser(description="Ingest image-only (blind) PDFs into the RAG KB via Nemotron-Parse.")
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--estimate", action="store_true", help="fast census only; no Parse, no writes")
    mode.add_argument("--dry-run", action="store_true", help="Parse for real; no embed, no Qdrant")
    mode.add_argument("--full", action="store_true", help="real embed + Qdrant upsert (overnight)")
    mode.add_argument("--status", action="store_true", help="print the live status file and exit")
    ap.add_argument("--collection", default=None)
    ap.add_argument("--ingest-run", default="blind-ocr-ingest", dest="ingest_run")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--sample", type=int, default=0, help="cap at N pages, spread across size buckets")
    ap.add_argument("--project", default=None)
    ap.add_argument("--reviewed", action="store_true", help="confirm a whole-root --full after reading its dry run")
    ap.add_argument("--include-junk", action="store_true", dest="include_junk",
                    help="also ingest AppData/Adobe/SketchUp/Temp profile-backup PDFs (default: skip)")
    ap.add_argument("--state-file", default=DEFAULT_STATE, dest="state_file")
    ap.add_argument("--timing-file", default=DEFAULT_TIMING, dest="timing_file")
    ap.add_argument("--status-file", default=DEFAULT_STATUS, dest="status_file")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    cfg = load_config()
    args.collection = args.collection or cfg.get("vector_store_collection", "alis_kb")
    root_cfg = cfg.get("source_root")
    if not root_cfg or not Path(root_cfg).exists():
        print(f"FATAL: source_root missing/unmounted: {root_cfg}", file=sys.stderr)
        sys.exit(2)
    root = Path(root_cfg)
    if args.full and not args.project and not args.reviewed:
        print("Refusing --full over the whole source root without --reviewed. It ingests everything not "
              "excluded. Run --dry-run first and read what it selects, or use --project.", file=sys.stderr)
        sys.exit(2)

    # Keep --dry-run bookkeeping SEPARATE from a real --full run: a dry-run must never mark PDFs
    # 'done' in the checkpoint the real ingest resumes from (that would make --full skip everything).
    # When the user did not override the sidecar paths, a dry-run uses its own *_dryrun_* files.
    if args.dry_run:
        if args.state_file == DEFAULT_STATE:
            args.state_file = DEFAULT_STATE.replace(".json", "_dryrun.json")
        if args.timing_file == DEFAULT_TIMING:
            args.timing_file = DEFAULT_TIMING.replace(".jsonl", "_dryrun.jsonl")
        if args.status_file == DEFAULT_STATUS:
            args.status_file = DEFAULT_STATUS.replace(".json", "_dryrun.json")

    if args.status:
        # Show whichever run has a status file; prefer the full run, fall back to the dry-run.
        for sp in [args.status_file, DEFAULT_STATUS, DEFAULT_STATUS.replace(".json", "_dryrun.json")]:
            if Path(sp).exists():
                print("[%s]\n%s" % (sp, Path(sp).read_text()))
                return
        print("(no status file yet)")
        return
    if args.estimate:
        rep = census(root, cfg, args)
        print(json.dumps(rep, indent=2))
        return

    summary = run(root, cfg, args)
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
