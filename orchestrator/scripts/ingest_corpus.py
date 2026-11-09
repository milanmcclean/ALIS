#!/usr/bin/env python3
"""ingest_corpus.py — preflight and ingest the organization's PDF corpus into the RAG knowledge base.

Every source document is opened ONLY through resolve_source_path (Layer-2 read-only confinement)
against the READ-ONLY-mounted source_root, so ingestion physically cannot escape or write the organization's
files. It reuses the tested primitives in training/rag/ingestion.py (chunk_document / embed_chunks /
QdrantVectorStore) — this file only walks the corpus, extracts text, and stamps structured provenance.

Modes (exactly one):
  --preflight          Classify every PDF under source_root as text-bearing / image-only / corrupt,
                       with a per-project breakdown. NO embedding, NO writes to Qdrant.
  --project "<NAME>"   Ingest one top-level project folder's text-bearing PDFs.
  --full               Ingest every text-bearing PDF under source_root.

Options:
  --collection NAME    Qdrant collection (default: vector_store_collection from config).
  --min-chars N        Per-page readable-text threshold (default 40); pages below it are skipped.
  --doc-min-chars N    Whole-document threshold to call a PDF text-bearing (default 100).
  --limit N            Process at most N PDFs (bounded first runs).
  --dry-run            Ingest into an in-memory StubVectorStore + fake embeddings (no live services).
  --ingest-run TAG     Provenance ingest-run tag (default: corpus-ingest).
  --include-junk       Also take application data, temp files, and recycle bins (skipped by default).
  --reviewed           Required for a real --full, after reading its --dry-run.
  --json               Emit the machine-readable report to stdout.

Files on the deployment's exclusion list are skipped and logged as excluded on every ingest, including
--dry-run. A configured list that's missing, or a malformed one, stops the ingest (training/rag/exclusions.py).

Run:  ALIS_CONFIG=spark ~/alis-orchestrator/.venv/bin/python scripts/ingest_corpus.py --preflight
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from config.loader import load_config
from app.security import resolve_source_path, SourceAccessError

# Per-page threshold: fewer real characters than this => the page has no usable text layer.
DEFAULT_PAGE_MIN_CHARS = 40
# Whole-document threshold to classify a PDF "text-bearing" at preflight.
DEFAULT_DOC_MIN_CHARS = 100
EMBED_DIM = 768  # nomic-embed-text; must match the Qdrant collection dim.


def _iter_pdfs(root: Path):
    """Yield every *.pdf under root (case-insensitive), sorted, for deterministic runs."""
    yield from sorted(
        (p for p in root.rglob("*") if p.is_file() and p.suffix.lower() == ".pdf"),
        key=lambda p: str(p).lower(),
    )


def _project_of(root: Path, pdf: Path) -> str:
    """Top-level folder under source_root — the legible project a document belongs to."""
    rel = pdf.relative_to(root)
    return rel.parts[0] if len(rel.parts) > 1 else "(root)"


def _read_pdf_pages(pdf_path: Path, cfg: dict):
    """Return (pages_text: list[str], error: str|None). Opens ONLY through the source guard."""
    import fitz  # PyMuPDF
    try:
        safe = resolve_source_path(pdf_path, cfg)  # HARD confinement; raises if outside source_root
    except SourceAccessError as e:
        return None, f"refused_outside_source_root: {e}"
    try:
        doc = fitz.open(safe)
    except Exception as e:  # corrupt / password / not a real PDF
        return None, f"open_failed: {e!r}"
    try:
        pages = [(page.get_text("text") or "") for page in doc]
    except Exception as e:
        return None, f"read_failed: {e!r}"
    finally:
        doc.close()
    return pages, None


def classify(pdf_path: Path, root: Path, cfg: dict, doc_min_chars: int) -> dict:
    """Read a PDF and bucket it: text / image_only / corrupt. Never guesses — real chars only."""
    rel = str(pdf_path.relative_to(root))
    project = _project_of(root, pdf_path)
    pages, err = _read_pdf_pages(pdf_path, cfg)
    if err is not None:
        return {"relpath": rel, "project": project, "klass": "corrupt",
                "text_chars": 0, "pages": 0, "error": err}
    total_chars = sum(len(t.strip()) for t in pages)
    klass = "text" if total_chars >= doc_min_chars else "image_only"
    return {"relpath": rel, "project": project, "klass": klass,
            "text_chars": total_chars, "pages": len(pages), "error": None}


def preflight(root: Path, cfg: dict, args) -> tuple[dict, list]:
    pdfs = list(_iter_pdfs(root))
    if args.limit:
        pdfs = pdfs[:args.limit]
    rows = [classify(p, root, cfg, args.doc_min_chars) for p in pdfs]

    per_project = defaultdict(lambda: {"pdfs": 0, "text": 0, "image_only": 0, "corrupt": 0})
    totals = {"text": 0, "image_only": 0, "corrupt": 0}
    for r in rows:
        per_project[r["project"]]["pdfs"] += 1
        per_project[r["project"]][r["klass"]] += 1
        totals[r["klass"]] += 1
    report = {
        "mode": "preflight",
        "source_root": str(root),
        "pdf_count": len(rows),
        "totals": totals,
        "per_project": {k: dict(v) for k, v in sorted(per_project.items())},
        "text_bearing_samples": [r["relpath"] for r in rows if r["klass"] == "text"][:10],
        "corrupt_files": [{"relpath": r["relpath"], "error": r["error"]}
                          for r in rows if r["klass"] == "corrupt"],
    }
    return report, rows


def _make_store(cfg: dict, args):
    if args.dry_run:
        from training.rag.ingestion import StubVectorStore
        return StubVectorStore(), "stub"
    from training.rag.ingestion import QdrantVectorStore
    store = QdrantVectorStore(url=cfg["vector_store_url"], collection=args.collection, dim=EMBED_DIM)
    store.ensure_collection(EMBED_DIM)
    return store, "qdrant"


def ingest(root: Path, cfg: dict, args, project: str | None = None) -> dict:
    from training.rag.exclusions import filter_excluded, is_junk_path, load_exclusions
    from training.rag.ingestion import chunk_document, embed_chunks, make_embed_fn
    exclusions = load_exclusions(cfg)  # before touching the store: a bad list stops the ingest here
    store, backend = _make_store(cfg, args)
    embed_fn = (lambda texts: [[0.0] * EMBED_DIM for _ in texts]) if args.dry_run else make_embed_fn(cfg)

    pdfs = list(_iter_pdfs(root))
    if project:
        pdfs = [p for p in pdfs if _project_of(root, p) == project]
    if args.limit:
        pdfs = pdfs[:args.limit]
    seen = len(pdfs)
    junk = 0
    if not args.include_junk:
        kept = [p for p in pdfs if not is_junk_path(str(p.relative_to(root)))]
        junk, pdfs = len(pdfs) - len(kept), kept
    pdfs, excluded = filter_excluded(pdfs, root, exclusions)

    summary = {"mode": "ingest", "backend": backend, "collection": args.collection,
               "project": project or "(all)", "ingest_run": args.ingest_run,
               "pdfs_seen": seen, "pdfs_junk": junk, "pdfs_excluded": len(excluded), "pdfs_ingested": 0,
               "pdfs_skipped_image_only": 0, "pdfs_corrupt": 0,
               "chunks": 0, "points_upserted": 0,
               "files_excluded": excluded, "files_ingested": []}

    for pdf in pdfs:
        rel = str(pdf.relative_to(root))
        pages, err = _read_pdf_pages(pdf, cfg)
        if err is not None:
            summary["pdfs_corrupt"] += 1
            continue
        if sum(len(t.strip()) for t in pages) < args.doc_min_chars:
            summary["pdfs_skipped_image_only"] += 1
            continue
        project_name = _project_of(root, pdf)
        running = 0  # chunk index continues across pages so point ids stay unique within the PDF
        doc_points = 0
        for page_no, ptext in enumerate(pages, start=1):
            if len(ptext.strip()) < args.min_chars:
                continue
            chunks = chunk_document(
                ptext, source=rel, doc_type="pdf", ingest_run=args.ingest_run,
                start_index=running,
                extra_provenance={
                    "source_project": project_name,
                    "source_relpath": rel,
                    "source_filename": pdf.name,
                    "source_page": page_no,
                },
            )
            running += len(chunks)
            doc_points += store.upsert(embed_chunks(chunks, embed_fn))
        summary["chunks"] += running
        summary["points_upserted"] += doc_points
        summary["pdfs_ingested"] += 1
        summary["files_ingested"].append(rel)

    summary["store_count"] = store.count()
    return summary


def _print_preflight(rep: dict) -> None:
    t = rep["totals"]
    n = rep["pdf_count"] or 1
    print(f"=== PREFLIGHT — {rep['pdf_count']} PDFs under {rep['source_root']} ===")
    print(f"  text-bearing : {t['text']:5d}  ({100 * t['text'] / n:.1f}%)")
    print(f"  image-only   : {t['image_only']:5d}  ({100 * t['image_only'] / n:.1f}%)")
    print(f"  corrupt      : {t['corrupt']:5d}  ({100 * t['corrupt'] / n:.1f}%)")
    print("  --- per project ---")
    for proj, c in rep["per_project"].items():
        print(f"    {proj:42s} pdfs={c['pdfs']:4d}  text={c['text']:4d}  "
              f"image={c['image_only']:4d}  corrupt={c['corrupt']:4d}")
    if rep["corrupt_files"]:
        print("  --- unreadable (first 20) ---")
        for cf in rep["corrupt_files"][:20]:
            print(f"    {cf['relpath']}: {cf['error']}")


def main() -> None:
    ap = argparse.ArgumentParser(description="Preflight/ingest the organization PDF corpus into the RAG KB.")
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--preflight", action="store_true", help="classify PDFs only; no writes")
    mode.add_argument("--project", metavar="NAME", help="ingest one top-level project folder")
    mode.add_argument("--full", action="store_true", help="ingest all text-bearing PDFs")
    ap.add_argument("--collection", default=None)
    ap.add_argument("--min-chars", type=int, default=DEFAULT_PAGE_MIN_CHARS, dest="min_chars")
    ap.add_argument("--doc-min-chars", type=int, default=DEFAULT_DOC_MIN_CHARS, dest="doc_min_chars")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--ingest-run", default="corpus-ingest", dest="ingest_run")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--include-junk", action="store_true", dest="include_junk", help="also ingest application data and temp files")
    ap.add_argument("--reviewed", action="store_true", help="confirm a real --full after reading its --dry-run")
    args = ap.parse_args()
    if args.full and not args.dry_run and not args.reviewed:
        print("Refusing --full without --reviewed. It ingests everything not excluded. Run with --dry-run "
              "first and read files_ingested, or use --project.", file=sys.stderr)
        sys.exit(2)

    cfg = load_config()
    args.collection = args.collection or cfg.get("vector_store_collection", "alis_kb")
    root_cfg = cfg.get("source_root")
    if not root_cfg:
        print("FATAL: source_root not configured (fail-closed). Set it in config.<env>.yaml.",
              file=sys.stderr)
        sys.exit(2)
    root = Path(root_cfg)
    if not root.exists():
        print(f"FATAL: source_root does not exist: {root}. Is the read-only mount present?",
              file=sys.stderr)
        sys.exit(2)

    if args.preflight:
        report, _ = preflight(root, cfg, args)
        print(json.dumps(report, indent=2) if args.json else "", end="")
        if not args.json:
            _print_preflight(report)
        return

    summary = ingest(root, cfg, args, project=(None if args.full else args.project))
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
