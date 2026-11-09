"""Agent core foundation: the LLM-call helper, model-tier routing, and the Agent base.

All three core agents (Reasoner / Researcher / Executor) build on this. Two platform rules
are enforced here so no agent can forget them:
  * Reasoning-model rule — qwen3-class models return EMPTY content on small budgets, so the
    helper floors max_tokens at config `model_min_max_tokens` and (when `model_no_think`) prefixes
    `/no_think`; it also strips any leaked <think>...</think> block.
  * Provenance — every agent result carries a schemas.Provenance, so an agent output can never
    travel without a source + confidence + verification state (assist, not certify).
"""
from __future__ import annotations

import re
from contextvars import ContextVar
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Optional

from schemas.common import ExtractionMethod, Provenance, VerificationState
from schemas.common import ModelTier

from app.plugins import make, register


# --- Serving-layer transport seam (pluggability design, kind "llm_transport") -----------------
# The ONLY transport today is the OpenAI-compatible client, which already covers both serving
# layers in use (Ollama and vLLM both speak the OpenAI API) — so swapping Ollama<->vLLM stays a
# config endpoint/model change via model_tiers, no code. This registers that existing transport
# as the default under the common convention; a future NON-OpenAI server becomes a one-line
# register("llm_transport", "<name>") + cfg `llm_transport: <name>`, with no change to LLMClient.
# (The design's non-goal is honored: no speculative second adapter is written here.)
@register("llm_transport", "openai")
def _build_openai_transport(params: dict):
    from openai import OpenAI
    return OpenAI(base_url=params["endpoint"], api_key=params.get("api_key", "alis"),
                  timeout=params.get("timeout", 90.0), max_retries=params.get("max_retries", 1))

_THINK_RE = re.compile(r"<think>.*?</think>", re.S)
# Reasoning models whose chat template PRE-FILLS the opening <think> emit only the CLOSING tag,
# so the block regex above never matches. This catches a dangling </think>: the monologue then
# runs from the start of the message to the first </think>.
_DANGLING_THINK_RE = re.compile(r"^.*?</think>", re.S)


def _strip_think(text: str) -> str:
    """Remove a reasoning model's <think> monologue from the visible answer.

    Handles a well-formed <think>...</think> block AND the pre-filled-opening-tag case where only a
    closing </think> is emitted (vLLM/Nemotron). The organization must never see the model's internal
    monologue in a generated narrative.
    """
    text = _THINK_RE.sub("", text)
    if "</think>" in text:
        text = _DANGLING_THINK_RE.sub("", text, count=1)
    return text.strip()


class ProbeState(str, Enum):
    RESIDENT = "resident"
    STARTING = "starting"
    BUSY = "busy"
    NOT_RUNNING = "not_running"
    UNREACHABLE = "unreachable"
    TIMEOUT = "timeout"
    ERROR = "error"


@dataclass(frozen=True)
class VLLMProbe:
    state: ProbeState
    status_code: Optional[int] = None

    @property
    def blocks_ocr(self) -> bool:
        return self.state in {ProbeState.RESIDENT, ProbeState.STARTING, ProbeState.BUSY}


def probe_vllm(endpoint: str, timeout: float = 2.0) -> VLLMProbe:
    """Classify the guard endpoint without starting a model or treating failures as residency."""
    import urllib.error
    import urllib.request

    try:
        with urllib.request.urlopen(endpoint.rstrip("/") + "/models", timeout=timeout) as resp:  # noqa: S310
            status = int(resp.status)
            if status == 202:
                return VLLMProbe(ProbeState.STARTING, status)
            if status == 429:
                return VLLMProbe(ProbeState.BUSY, status)
            if status == 503:
                return VLLMProbe(ProbeState.STARTING, status)
            if status == 404:
                return VLLMProbe(ProbeState.NOT_RUNNING, status)
            if 200 <= status < 300:
                return VLLMProbe(ProbeState.RESIDENT, status)
            return VLLMProbe(ProbeState.ERROR, status)
    except urllib.error.HTTPError as e:
        if e.code == 202:
            state = ProbeState.STARTING
        elif e.code == 429:
            state = ProbeState.BUSY
        elif e.code == 503:
            state = ProbeState.STARTING
        elif e.code == 404:
            state = ProbeState.NOT_RUNNING
        else:
            state = ProbeState.ERROR
        return VLLMProbe(state, e.code)
    except urllib.error.URLError as e:
        reason = getattr(e, "reason", None)
        if isinstance(reason, TimeoutError) or "timed out" in str(reason).lower():
            return VLLMProbe(ProbeState.TIMEOUT)
        return VLLMProbe(ProbeState.UNREACHABLE)
    except TimeoutError:
        return VLLMProbe(ProbeState.TIMEOUT)
    except Exception:  # noqa: BLE001 — diagnostics must never block OCR or job routing
        return VLLMProbe(ProbeState.ERROR)


def vllm_resident(endpoint: str, timeout: float = 2.0) -> Optional[bool]:
    """Is the heavy (vLLM/Nemotron) endpoint actually serving right now?

    Probes the OpenAI-compatible `/models` route. Returns True on a 2xx answer, False when the
    endpoint answers but not 2xx, and None when it is unreachable / times out / errors — i.e.
    INDETERMINATE. Callers MUST treat both False and None as not-resident and fall back; an
    ambiguous signal must never be read as "Nemotron is up" (never fabricate a resident state).
    Stdlib only (urllib) so the probe adds no dependency and cannot itself pull in a model.
    """
    probe = probe_vllm(endpoint, timeout)
    if probe.state == ProbeState.RESIDENT:
        return True
    if probe.state in {ProbeState.NOT_RUNNING, ProbeState.STARTING, ProbeState.BUSY, ProbeState.ERROR}:
        return False
    return None


def resolve_tier(cfg: dict, tier, resident: Optional[bool] = None) -> tuple[str, str]:
    """Map a ModelTier to (endpoint, model_name) from config.

    On the PC every tier resolves to the one served model (qwen3-14b). On the Spark, optional
    `model_tiers:` overrides in config bind each tier to its served endpoint/model; vision falls
    back to the dedicated vision endpoint. Config-driven — never hardcoded.

    DYNAMIC FALLBACK: a tier may declare `fallback_endpoint`/`fallback_model`. Such a tier
    resolves to its primary (endpoint/model) ONLY when `resident is True`, and to its fallback
    otherwise — INCLUDING when `resident is None` (residency indeterminate). The everyday tier routes to the resident heavy Nemotron when
    vLLM is up, else to its Ollama fallback model. Fail-safe by construction — an
    unknown or negative residency can never select the heavy tier. `resident` is an injected
    signal (see vllm_resident) so this branch is unit-testable without a live model.
    """
    t = tier.value if isinstance(tier, ModelTier) else str(tier)
    overrides = cfg.get("model_tiers") or {}
    if t in overrides:
        o = overrides[t]
        if o.get("fallback_endpoint") or o.get("fallback_model"):
            if resident is True:
                return o["endpoint"], o["model"]
            return o.get("fallback_endpoint", o["endpoint"]), o.get("fallback_model", o["model"])
        return o["endpoint"], o["model"]
    if t == "vision":
        return cfg.get("vision_model_endpoint", cfg["model_endpoint"]), \
               cfg.get("vision_model_name", cfg["model_name"])
    return cfg["model_endpoint"], cfg["model_name"]


def tier_probe_endpoint(cfg: dict, tier) -> Optional[str]:
    """The primary endpoint whose residency decides a dynamic-fallback tier, or None if the tier
    has no fallback (so no probe is needed). Keeps the "does this tier fall back?" rule in one
    place, shared by resolve_tier's branch and the LLMClient's probe."""
    t = tier.value if isinstance(tier, ModelTier) else str(tier)
    o = (cfg.get("model_tiers") or {}).get(t) or {}
    if o.get("fallback_endpoint") or o.get("fallback_model"):
        return o["endpoint"]
    return None


# The model the person running this job chose, for the length of that job. Set by the orchestrator.
MODEL_CHOICE: ContextVar = ContextVar("model_choice", default=None)


@dataclass
class CompletionResult:
    """A model turn plus the signals a never-fabricate caller needs to detect truncation.

    `text` is the think-stripped visible answer (identical to what `complete()` returns).
    `finish_reason` is the API stop reason; `truncated` is True when generation hit the token cap
    (finish_reason == "length") — the reasoning-budget failure class this file's header warns about.
    `empty` is True when no visible answer survived. Callers MUST fail/flag on `truncated` or
    `empty` rather than ship a partial or invented result.
    """
    text: str
    finish_reason: str
    empty: bool
    truncated: bool


class LLMClient:
    """Thin OpenAI-compatible chat helper that honors the reasoning-model rule."""

    def __init__(self, cfg: dict, timeout: float = 90.0):
        self.cfg = cfg
        self.no_think = bool(cfg.get("model_no_think", False))
        self.min_max_tokens = int(cfg.get("model_min_max_tokens", 512))
        self.timeout = timeout
        self._clients: dict[str, Any] = {}
        # Residency probing for dynamic-fallback tiers: cache the signal briefly so a burst of
        # completions does not hammer the health endpoint. TTL 0 disables caching (each call
        # probes). The probe itself fails safe to None (-> fallback).
        self._residency_ttl = float(cfg.get("residency_ttl_s", 30.0))
        self._residency_probe_timeout = float(cfg.get("residency_probe_timeout_s", 2.0))
        self._residency_cache: dict[str, tuple[float, Optional[bool]]] = {}

    def _client(self, endpoint: str):
        if endpoint not in self._clients:
            name = self.cfg.get("llm_transport") or "openai"
            self._clients[endpoint] = make(
                "llm_transport", name,
                {"endpoint": endpoint, "api_key": "alis",
                 "timeout": self.timeout, "max_retries": 1},
                default="openai")
        return self._clients[endpoint]

    def _residency(self, endpoint: str) -> Optional[bool]:
        """TTL-cached vllm_resident() for one endpoint. None (indeterminate) is cached like any
        other value — a flapping endpoint still resolves to the safe fallback until the TTL lapses."""
        import time as _time
        now = _time.time()
        hit = self._residency_cache.get(endpoint)
        if hit and (now - hit[0]) < self._residency_ttl:
            return hit[1]
        val = vllm_resident(endpoint, timeout=self._residency_probe_timeout)
        self._residency_cache[endpoint] = (now, val)
        return val

    def complete_meta(self, prompt: str, *, system: Optional[str] = None, tier=ModelTier.everyday,
                      max_tokens: int = 512, temperature: float = 0.3) -> CompletionResult:
        """One chat turn, exposing finish_reason so callers can detect truncation.

        Same request as complete() (reasoning-model rule + think-strip). Additionally reports
        whether generation hit the token budget (finish_reason == "length") or produced no visible
        answer, so a caller can fail loudly instead of shipping a truncated/empty result. Raises on
        transport error.
        """
        # Dynamic-fallback tiers (e.g. everyday) resolve on live vLLM residency; others don't probe.
        probe_ep = tier_probe_endpoint(self.cfg, tier)
        resident = self._residency(probe_ep) if probe_ep else None
        endpoint, model = resolve_tier(self.cfg, tier, resident=resident)
        chosen = MODEL_CHOICE.get()
        if chosen and str(getattr(tier, "value", tier)) != "vision":   # reading a sheet stays with the vision model
            model = chosen
        content = prompt
        if self.no_think:
            content = "/no_think\n" + content
        messages = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": content})
        resp = self._client(endpoint).chat.completions.create(
            model=model,
            messages=messages,
            max_tokens=max(self.min_max_tokens, max_tokens),
            temperature=temperature,
        )
        choice = resp.choices[0]
        text = _strip_think(choice.message.content or "")
        finish = choice.finish_reason or ""
        return CompletionResult(text=text, finish_reason=finish,
                                empty=not text.strip(), truncated=(finish == "length"))

    def complete(self, prompt: str, *, system: Optional[str] = None, tier=ModelTier.everyday,
                 max_tokens: int = 512, temperature: float = 0.3) -> str:
        """One chat turn. Returns clean text (think-blocks stripped). Raises on transport error."""
        return self.complete_meta(prompt, system=system, tier=tier, max_tokens=max_tokens, temperature=temperature).text


@dataclass
class AgentResult:
    """What every agent returns: an output plus its provenance and review posture."""
    output: Any
    provenance: Provenance
    requires_human_review: bool = False
    detail: str = ""
    sub_results: list = field(default_factory=list)  # nested agent results (for assembly/audit)


class Agent:
    """Base for the core agents. Holds config + a shared LLMClient; subclasses implement run()."""

    name: str = "agent"
    model_tier: ModelTier = ModelTier.everyday

    def __init__(self, cfg: dict, llm: Optional[LLMClient] = None):
        self.cfg = cfg
        self.llm = llm or LLMClient(cfg)

    def run(self, task: str, context: Optional[dict] = None) -> AgentResult:
        raise NotImplementedError

    def _prov(self, *, method: ExtractionMethod, confidence: float, note: str = "",
              verification: VerificationState = VerificationState.unverified) -> Provenance:
        return Provenance(method=method, confidence=confidence, verification=verification,
                          note=f"{self.name}: {note}" if note else self.name)
