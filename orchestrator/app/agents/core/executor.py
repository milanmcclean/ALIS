"""Executor — carry out one concrete step and return a provenanced result.

The Executor is the "do it" half of the core: given a step and the accumulated context (including
any passages the Researcher retrieved), it produces the step's output. For a generic reasoning/
drafting step it calls the model at the step's tier; task agents layer tool-specific execution
(run the parser, format a ComplianceReport, etc.) on top via this same contract.

Provenance: model output is method=generated, verification=unverified (assist, not certify). The
Executor sets requires_human_review only when it could NOT complete the step (empty output, a
budget truncation) or was asked to act with no grounding — it never silently invents a result.
"""
from __future__ import annotations

from schemas.common import ExtractionMethod, ModelTier, VerificationState

from .base import Agent, AgentResult

from app.obs import get_logger
_log = get_logger(__name__)


class Executor(Agent):
    name = "executor"
    model_tier = ModelTier.everyday

    # Reasoning-token budget for a step. Sized to the MEASURED demand tail (vLLM-only sweep): heavy compound compliance steps — the document package path's
    # bread and butter — demand up to 3018 tokens (heavy-slice p95 ~2337, p99 ~2882). The prior 640
    # truncated 7/10 heavy steps and left 5/10 with an EMPTY answer (reasoning consumed the whole
    # budget, the answer never began). 3072 covers the full observed distribution with headroom.
    # 2048 would still truncate the top ~10% of real heavy requests. On the tier checklist_check/
    # checklist_draft route to, covering the tail beats the ~0.6s of extra latency: a request that
    # truncates returns NOTHING to the user — unacceptable to save latency. (Budget only costs
    # latency when actually consumed; light atomic steps are unaffected.)
    MAX_TOKENS = 3072

    def run(self, task: str, context: dict | None = None) -> AgentResult:
        context = context or {}
        tier = context.get("tier", ModelTier.everyday)
        passages = context.get("passages") or []
        grounding = ""
        if passages:
            cites = "\n".join(
                f"- {p.value.value}  [src: {p.value.provenance.note}]" for p in passages
            )
            grounding = ("\n\nGrounding passages from the organization's knowledge base (use ONLY these "
                         "for factual claims; if they do not cover it, say so). Each names its source file, and "
                         "these are different projects. If the step names a project, address, or document, use "
                         "only passages whose file name or text names it. A passage that doesn't name it isn't "
                         "evidence about it, however well its value fits. Give everything the passages state that bears "
                         "on the step, not only the first thing that answers it:\n" + cites)
            if any(p.value.provenance.source_scope == "session" for p in passages):
                grounding += ("\n\nPassages marked uploaded-document are from the document set uploaded for this "
                              "project. Those marked retrieved-from-kb are past organization records, for reference "
                              "only: never state them as facts about the uploaded project. Say which kind "
                              "each claim rests on.")

            marker = context.get("not_found_marker")
            if marker:
                grounding += (f"\n\nIf these passages say nothing bearing on the step, reply with exactly {marker} and "
                              "nothing else. If they say anything that bears on it, however partial or low-level, such "
                              "as a schedule or a list of fixtures, report that instead.")

        prompt = (f"Carry out this step and return only its result.\n\nSTEP: {task}{grounding}")
        try:
            res = self.llm.complete_meta(
                prompt,
                system="You are an execution module. Be concise and factual. Never invent a "
                       "source or a value you were not given; if unknown, say you don't have it.",
                tier=tier, max_tokens=self.MAX_TOKENS, temperature=context.get("temperature", 0.3),
            )
        except Exception as e:  # transport failure: LOG loudly and RE-RAISE so the failure surfaces
            _log.error("executor step failed (tier=%s): %r", tier, e, exc_info=True)
            raise

        if res.truncated:
            # Generation hit the token budget mid-answer (finish_reason=length). Surface this
            # EXPLICITLY as truncated — never present a partial/empty answer as a finished result.
            # Reasoning-budget exhaustion is handled by the bigger budget AND
            # this loud detection: if a request still overruns 3072, it is flagged, not shipped.
            _log.error("executor step TRUNCATED at max_tokens=%d (finish_reason=length); flagging",
                       self.MAX_TOKENS)
            return AgentResult(
                output=res.text,
                provenance=self._prov(
                    method=ExtractionMethod.generated, confidence=0.0,
                    note=(f"answer truncated (finish_reason=length) at max_tokens={self.MAX_TOKENS} "
                          "— increase the reasoning budget; result withheld from the organization"),
                    verification=VerificationState.flagged,
                ),
                requires_human_review=True,
                detail="truncated",
            )

        completed = bool(res.text.strip())
        return AgentResult(
            output=res.text,
            provenance=self._prov(
                method=ExtractionMethod.generated,
                confidence=0.6 if completed else 0.0,
                note="executed step" if completed else "empty result",
                verification=VerificationState.unverified if completed else VerificationState.flagged,
            ),
            requires_human_review=not completed,
            detail="ok" if completed else "empty",
        )
