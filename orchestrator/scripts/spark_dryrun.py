"""Spark tree no-hardware dry-run — confirm the tree is deploy-ready WITHOUT a GPU or any pull.

Validates, component by component:
  1. compute/models.yaml         — schema + required fields per model; NVFP4 policy present.
  2. vLLM serve commands         — rendered from the manifest; required flags present
                                   (vision => --trust-remote-code; reasoning => --reasoning-parser).
  3. Qwen3VLVisionFallback       — imports and constructs against config (NOT called).
  4. RAG ingestion dry-run       — chunk -> embed(stub) -> upsert(stub store), provenance captured.
  5. Fine-tune data-prep dry-run — real + synthetic -> chat records, ground truth preserved.
  6. Airlock                     — spend-cap + allowlist + content-policy + logging (mocked call).

Run: ALIS_CONFIG=local .venv/bin/python scripts/spark_dryrun.py   (no Spark hardware needed)
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import yaml

results: dict[str, bool] = {}
REQUIRED_MODEL_FIELDS = ["role", "hf_repo", "approx_size", "quantization", "serving"]


def check_manifest() -> bool:
    print("\n[1] compute/models.yaml")
    try:
        m = yaml.safe_load(open(ROOT / "compute" / "models.yaml"))
    except Exception as e:  # noqa: BLE001
        print(f"  FAIL: cannot parse: {e}")
        return False
    ok = True
    qp = (m.get("quantization_policy") or {})
    if "NVFP4" not in str(qp.get("preferred", "")).upper():
        print("  FAIL: NVFP4 not marked preferred in quantization_policy")
        ok = False
    models = m.get("models") or {}
    # Keep this list aligned with the actual manifest: vLLM primary, Ollama
    # retrieval/vision/embedding, and the transformers-based Parse service.
    for role in ("primary", "retrieval", "vision", "parse", "embedding"):
        if role not in models:
            print(f"  FAIL: missing model role '{role}'")
            ok = False
            continue
        spec = models[role]
        engine = (spec.get("serving") or {}).get("engine", "vllm")
        missing = [f for f in REQUIRED_MODEL_FIELDS if f not in spec]
        if missing:
            print(f"  FAIL: {role} missing fields {missing}")
            ok = False
        serv = spec.get("serving") or {}
        if "bringup" not in serv or "production" not in serv:
            print(f"  FAIL: {role} serving missing bringup/production")
            ok = False
        if role in ("retrieval", "vision", "embedding") and not spec.get("ollama_tag"):
            print(f"  FAIL: {role} missing ollama_tag")
            ok = False
        if not spec.get("VERIFY_AT_DEPLOY"):
            print(f"  FAIL: {role} not marked VERIFY_AT_DEPLOY")
            ok = False
    _vrepo = models.get("vision", {}).get("hf_repo", "")
    if _vrepo.startswith("Qwen/") and "-VL" in _vrepo:
        print(f"  vision backend: Qwen-VL family confirmed ({_vrepo})")
    else:
        print("  FAIL: vision model is not a Qwen-VL model")
        ok = False
    _ocr = models.get("parse", {})
    if _ocr.get("hf_repo") == "nvidia/NVIDIA-Nemotron-Parse-v1.1" and (_ocr.get("serving") or {}).get("engine") == "transformers":
        print("  parser: Nemotron-Parse v1.1 transformers service confirmed; VERIFY_AT_DEPLOY")
    else:
        print("  FAIL: parse model is not Nemotron-Parse v1.1 transformers")
        ok = False
    if ok:
        print(f"  PASS: {len(models)} models, required fields + VERIFY_AT_DEPLOY, NVFP4 preferred")
    return ok


def check_serve_commands() -> bool:
    print("\n[2] vLLM serve commands")
    try:
        from compute.serving.vllm_production.generate_serve_commands import (
            VLLM_MIN_VERSION, load_manifest, render_all,
        )
    except Exception as e:  # noqa: BLE001
        print(f"  FAIL: import error: {e}")
        return False
    if VLLM_MIN_VERSION != "0.11.0":
        print(f"  FAIL: VLLM_MIN_VERSION is {VLLM_MIN_VERSION}, expected 0.11.0")
        return False
    manifest = load_manifest()
    cmds = render_all(manifest)
    ok = True
    for key, cmd in cmds.items():
        spec = manifest["models"][key]
        if "--served-model-name" not in cmd or "--max-model-len" not in cmd:
            print(f"  FAIL: {key} missing core flags")
            ok = False
        if spec.get("vision") and "--trust-remote-code" not in cmd:
            print(f"  FAIL: vision model {key} missing --trust-remote-code")
            ok = False
        # A reasoning model only needs the parser flag if the manifest names one
        # (the Nemotron primary's parser is VERIFY_AT_DEPLOY, intentionally unset).
        _rp = spec.get("reasoning_parser")
        if spec.get("reasoning") and _rp and f"--reasoning-parser {_rp}" not in cmd:
            print(f"  FAIL: reasoning model {key} missing --reasoning-parser {_rp}")
            ok = False
        if f"vLLM>={VLLM_MIN_VERSION}" not in cmd:
            print(f"  FAIL: {key} header missing vLLM>={VLLM_MIN_VERSION} requirement")
            ok = False
        if key == "primary" and "--gpu-memory-utilization 0.75" not in cmd:
            print("  FAIL: primary does not use the measured 0.75 unified-memory budget (G5 passed at it; G6 showed 0.55 cannot hold the weights)")
            ok = False
    if ok:
        print(f"  PASS: {len(cmds)} commands rendered; vision/reasoning/version flags all present")
    return ok


def check_vision_backend() -> bool:
    print("\n[3] Qwen3VLVisionFallback (construct only, not called)")
    try:
        from app.parser.vision import (
            Qwen3VLVisionFallback, StubVisionFallback, make_vision_fallback,
        )
    except Exception as e:  # noqa: BLE001
        print(f"  FAIL: import error: {e}")
        return False
    ok = True
    # local config -> stub (default), explicit qwen3vl cfg -> real backend, neither calls a model
    from config.loader import load_config
    local_cfg = load_config()
    if not isinstance(make_vision_fallback(local_cfg), StubVisionFallback):
        print("  FAIL: local config did not select the stub")
        ok = False
    spark_like = {
        "vision_backend": "qwen3vl",
        "vision_model_endpoint": "http://localhost:8002/v1",
        "vision_model_name": "vision",
        "model_min_max_tokens": 512,
    }
    vb = make_vision_fallback(spark_like)
    if not isinstance(vb, Qwen3VLVisionFallback):
        print("  FAIL: qwen3vl config did not select Qwen3VLVisionFallback")
        ok = False
    elif vb.endpoint != "http://localhost:8002/v1" or vb.model != "vision":
        print("  FAIL: backend did not bind endpoint/model from config")
        ok = False
    if ok:
        print("  PASS: stub default on PC; Qwen3VLVisionFallback constructs against config (uncalled)")
    return ok


def check_rag() -> bool:
    print("\n[4] RAG ingestion dry-run")
    try:
        from training.rag.ingestion import dry_run
    except Exception as e:  # noqa: BLE001
        print(f"  FAIL: import error: {e}")
        return False
    s = dry_run()
    ok = (s["documents"] == 2 and s["chunks"] > 0 and s["points_upserted"] == s["chunks"]
          and s["store_count"] == s["chunks"] and s["provenance_ok"] and s["vector_dim"] == 768)
    print(f"  {'PASS' if ok else 'FAIL'}: {s}")
    return ok


def check_finetune() -> bool:
    print("\n[5] Fine-tune data-prep dry-run")
    try:
        from training.finetune.data_prep import dry_run
    except Exception as e:  # noqa: BLE001
        print(f"  FAIL: import error: {e}")
        return False
    s = dry_run()
    ok = (s["real_examples"] == 2 and s["total_examples"] > s["real_examples"]
          and s["chat_records"] == s["total_examples"] and s["outputs_preserved"] and s["well_formed"])
    print(f"  {'PASS' if ok else 'FAIL'}: {s}")
    return ok


def check_airlock() -> bool:
    print("\n[6] Airlock (spend-cap + allowlist + content-policy + logging, mocked call)")
    try:
        from compute.airlock.test_airlock import run_checks
    except Exception as e:  # noqa: BLE001
        print(f"  FAIL: import error: {e}")
        return False
    rows = run_checks()
    for name, passed, detail in rows:
        print(f"    [{'PASS' if passed else 'FAIL'}] {name}{('  — ' + detail) if detail else ''}")
    return all(p for _, p, _ in rows)


def check_search_airlock() -> bool:
    print("\n[7] Search airlock — Phases 1–3 + SearXNG self-hosted backend (prove-the-negatives)")
    try:
        from compute.search_airlock.test_search_airlock import run_checks as p1
        from compute.search_airlock.test_phase2 import run_checks as p2
        from compute.search_airlock.test_phase3 import run_checks as p3
        from compute.search_airlock.test_searxng import run_checks as p4
    except Exception as e:  # noqa: BLE001
        print(f"  FAIL: import error: {e}")
        return False
    rows = ([("P1 " + n, ok, d) for n, ok, d in p1()]
            + [("P2 " + n, ok, d) for n, ok, d in p2()]
            + [("P3 " + n, ok, d) for n, ok, d in p3()]
            + [("SearXNG " + n, ok, d) for n, ok, d in p4()])
    for name, passed, detail in rows:
        print(f"    [{'PASS' if passed else 'FAIL'}] {name}{('  — ' + detail) if detail else ''}")
    return all(p for _, p, _ in rows)


def main() -> None:
    print("=== SPARK TREE NO-HARDWARE DRY-RUN ===")
    print("(no GPU, no model pulls — validating staged configs + logic only)")
    results["models.yaml manifest"] = check_manifest()
    results["vLLM serve commands"] = check_serve_commands()
    results["vision backend staged"] = check_vision_backend()
    results["RAG ingestion"] = check_rag()
    results["fine-tune data-prep"] = check_finetune()
    results["airlock"] = check_airlock()
    results["search airlock (Phases 1-3 + SearXNG)"] = check_search_airlock()

    print("\n=== component summary ===")
    for k, v in results.items():
        print(f"  [{'PASS' if v else 'FAIL'}] {k}")
    overall = all(results.values())
    print("\n" + ("SPARK TREE DEPLOY-READY: PASS ✓" if overall
                   else "SPARK TREE DEPLOY-READY: FAIL ✗"))
    sys.exit(0 if overall else 1)


if __name__ == "__main__":
    main()
