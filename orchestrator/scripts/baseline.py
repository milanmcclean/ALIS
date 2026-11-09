"""Regression baseline: a lightweight, repeatable confirmation the system works.

Re-run this after any change to catch regressions. It exercises the REAL code paths
that do not need the off-limits service token (HTTP /jobs needs it; these do not):

  A. TIER-RESOLUTION LOGIC (no model) — resolve_tier's dynamic-fallback branch logic with
     residency as a controlled input. The fail-safe guardrail (indeterminate -> fallback, never
     heavy) is the load-bearing invariant; it must never regress.
  B. LIVE TIER-RESOLUTION + LIVE MODEL (in-process) — load the shipped spark config, resolve the
     everyday tier, and make one real completion through LLMClient against whatever that tier
     points at (Ollama :11434 today). Proves the live model path end-to-end without /jobs.
  C. PARSER EXTRACTION vs STORED raw_text — reconstruct per-page OCR text from the Qdrant chunks
     the blind-ingest already produced (no 30-min PDF reparse) and run the never-fabricate
     title-block / space / callout extractors over it. The recovery counts are the regression
     number: downstream extraction must not get WORSE after the vision-crop change (the stored
     text is fixed, so these numbers are a stable guard that the extractor logic still works).

Exit 0 = baseline healthy. Writes a JSON summary to scripts/baseline_results.json for diffing.

Run:  ALIS_CONFIG=spark .venv/bin/python scripts/baseline.py
      ALIS_CONFIG=spark .venv/bin/python scripts/baseline.py --no-live   # skip section B
"""
from __future__ import annotations

import json
import sys
import time
import urllib.request
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.agents.core.base import LLMClient, resolve_tier, tier_probe_endpoint, vllm_resident
from app.parser.extract import (
    _extract_callouts,
    _extract_spaces,
    _extract_title_block,
    _infer_type,
    _sheet_number_near_label,
)
from config.loader import load_config
from schemas.common import ExtractionMethod, ModelTier

QDRANT_URL = "http://localhost:6333"
COLLECTION = "alis_kb"  # overridden from config in main()

results: dict[str, bool] = {}
metrics: dict[str, object] = {}


def check(name: str, cond: bool, detail: str = "") -> None:
    results[name] = bool(cond)
    print(f"   {'OK ' if cond else 'FAIL'}  {name}" + (f"   {detail}" if detail and not cond else ""))


# --------------------------------------------------------------------------------------------
# A. TIER-RESOLUTION LOGIC (controlled residency; no live model)
# --------------------------------------------------------------------------------------------
def section_a_tier_logic() -> None:
    print("\n[A] tier-resolution branch logic (controlled residency)")
    cfg = {
        "model_endpoint": "http://x:8000/v1", "model_name": "heavy-m",
        "model_tiers": {
            "heavy": {"endpoint": "http://x:8000/v1", "model": "heavy-m"},
            "everyday": {
                "endpoint": "http://x:8000/v1", "model": "heavy-m",
                "fallback_endpoint": "http://x:11434/v1", "fallback_model": "fb-m",
            },
            "vision": {"endpoint": "http://x:11434/v1", "model": "vl-m"},
        },
    }
    NEMO = ("http://x:8000/v1", "heavy-m")
    FB = ("http://x:11434/v1", "fb-m")
    check("A.resident_true_selects_primary", resolve_tier(cfg, ModelTier.everyday, resident=True) == NEMO)
    check("A.resident_false_selects_fallback", resolve_tier(cfg, ModelTier.everyday, resident=False) == FB)
    # THE load-bearing guardrail: an indeterminate/absent residency NEVER selects the heavy tier.
    check("A.indeterminate_fails_safe", resolve_tier(cfg, ModelTier.everyday, resident=None) == FB)
    check("A.default_fails_safe", resolve_tier(cfg, ModelTier.everyday) == FB)
    check("A.heavy_static_ignores_residency",
          all(resolve_tier(cfg, ModelTier.heavy, resident=r) == NEMO for r in (True, False, None)))
    check("A.probe_only_for_fallback_tier",
          tier_probe_endpoint(cfg, ModelTier.everyday) == "http://x:8000/v1"
          and tier_probe_endpoint(cfg, ModelTier.heavy) is None)
    check("A.dead_endpoint_reads_indeterminate",
          vllm_resident("http://127.0.0.1:9/v1", timeout=1.0) is None)


# --------------------------------------------------------------------------------------------
# B. LIVE tier-resolution + live model, in-process (no /jobs, no token)
# --------------------------------------------------------------------------------------------
def section_b_live_model(cfg: dict) -> None:
    print("\n[B] live tier-resolution + live model (in-process)")
    probe = tier_probe_endpoint(cfg, ModelTier.everyday)
    resident = vllm_resident(probe) if probe else None
    endpoint, model = resolve_tier(cfg, ModelTier.everyday, resident=resident)
    print(f"       everyday -> endpoint={endpoint}  model={model}  (probe={probe}, resident={resident})")
    metrics["live_everyday_endpoint"] = endpoint
    metrics["live_everyday_model"] = model
    llm = LLMClient(cfg, timeout=60.0)
    t0 = time.time()
    try:
        res = llm.complete_meta(
            "Reply with exactly the word: READY", tier=ModelTier.everyday, max_tokens=64)
    except Exception as e:  # noqa: BLE001
        check("B.live_completion_succeeds", False, repr(e))
        return
    dt = time.time() - t0
    print(f"       completion: finish={res.finish_reason!r} empty={res.empty} "
          f"truncated={res.truncated} {dt:.1f}s  text={res.text[:60]!r}")
    metrics["live_completion_seconds"] = round(dt, 1)
    metrics["live_completion_finish"] = res.finish_reason
    check("B.live_completion_nonempty", not res.empty)
    check("B.live_completion_not_truncated", not res.truncated)


# --------------------------------------------------------------------------------------------
# C. Parser extraction vs stored raw_text (Qdrant blind-OCR chunks)
# --------------------------------------------------------------------------------------------
def _scroll_chunks(limit_total: int = 100000) -> list[dict]:
    """Scroll all payloads from the Qdrant collection (read-only). Returns [] if unreachable."""
    out: list[dict] = []
    offset = None
    while len(out) < limit_total:
        body = {"limit": 256, "with_payload": True, "with_vector": False}
        if offset is not None:
            body["offset"] = offset
        req = urllib.request.Request(
            f"{QDRANT_URL}/collections/{COLLECTION}/points/scroll",
            data=json.dumps(body).encode(), headers={"Content-Type": "application/json"},
            method="POST")
        with urllib.request.urlopen(req, timeout=15) as r:  # noqa: S310 localhost
            d = json.load(r)
        res = d.get("result", {})
        pts = res.get("points", [])
        out.extend(p.get("payload", {}) for p in pts)
        offset = res.get("next_page_offset")
        if not offset or not pts:
            break
    return out


def section_c_extract_stored(cfg: dict) -> None:
    print("\n[C] parser extraction vs stored raw_text (Qdrant blind-OCR chunks)")
    try:
        payloads = _scroll_chunks()
    except Exception as e:  # noqa: BLE001
        check("C.qdrant_reachable", False, repr(e))
        return
    check("C.qdrant_reachable", len(payloads) > 0, f"{len(payloads)} chunks")
    if not payloads:
        return

    # Reconstruct per-(doc,page) OCR text from chunks that were produced by the blind-OCR ingest.
    pages: dict[tuple, list[tuple[int, str]]] = defaultdict(list)
    for pl in payloads:
        if pl.get("content_kind") != "ocr_blind_page":
            continue
        key = (pl.get("source_relpath"), pl.get("source_page"))
        pages[key].append((int(pl.get("source_chunk") or 0), pl.get("text") or ""))
    page_texts = {k: "\n".join(t for _, t in sorted(v)) for k, v in pages.items()}

    n_pages = len(page_texts)
    tb_found = sn_total = sn_near_label = n_spaces = n_callouts = 0
    type_dist: dict[str, int] = defaultdict(int)
    examples: list[dict] = []
    for (relpath, page), text in sorted(page_texts.items(), key=lambda kv: str(kv[0])):
        tb, found = _extract_title_block(text, page or 0, method=ExtractionMethod.vision, conf_scale=0.8)
        sn = tb.sheet_number.value if tb.sheet_number else None
        if found:
            tb_found += 1
        if sn:
            sn_total += 1
            if _sheet_number_near_label(text) == sn and not _same_line_sheet_number(text):
                sn_near_label += 1
        type_dist[_infer_type(sn).value] += 1
        n_spaces += len(_extract_spaces(text, sn or "p", page or 0))
        n_callouts += len(_extract_callouts(text, None, sn or "p", page or 0))
        if sn and len(examples) < 12:
            examples.append({"doc": Path(str(relpath)).name, "page": page, "sheet_number": sn})

    metrics["stored_pages"] = n_pages
    metrics["stored_title_blocks_found"] = tb_found
    metrics["stored_sheet_numbers"] = sn_total
    metrics["stored_sheet_numbers_via_near_label"] = sn_near_label
    metrics["stored_spaces"] = n_spaces
    metrics["stored_callouts"] = n_callouts
    metrics["stored_sheet_type_distribution"] = dict(type_dist)
    metrics["stored_sheet_number_examples"] = examples
    print(f"       reconstructed pages            : {n_pages}")
    print(f"       pages w/ any title-block field : {tb_found}")
    print(f"       pages w/ sheet number          : {sn_total}  (of which near-label: {sn_near_label})")
    print(f"       spaces / callouts extracted    : {n_spaces} / {n_callouts}")
    print(f"       sheet-type distribution        : {dict(type_dist)}")
    print(f"       sample sheet numbers           : "
          f"{[e['sheet_number'] for e in examples]}")
    # Regression guard: the extractor must still recover a non-trivial amount of real structure
    # from the stored OCR text. These are floors, not targets — if a later change drops below
    # them, the downstream extraction logic regressed.
    check("C.extracts_pages", n_pages > 0)
    check("C.recovers_sheet_numbers", sn_total > 0)
    check("C.recovers_title_block_fields", tb_found > 0)


_SAME_LINE_SN = __import__("re").compile(
    r"sheet\s*(?:no\.?|number|#)?\s*[:\-]?\s*([A-Za-z]{1,2}-?\d+[\w.]*)", __import__("re").I)


def _same_line_sheet_number(text: str) -> bool:
    return bool(_SAME_LINE_SN.search(text or ""))


def main() -> None:
    import os
    os.environ.setdefault("ALIS_CONFIG", "spark")
    live = "--no-live" not in sys.argv
    cfg = load_config()
    global COLLECTION
    COLLECTION = cfg.get("vector_store_collection", COLLECTION)
    print(f"baseline_part1  (config={os.environ.get('ALIS_CONFIG')}, live={live})")

    section_a_tier_logic()
    if live:
        section_b_live_model(cfg)
    else:
        print("\n[B] live model section SKIPPED (--no-live)")
    section_c_extract_stored(cfg)

    out = {"results": results, "metrics": metrics}
    (ROOT / "scripts" / "baseline_results.json").write_text(json.dumps(out, indent=2))
    ok = sum(results.values())
    n = len(results)
    print(f"\n{'PASS' if ok == n else 'FAIL'}  {ok}/{n} checks   (wrote scripts/baseline_results.json)")
    sys.exit(0 if ok == n else 1)


if __name__ == "__main__":
    main()
