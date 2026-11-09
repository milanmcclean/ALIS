"""Unit test: dynamic everyday-tier resolution (vLLM residency -> Nemotron, else fallback).

Proves the BRANCH LOGIC with residency as a CONTROLLED INPUT — no live model, no vLLM. The
live resident-vs-fallback behaviour against a real up/down vLLM is deferred to post-ingest.

Guardrail under test: an unknown residency (None) must NEVER select the heavy tier — it falls
safe to the Ollama fallback. Runs standalone; exit 0 = pass, non-zero = fail.
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.agents.core.base import resolve_tier, tier_probe_endpoint, vllm_resident
from config.loader import load_config
from schemas.common import ModelTier

results: dict[str, bool] = {}


def check(name: str, cond: bool, detail: str = "") -> None:
    results[name] = bool(cond)
    if not cond:
        print(f"  FAIL [{name}] {detail}")


# A minimal cfg mirroring config.spark.yaml's everyday dynamic-fallback shape.
CFG = {
    "model_endpoint": "http://localhost:8000/v1",
    "model_name": "nvidia/nemotron-3-super",
    "model_tiers": {
        "heavy": {"endpoint": "http://localhost:8000/v1", "model": "nvidia/nemotron-3-super"},
        "everyday": {
            "endpoint": "http://localhost:8000/v1",
            "model": "nvidia/nemotron-3-super",
            "fallback_endpoint": "http://localhost:11434/v1",
            "fallback_model": "qwen3:30b-a3b-instruct-2507-q8_0",
        },
        "vision": {"endpoint": "http://localhost:11434/v1", "model": "qwen3-vl:32b-instruct-q8_0"},
    },
}
NEMO = ("http://localhost:8000/v1", "nvidia/nemotron-3-super")
OLLAMA = ("http://localhost:11434/v1", "qwen3:30b-a3b-instruct-2507-q8_0")


def test_everyday_branches_on_residency():
    # resident True -> heavy Nemotron
    check("everyday.resident_true_nemotron",
          resolve_tier(CFG, ModelTier.everyday, resident=True) == NEMO,
          str(resolve_tier(CFG, ModelTier.everyday, resident=True)))
    # resident False -> fallback
    check("everyday.resident_false_fallback",
          resolve_tier(CFG, ModelTier.everyday, resident=False) == OLLAMA,
          str(resolve_tier(CFG, ModelTier.everyday, resident=False)))
    # GUARDRAIL: residency indeterminate (None) -> fallback, NEVER Nemotron
    check("everyday.indeterminate_fails_safe",
          resolve_tier(CFG, ModelTier.everyday, resident=None) == OLLAMA,
          str(resolve_tier(CFG, ModelTier.everyday, resident=None)))
    # default arg (no residency passed at all) must also fail safe to fallback
    check("everyday.default_fails_safe",
          resolve_tier(CFG, ModelTier.everyday) == OLLAMA,
          str(resolve_tier(CFG, ModelTier.everyday)))


def test_non_fallback_tiers_ignore_residency():
    # heavy has no fallback: always Nemotron regardless of residency signal
    for r in (True, False, None):
        check(f"heavy.static[{r}]", resolve_tier(CFG, ModelTier.heavy, resident=r) == NEMO,
              str(resolve_tier(CFG, ModelTier.heavy, resident=r)))
    # vision has no fallback: unchanged
    check("vision.static",
          resolve_tier(CFG, ModelTier.vision, resident=None)
          == ("http://localhost:11434/v1", "qwen3-vl:32b-instruct-q8_0"))


def test_probe_endpoint_selection():
    # only a fallback tier yields a probe endpoint (the primary to health-check)
    check("probe.everyday", tier_probe_endpoint(CFG, ModelTier.everyday) == "http://localhost:8000/v1")
    check("probe.heavy_none", tier_probe_endpoint(CFG, ModelTier.heavy) is None)
    check("probe.vision_none", tier_probe_endpoint(CFG, ModelTier.vision) is None)


def test_probe_indeterminate_on_dead_endpoint():
    # an unreachable endpoint must read INDETERMINATE (None), never True. Use a closed port.
    sig = vllm_resident("http://127.0.0.1:9/v1", timeout=1.0)   # port 9 (discard) -> refused
    check("probe.dead_is_none", sig is None, f"got {sig!r}")


def test_real_spark_config_tier_routing():
    # Integration: assert the SHIPPED spark config's ACTUAL tier routing.
    # The everyday dynamic fallback was INTENTIONALLY flattened (commit 73dfe25) because the vLLM
    # heavy-tier standup is deferred — all three tiers currently route to Ollama :11434 with NO
    # fallback and NO residency probe. (The dynamic-fallback *logic* is still proven above against a
    # synthetic CFG, ready for when vLLM returns and the heavy/everyday fallback is re-enabled.)
    import os
    os.environ["ALIS_CONFIG"] = "spark"
    try:
        cfg = load_config()
    except Exception as e:  # noqa: BLE001
        check("config.loads", False, repr(e)); return
    check("config.loads", True)
    ev = (cfg.get("model_tiers") or {}).get("everyday") or {}
    # No dynamic fallback configured today (deliberate — not a regression).
    check("config.everyday_no_fallback_today",
          not ev.get("fallback_endpoint") and not ev.get("fallback_model"), str(ev))
    check("config.everyday_no_probe_today",
          tier_probe_endpoint(cfg, ModelTier.everyday) is None)
    # Every tier resolves to a concrete Ollama :11434 endpoint/model (reality; residency irrelevant).
    for t in (ModelTier.everyday, ModelTier.heavy, ModelTier.vision):
        ep, model = resolve_tier(cfg, t, resident=None)
        check(f"config.{t.value}_routes_to_ollama",
              ep == "http://localhost:11434/v1" and bool(model), f"{ep} {model}")


if __name__ == "__main__":
    test_everyday_branches_on_residency()
    test_non_fallback_tiers_ignore_residency()
    test_probe_endpoint_selection()
    test_probe_indeterminate_on_dead_endpoint()
    test_real_spark_config_tier_routing()
    ok = sum(results.values())
    n = len(results)
    print(f"\n{'✅' if ok == n else '❌'} {ok}/{n} checks passed")
    for k, v in results.items():
        print(f"   {'•' if v else '✗'} {k}")
    sys.exit(0 if ok == n else 1)
