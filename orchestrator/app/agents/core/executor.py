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

from app.evidence.boundary import WITHHELD, internal, leaked_internal
from app.obs import get_logger
_log = get_logger(__name__)

# Everything the program says TO the model in this step. Each piece is declared as internal text
# (app.evidence.boundary), so the final check on the answer knows exactly which words must not come back out.
# Nothing else is ever added to the prompt as an instruction: the user's step and the evidence are data.
_SYSTEM = internal("You are an execution module. Be concise and factual. Never invent a "
                   "source or a value you were not given; if unknown, say you don't have it.")
_STEP = internal("Carry out this step and return only its result.")
_GROUNDING = internal("Grounding passages from the organization's knowledge base (use ONLY these "
                      "for factual claims; if they do not cover it, say so). Each names its source file, and "
                      "these are different projects. If the step names a project, address, or document, use "
                      "only passages whose file name or text names it. A passage that doesn't name it isn't "
                      "evidence about it, however well its value fits. Give everything the passages state that bears "
                      "on the step, not only the first thing that answers it:")
_SESSION_NOTE = internal("Passages marked uploaded-document are from the document set uploaded for this "
                         "project. Those marked retrieved-from-kb are past organization records, for reference "
                         "only: never state them as facts about the uploaded project. Say which kind "
                         "each claim rests on.")
_MARKER_BEFORE = internal("If these passages say nothing bearing on the step, reply with exactly")
_MARKER_AFTER = internal("and nothing else. If they say anything that bears on it, however partial or low-level, such "
                         "as a schedule or a list of fixtures, report that instead.")


# Shown instead of an answer when the check of an uploaded document's figures could not run at all.
_ENGINE_UNAVAILABLE = ("ALIS has not answered this. The check it runs on figures from an uploaded document could not be "
                       "started because of an internal error, and an answer given without that check could be wrong, so "
                       "none is given. This needs human review.")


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
        # A calculation is something the USER asks for. When this step was planned from a larger goal, the goal is
        # the user's wording; the step text is the planner's.
        request_text = context.get("goal") or task

        # The deterministic table engine (app.evidence.integrate). It engages only when the user's request asks
        # for a ranking/total AND uploaded passages are present; otherwise `aug` is None and nothing about tables
        # reaches this step.
        aug = None
        if passages:
            try:
                from app.evidence.integrate import deterministic_augment
                aug = deterministic_augment(self.cfg, request_text, passages)
            except Exception as e:  # noqa: BLE001 — fail closed: an engine that could not run is not "no engine"
                # deterministic_augment turns its own errors into a refusal, so this is reached only when the engine
                # could not be loaded or called at all. The step is not answered by the model alone: nothing would
                # then stand behind its figures. The error's class is logged, never its message.
                _log.error("deterministic table engine unavailable (%s); step refused, flagged for human review",
                           type(e).__name__)
                return AgentResult(
                    output=_ENGINE_UNAVAILABLE,
                    provenance=self._prov(method=ExtractionMethod.generated, confidence=0.0,
                                          note=f"deterministic table engine unavailable ({type(e).__name__}); no answer "
                                               "given; flagged for human review",
                                          verification=VerificationState.flagged),
                    requires_human_review=True,
                    detail="deterministic-refused",
                )
        if aug is not None and aug.refused:
            # A ranking was asked for and the table could not be established complete and unambiguous. Fail
            # closed: the model is not asked to produce one, and the user is told a person needs to check.
            _log.warning("executor deterministic calculation refused: %s", aug.reason)
            return AgentResult(
                output=aug.answer,
                provenance=self._prov(method=ExtractionMethod.generated, confidence=0.0,
                                      note=f"deterministic calculation REFUSED (unsupported): {aug.reason}; "
                                           "no ranking given; flagged for human review",
                                      verification=VerificationState.flagged),
                requires_human_review=True,
                detail="deterministic-refused",
            )

        grounding = ""
        if passages:
            cites = "\n".join(
                f"- {p.value.value}  [src: {p.value.provenance.note}]" for p in passages
            )
            if aug is not None:
                # Computed evidence joins the evidence list as one more statement of fact with its own source
                # label. It is data: no wording here tells the model what to do with it.
                cites += f"\n- {aug.fact}  [src: {aug.fact_source}]"
            grounding = f"\n\n{_GROUNDING}\n" + cites
            if any(p.value.provenance.source_scope == "session" for p in passages):
                grounding += f"\n\n{_SESSION_NOTE}"

            marker = context.get("not_found_marker")
            if marker:
                grounding += f"\n\n{_MARKER_BEFORE} {marker} {_MARKER_AFTER}"

        prompt = (f"{_STEP}\n\nSTEP: {task}{grounding}")
        try:
            res = self.llm.complete_meta(
                prompt,
                system=_SYSTEM,
                tier=tier, max_tokens=self.MAX_TOKENS, temperature=context.get("temperature", 0.3),
            )
        except Exception as e:  # transport failure: LOG loudly and RE-RAISE so the failure surfaces
            _log.error("executor step failed (tier=%s): %r", tier, e, exc_info=True)
            raise

        if aug is not None:
            return self._deliver_computed(aug, res, request_text, passages)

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

        text = res.text
        completed = bool(text.strip())
        review = not completed
        note = "executed step" if completed else "empty result"
        verification = VerificationState.unverified if completed else VerificationState.flagged
        detail = "ok" if completed else "empty"

        # Final check 1: an answer that repeats the program's own instructions is not an answer. It is withheld
        # whole (never trimmed and passed along) and goes to review.
        leak = leaked_internal(text, quoted_by_user=(task, request_text))
        if leak:
            _log.error("executor answer repeated internal instruction text (%r); withheld", leak)
            return AgentResult(
                output=WITHHELD,
                provenance=self._prov(method=ExtractionMethod.generated, confidence=0.0,
                                      note="answer WITHHELD: it repeated internal instruction text; flagged for review",
                                      verification=VerificationState.flagged),
                requires_human_review=True,
                detail="withheld",
            )

        # Final check 2: a money figure or percentage that appears nowhere in the uploaded passages or the request
        # was worked out by the model. It is not passed along silently: the answer says so and goes to review.
        if completed:
            try:
                from app.evidence.integrate import unverified_figures, unverified_notice
                stray = unverified_figures(self.cfg, text, request_text, passages)
            except Exception as e:  # noqa: BLE001 — a failed check flags the result, it never approves it
                _log.warning("figure check failed (%s), flagging", type(e).__name__)
                stray, review, verification = [], True, VerificationState.flagged
                note = "executed step (figure check could not run; flagged for review)"
            if stray:
                text = text.rstrip() + unverified_notice(stray)
                review = True
                verification = VerificationState.flagged
                note = (f"answer contains figure(s) not found in the uploaded passages ({', '.join(stray[:6])}); "
                        "marked unverified in the answer and flagged for review")
                _log.warning("executor answer carries unverified figures: %s", stray[:6])
        return AgentResult(
            output=text,
            provenance=self._prov(method=ExtractionMethod.generated,
                                  confidence=0.6 if completed else 0.0, note=note, verification=verification),
            requires_human_review=review,
            detail=detail,
        )

    def _deliver_computed(self, aug, res, request_text: str, passages: list) -> AgentResult:
        """Decide what is shown when the program computed the requested calculation.

        The model's wording is shown only if it passes the final check against the computed evidence. In every
        other case - a contradicting, incomplete, truncated or empty draft, a draft that repeats instruction
        text, or a configuration where the draft cannot be checked - the program-rendered answer is shown, so a
        figure the program did not compute can never reach the user for a requested calculation."""
        from app.evidence.config import flag
        from app.evidence.integrate import REPLACED_NOTE, check_final

        def computed(why: str, draft_rejected: bool) -> AgentResult:
            text = aug.answer + (REPLACED_NOTE if draft_rejected else "")
            return AgentResult(
                output=text,
                provenance=self._prov(method=ExtractionMethod.generated, confidence=0.9, note=why,
                                      verification=VerificationState.flagged if aug.review
                                      else VerificationState.unverified),
                requires_human_review=aug.review,
                detail="deterministic",
            )

        draft = res.text or ""
        if not flag(self.cfg, "evidence_contract"):
            return computed("deterministic table result delivered as rendered by the program (answer check is "
                            "off, so the model's wording was not used)", False)
        if res.truncated or not draft.strip():
            return computed("deterministic table result delivered as rendered by the program (the model's draft "
                            "was empty or truncated)", False)
        leak = leaked_internal(draft, quoted_by_user=(request_text,))
        if leak:
            _log.error("executor draft repeated internal instruction text (%r); computed answer delivered", leak)
            return computed("deterministic table result delivered as rendered by the program (the model's draft "
                            "repeated internal instruction text and was not used)", True)
        try:
            ok, why = check_final(aug, draft, request_text, passages)
        except Exception as e:  # noqa: BLE001 — a check that cannot run never approves the draft
            ok, why = False, f"the check could not run ({type(e).__name__})"
        if not ok:
            _log.warning("executor draft contradicted the computed result: %s", why)
            return computed(f"deterministic-table check FAILED on the model's draft: {why}; the program-rendered "
                            "result was delivered instead", True)
        return AgentResult(
            output=draft,
            provenance=self._prov(method=ExtractionMethod.generated, confidence=0.9,
                                  note="executed step (deterministic table result verified in the final answer)",
                                  verification=VerificationState.flagged if aug.review
                                  else VerificationState.unverified),
            requires_human_review=aug.review,
            detail="ok",
        )
