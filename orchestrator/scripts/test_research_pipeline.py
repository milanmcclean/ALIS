"""Proof that Research is multi-step: it plans, searches each step, answers each, and synthesizes from those.

The model and the store are stand-ins, and everything between them is the real agent. Run with ./build.sh.
"""
from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.agents.core.researcher import Passage  # noqa: E402
from app.agents.tasks.researcher_agent import ResearcherAgent  # noqa: E402
from schemas.common import ExtractionMethod, ModelTier, Provenance, ProvenancedValue, VerificationState  # noqa: E402
from schemas.jobs import ApplicationType, Job, JobInput  # noqa: E402

PASSED: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    if not ok:
        raise SystemExit(f"FAIL: {name} {detail}")
    PASSED.append(name)
    print(f"  ok  {name}")


def passage(name: str, text: str) -> Passage:
    prov = Provenance(method=ExtractionMethod.retrieval, confidence=0.7, verification=VerificationState.unverified,
                      source_filename=name, source_relpath=name, source_chunk=0, source_scope="curated",
                      note=f"retrieved-from-kb: {name}#chunk0")
    return Passage(value=ProvenancedValue(value=text, provenance=prov), score=0.7)


class Store:
    def __init__(self, table):
        self.table = table
        self.queries = []

    def search(self, query, k=5, min_score=None):
        self.queries.append(query)
        return [passage(*row) for key, rows in self.table.items() if key in query.lower() for row in rows]


class Model:
    """Answers by what the prompt asks for, and records every prompt."""

    def __init__(self, plan, answers, synthesis="Synthesis of the findings [a.pdf]."):
        self.plan, self.answers, self.synthesis = plan, answers, synthesis
        self.prompts = []

    def complete_meta(self, prompt, *, system=None, tier=None, max_tokens=512, temperature=0.3):
        self.prompts.append(prompt)
        self.temperatures = getattr(self, "temperatures", []) + [temperature]
        if system and "planning" in system:
            text = self.plan
        elif "FINDINGS:" in prompt:
            text = self.synthesis
        else:
            text = next((a for key, a in self.answers.items() if key in prompt.lower()), "NOT_IN_SOURCES")
        return SimpleNamespace(text=text, truncated=False, empty=not text, finish_reason="stop")


CFG = {"model_endpoint": "http://stand-in/v1", "model_name": "stand-in"}


def run(store, model, question="Compare the stair and guardrail requirements"):
    now = datetime.now(timezone.utc)
    job = Job(job_id="j1", application=ApplicationType.general_assist, model_tier=ModelTier.everyday,
              created_at=now, updated_at=now,
              input=JobInput(instruction=question, parameters={"mode": "research"}))
    checkpoints = []
    agent = ResearcherAgent(CFG, retriever=store, llm=model)
    agent.bind_job_updates(lambda: checkpoints.append(job.progress))
    result = agent.handle(job)
    assert checkpoints, "research must persist workflow checkpoints"
    workflow = job.progress["workflow"]
    assert workflow["id"] == f"research:{job.job_id}" and workflow["steps"]
    assert all("reasoning" not in str(step).lower() for step in workflow["steps"])
    if workflow.get("data", {}).get("final"):
        class NoCallModel:
            def complete_meta(self, *args, **kwargs):
                raise AssertionError("a completed workflow was executed again after restart")
        recovered = ResearcherAgent(CFG, retriever=store, llm=NoCallModel()).handle(job)
        assert recovered.output == result.output
    return result


PLAN = "1. What is the stair rise?\n2. How tall is the guardrail?\n3. What is the roof colour?"
store = Store({"stair": [("a.pdf", "Stair rise 7.75 inches")], "guardrail": [("b.pdf", "Guardrail 42 inches tall")]})
model = Model(PLAN, {"stair rise?": "The rise is 7.75 inches [a.pdf].", "guardrail?": "The guardrail is 42 inches [b.pdf]."})
result = run(store, model)
out = result.output
check("research invokes the real read-only tools", {t["name"] for t in out["tools"]} >= {"corpus_search", "source_compare"}, str(out["tools"]))
check("source comparison is derived from retrieved evidence", out["source_comparison"]["sources"], str(out["source_comparison"]))
check("each step of the plan gets its own search", store.queries == ["What is the stair rise?", "How tall is the guardrail?",
                                                                     "What is the roof colour?"], str(store.queries))
check("each step is reported", [s["covered"] for s in out["steps"]] == [True, True, False], str(out["steps"]))
check("a step gets its own answer", out["steps"][1]["answer"] == "The guardrail is 42 inches [b.pdf].")
check("the synthesis is what's returned", out["answer"].startswith("Synthesis of the findings"))
last = model.prompts[-1]
check("the summary is given the findings", "42 inches [b.pdf]" in last)
check("and never the raw passages, where it could copy one project's numbers to another", "Guardrail 42 inches tall" not in last and "Stair rise 7.75 inches" not in last)
check("each finding is shown word for word beneath it, with its sources", "What each step found:" in out["answer"]
      and "The guardrail is 42 inches [b.pdf]. (Read: b.pdf)" in out["answer"], out["answer"])
check("sources from both steps are cited", {c["filename"] for c in out["citations"]} == {"a.pdf", "b.pdf"}, str(out["citations"]))
check("a step with no answer stays visible", "Not found in the sources: What is the roof colour?" in out["answer"])
check("and the result goes to review", result.requires_human_review and result.detail.startswith("partly grounded"), result.detail)

model = Model("1. What is the stair rise?\n2. How tall is the guardrail?",
              {"stair rise?": "The rise is 7.75 inches [a.pdf].", "guardrail?": "The guardrail is 42 inches [b.pdf]."})
result = run(Store(store.table), model)
check("even with every step answered, Research goes to review", result.requires_human_review and result.detail == "corpus research", result.detail)
check("and nothing listed as missing", "Not found" not in result.output["answer"])

model = Model("1. What is the roof colour?\n2. Who is the owner?", {})
result = run(Store({"roof": [("c.pdf", "Unrelated note")]}), model)
check("nothing found anywhere states that, and is flagged", result.requires_human_review
      and result.detail == "not found - flagged for review" and "found nothing" in result.output["answer"], str(result.output))
check("it cites nothing", result.output["citations"] == [] and result.output["sources"] == [])

model = Model("I can't make a plan.", {"guardrail": "The guardrail is 42 inches [b.pdf]."})
result = run(Store(store.table), model)
check("no plan isn't dressed up as research", result.requires_human_review and result.detail.startswith("not planned"), result.detail)
check("the direct answer is still given", "42 inches" in (result.output["answer"] or ""), str(result.output))

model = Model("1. a guardrail question?\n2. b guardrail question?", {"guardrail": "Yes [b.pdf]."})
result = run(Store({"guardrail": [("b.pdf", "Guardrail 42 inches tall")]}), model)
check("a passage found twice is cited once", len(result.output["citations"]) == 1, str(result.output["citations"]))
store = Store({"stair": [("a.pdf", "Stair rise 7.75 inches")]})
store_search, asked = store.search, []
store.search = lambda query, k=5, min_score=None: asked.append(k) or store_search(query, k=k)
run(store, Model("1. What is the stair rise?", {"stair rise?": "7.75 inches [a.pdf]."}))
check("each step reads further than a single question does", asked == [8], str(asked))
last = Model("1. What is the stair rise?", {"stair rise?": "7.75 inches [a.pdf]."})
run(Store({"stair": [("a.pdf", "Stair rise 7.75 inches")]}), last)
many = {"first": [(f"first{i}.pdf", f"first note {i}") for i in range(8)], "second": [(f"second{i}.pdf", f"second note {i}") for i in range(8)]}
model = Model("1. first question?\n2. second question?", {"first": "One [first0.pdf].", "second": "Two [second0.pdf]."})
result = run(Store(many), model)
cited = {c["filename"] for c in result.output["citations"]}
check("a later step's sources aren't crowded out", any(n.startswith("second") for n in cited) and any(n.startswith("first") for n in cited)
      and sum(n.startswith("second") for n in cited) >= 5, str(sorted(cited)))
check("steps and summary run without randomness", set(model.temperatures[1:]) == {0.0}, str(model.temperatures))
check("the plan is told not to invent names", "never invent" in model.prompts[0], model.prompts[0][:200])
class Shy(Model):
    """Declines a broad question, as the real model does over a fixture list, then quotes what it's asked to."""
    quotes = "- recessed downlights\n- wall wash"

    def complete_meta(self, prompt, *, system=None, tier=None, max_tokens=512, temperature=0.3):
        self.prompts.append(prompt)
        if system and "planning" in system:
            return SimpleNamespace(text=self.plan, truncated=False, empty=False, finish_reason="stop")
        text = "Synthesis of it." if "FINDINGS:" in prompt else (
            self.quotes if prompt.count("Quote up to") else "The documents do not contain information about the lighting.")
        return SimpleNamespace(text=text, truncated=False, empty=False, finish_reason="stop")


lighting = {"lighting": [("a.pdf", "Lighting schedule: recessed\ndownlights, wall wash")]}
result = run(Store(lighting), Shy("1. What did the documents say about the lighting?", {}))
step = result.output["steps"][0]
check("a decline over passages full of the subject gets its quotes", step["covered"] and "recessed downlights" in step["answer"] and "wall wash" in step["answer"], str(step))
check("and is flagged", result.requires_human_review and result.detail.startswith("partly grounded"), result.detail)
invented = Shy("1. What did the documents say about the lighting?", {})
invented.quotes = "- 3000K tape light in every cove\n- wall wash"
step = run(Store(lighting), invented).output["steps"][0]
check("a quote that isn't in the text is dropped", "3000K" not in step["answer"] and "wall wash" in step["answer"], str(step))
for reply, why in (("NONE", "NONE"), ("- 3000K tape light in every cove", "only invented quotes"),
                   ("The documents do not contain specific information about the lighting. The provided passages reference other topics at length, and so no conclusion can be drawn about it from them at all.", "a long decline")):
    shy = Shy("1. What did the documents say about the lighting?", {})
    shy.quotes = reply
    step = run(Store(lighting), shy).output["steps"][0]
    check(f"{why} stays not found", not step["covered"], str(step))
model = Shy("1. What did the documents say about the roofing?", {})
result = run(Store({"roofing": [("a.pdf", "Planting schedule")]}), model)
check("over passages without the subject, it isn't even asked", not result.output["steps"][0]["covered"]
      and not any("Quote up to" in p for p in model.prompts), str(result.output["steps"]))
check("the synthesis is told not to merge projects", "never merge" in last.prompts[-1], last.prompts[-1][:200])

model = Model("\n".join(f"{n}. guardrail question {n}?" for n in range(1, 9)), {"guardrail": "Yes [b.pdf]."})
result = run(Store({"guardrail": [("b.pdf", "Guardrail 42 inches tall")]}), model)
check("a plan over the limit runs only the limit", len(result.output["steps"]) == 6, str(len(result.output["steps"])))
check("and what it skipped is named, and flags the result", "guardrail question 8?" in result.output["answer"]
      and result.requires_human_review, result.output["answer"])

print(f"=== test_research_pipeline: PASS ({len(PASSED)} checks) ===")
