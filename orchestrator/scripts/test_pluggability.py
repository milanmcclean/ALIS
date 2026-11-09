"""Regression coverage for the register/make convention and the embedding-dim safety net.

Pure/in-process (no model calls). Exit 0 = pass. Run:
    ALIS_CONFIG=spark .venv/bin/python scripts/test_pluggability.py
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

results: dict[str, bool] = {}


def check(name: str, cond: bool, detail: str = "") -> None:
    results[name] = bool(cond)
    print(f"   {'OK ' if cond else 'FAIL'}  {name}" + (f"   {detail}" if detail and not cond else ""))


def test_registry_core():
    from app.plugins import register, make, available, kinds

    @register("t_demo", "a")
    def _a(cfg, **kw):
        return ("a", cfg, kw)

    @register("t_demo", "fallback")
    def _f(cfg, **kw):
        return ("fallback", cfg, kw)

    check("reg.available_sorted", available("t_demo") == ["a", "fallback"])
    check("reg.make_by_name", make("t_demo", "a", {"x": 1})[0] == "a")
    # unknown name -> default
    check("reg.unknown_uses_default", make("t_demo", "nope", {}, default="fallback")[0] == "fallback")
    # kwargs forwarded to builder
    check("reg.kwargs_forwarded", make("t_demo", "a", {}, client=5)[2] == {"client": 5})
    # unknown + no default -> KeyError (never silent)
    try:
        make("t_demo", "nope", {})
        check("reg.unknown_raises", False)
    except KeyError:
        check("reg.unknown_raises", True)
    check("reg.kinds_lists_demo", "t_demo" in kinds())


def test_real_seams_register_defaults():
    # Importing the defining modules must register each kind's builders with the expected defaults.
    import app.agents.core.base            # noqa: F401  llm_transport:openai
    import app.rag.embedding               # noqa: F401  embedding:openai_compat
    import app.parser.vision               # noqa: F401  vision + ocr_transport
    import app.agents.tasks.rendering_refiner  # noqa: F401  rendering
    import app.orchestrator.queue          # noqa: F401  queue
    from app.plugins import available

    expect = {
        "llm_transport": {"openai"},
        "embedding": {"openai_compat"},
        "vision": {"nemotron_parse", "qwen3vl", "stub"},
        "ocr_transport": {"nemotron_parse"},
        "rendering": {"flux", "comfyui", "external", "stub"},
        "queue": {"memory", "redis"},
    }
    for kind, names in expect.items():
        got = set(available(kind))
        check(f"seam.{kind}", names.issubset(got), f"{kind}: have {sorted(got)}")


def test_behavior_preserved_selection():
    # Under the shipped spark config, the seams resolve to the SAME concrete backends as before.
    import os
    os.environ["ALIS_CONFIG"] = "spark"
    from config.loader import load_config
    from app.parser.vision import make_vision_fallback, NemotronParseVisionFallback
    from app.orchestrator.queue import make_queue, RedisJobQueue
    cfg = load_config()
    vb = make_vision_fallback(cfg)
    check("select.vision_is_nemotron_parse", isinstance(vb, NemotronParseVisionFallback))
    check("select.vision_ocr_transport", vb.ocr_transport_name == "nemotron_parse")
    check("select.queue_is_redis", isinstance(make_queue(cfg), RedisJobQueue))
    # injected client still bypasses the network (test seam preserved)
    vb2 = make_vision_fallback(cfg, client=lambda png: [{"bbox": [0, 0, 0, 0], "text": "Z"}])
    check("select.injected_client", vb2._parse_crop(b"x") == [{"bbox": [0, 0, 0, 0], "text": "Z"}])


def test_embedding_dim_guard():
    import os
    os.environ["ALIS_CONFIG"] = "spark"
    from config.loader import load_config
    from app.rag import (assert_embedding_dim, check_embedding_dim, collection_dim,
                         configured_dim, EmbeddingDimMismatch)
    cfg = load_config()
    check("dim.configured_768", configured_dim(cfg) == 768)
    if collection_dim(cfg) is None:
        print("   SKIP  live dimension checks (no reachable collection)")
    else:
        check("dim.collection_768_live", collection_dim(cfg) == 768)
        check("dim.matched_ok", check_embedding_dim(cfg)["ok"] is True)
        # matched -> assert passes
        try:
            assert_embedding_dim(cfg); check("dim.assert_passes_matched", True)
        except EmbeddingDimMismatch:
            check("dim.assert_passes_matched", False)
        # proven mismatch -> assert raises
        bad = dict(cfg); bad["embedding_dim"] = 1024
        check("dim.mismatch_not_ok", check_embedding_dim(bad)["ok"] is False)
        try:
            assert_embedding_dim(bad); check("dim.assert_raises_mismatch", False)
        except EmbeddingDimMismatch:
            check("dim.assert_raises_mismatch", True)
    # indeterminate cases must NOT raise (fail-safe: never strand a console-less box)
    for label, patch in [("no_dim", {"embedding_dim": None}),
                         ("unreachable", {"vector_store_url": "http://127.0.0.1:9"}),
                         ("non_qdrant", {"vector_store_backend": "stub"})]:
        t = dict(cfg); t.update(patch)
        try:
            assert_embedding_dim(t); check(f"dim.indeterminate_{label}_safe", True)
        except EmbeddingDimMismatch:
            check(f"dim.indeterminate_{label}_safe", False)


if __name__ == "__main__":
    print("[1] registry core"); test_registry_core()
    print("[2] real seams register with expected defaults"); test_real_seams_register_defaults()
    print("[3] behavior-preserving selection (spark)"); test_behavior_preserved_selection()
    print("[4] embedding-dim safety net"); test_embedding_dim_guard()
    ok = sum(results.values()); n = len(results)
    print(f"\n{'PASS' if ok == n else 'FAIL'}  {ok}/{n} checks")
    sys.exit(0 if ok == n else 1)
