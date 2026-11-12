"""Researcher task agent — open-ended, multi-step research over the corpus, with rare external escalation.

Where Grounded Q&A answers from one search, this plans the question into smaller ones, and searches and answers each
from its own passages. A summary is then written from those findings alone. Handed raw passages from two projects, the
model copied one project's numbers under the other's name, so it never sees them at that stage, and each finding is
shown word for word beneath the summary with its sources. A step the corpus can't answer stays visible, and every
result goes to review, because a summary across documents can be wrong however it's checked. External research is allowed ONLY through the airlock interface (never a direct outbound call from
here), and only when explicitly requested AND the airlock is enabled — otherwise it stays corpus-only. The airlock is
injected; this agent never imports a network client of its own.
"""
from __future__ import annotations

import re

from schemas.jobs import ApplicationType, Job

from app.agents.core import Executor, Reasoner, Researcher, solve as core_solve
from app.agents.workflow import WorkflowTrace
from training.rag.hybrid import query_terms, tokens

from .base import (NOT_FOUND_MARKER, TaskAgent, TaskResult, answer_coverage, citations, grounded_answer,
                   not_found_message, unavailable_message)
from .declare import named_agent

def _flat(text: str) -> str:
    return " ".join(text.lower().split())


MAX_QUOTES = 8
MIN_QUOTE_CHARS = 8
MAX_STEPS = 6
STEP_PASSAGES = 8  # one note on a sheet can decide a step, so each step reads further than a single question does
SYNTHESIS_PASSAGES = 12


@named_agent
class ResearcherAgent(TaskAgent):
    application = ApplicationType.general_assist  # surfaced as the "research" interface mode
    name = "researcher"

    def __init__(self, cfg, solve=core_solve, retriever=None, airlock=None, llm=None):
        super().__init__(cfg, solve=solve, retriever=retriever)
        self.airlock = airlock  # only path to anything external; default None => corpus-only
        self.llm = llm
        self._job_updates = lambda: None

    def bind_job_updates(self, publish):
        """Bind the orchestrator's durable job update hook for workflow checkpoints."""
        self._job_updates = publish

    def handle(self, job: Job) -> TaskResult:
        # Research grounds against the session's uploaded document first (corpus_search / source_compare /
        # grounded_answer all go through the retriever). If that session index is unreachable, fail closed with
        # an actionable, review-flagged result rather than silently researching the organization's other records
        # or letting the exception become a generic job failure. A retry after the upload is fixed resumes the
        # persisted workflow from its checkpoint.
        from app.uploads.retrieval import SessionUnavailable
        try:
            return self._run_research(job)
        except SessionUnavailable:
            return TaskResult(
                job.application,
                output={"answer": unavailable_message(), "sources": [], "citations": [], "searched": [], "steps": []},
                requires_human_review=True,
                provenance_summary="uploaded document unavailable — research not run against other documents",
                detail="document unavailable - flagged for review",
                log=["uploaded document unavailable: refused rather than research unrelated records"],
            )

    def _run_research(self, job: Job) -> TaskResult:
        question = job.input.instruction or ""
        session = bool(job.input.parameters.get("session_id"))
        log: list = []
        workflow_id = f"research:{job.job_id}"
        saved = (job.progress or {}).get("workflow") or {}
        persist = lambda state: self._checkpoint(job, state)
        trace = (WorkflowTrace.restore(saved, persist) if saved.get("id") == workflow_id
                 else WorkflowTrace(workflow_id, persist=persist))
        if trace.completed("verification") if any(s.id == "verification" for s in trace.steps) else False:
            final = trace.data.get("final")
            if isinstance(final, dict):
                return TaskResult(job.application, output=final.get("output"),
                                  requires_human_review=bool(final.get("requires_human_review", True)),
                                  provenance_summary=final.get("provenance_summary", "recovered research result"),
                                  detail=final.get("detail", "recovered"), log=["recovered persisted workflow result"])
        if not any(s.id == "plan" for s in trace.steps):
            trace.add("plan", "Plan research questions")
        planned = trace.data.get("planned") if trace.completed("plan") else None
        if not planned:
            trace.start("plan")
            if job.input.parameters.get("allow_external"):
                if self.airlock is not None and getattr(self.airlock, "enabled", False):
                    log.append("external escalation available via airlock (not invoked in this build)")
                else:
                    log.append("external requested but airlock disabled/absent — corpus-only")

            plan = Reasoner(self.cfg, llm=self.llm).run(
                f"Research this question from an organization's document archive: {question}\n"
                "Each step must be one specific fact to look up in the archive, phrased as a question, about one project "
                "and one topic. Keep each step as broad as the question: ask what the archive says about the topic, without "
                "narrowing it to one attribute. Don't add a step that compares or summarizes: that happens afterwards, from "
                "what the steps find. Use only the names and details in the question: never invent a document title, a "
                "date, or a number.")
            planned = [s.description for s in plan.output]
            trace.set_data("planned", planned[:MAX_STEPS + 1])
        else:
            plan = None
        steps, skipped = planned[:MAX_STEPS], planned[MAX_STEPS:]
        if not steps:
            detail = plan.detail if plan is not None else "persisted plan was empty"
            if any(s.id == "plan" for s in trace.steps) and not trace.completed("plan"):
                trace.fail("plan", detail)
            return self._unplanned(job, question, detail, log)
        if not trace.completed("plan"):
            trace.finish("plan", f"{len(steps)} research step(s) planned")
        for index, step in enumerate(steps):
            if not any(s.id == f"research-{index + 1}" for s in trace.steps):
                trace.add(f"research-{index + 1}", "Retrieve and assess source evidence", ["plan"])
        if not any(s.id == "synthesis" for s in trace.steps):
            trace.add("synthesis", "Synthesize supported findings", [f"research-{i + 1}" for i in range(len(steps))])
        if not any(s.id == "verification" for s in trace.steps):
            trace.add("verification", "Verify provenance and limitations", ["synthesis"])
        log.append(f"plan: {steps}")

        findings, passages = [], {}
        persisted_findings = trace.data.get("findings") or []
        for index, step in enumerate(steps):
            step_id = f"research-{index + 1}"
            if trace.completed(step_id) and index < len(persisted_findings):
                findings.append(persisted_findings[index])
                log.append(f"step {step!r}: recovered persisted evidence")
                continue
            trace.start(step_id)
            search = self.tool("corpus_search", query=step, k=STEP_PASSAGES)
            found = search.pop("_passages", [])
            trace.set_data("tools", self.tool_history)
            for p in found:
                passages.setdefault(p.value.provenance.note, p)
            answer, covered, hedged = self._answer_step(step, found)
            finding = {"question": step, "answer": answer, "covered": covered, "hedged": hedged,
                       "sources": [p.value.provenance.note for p in found], "citations": citations(found)}
            findings.append(finding)
            trace.finish(step_id, f"{len(found)} passage(s); {'supported' if covered else 'not found'}")
            trace.set_data("findings", findings)
            log.append(f"step {step!r}: {'answered' if covered else 'not found'} from {len(found)} passage(s)")

        answered = [f for f in findings if f["covered"]]
        if skipped:
            log.append(f"over the {MAX_STEPS}-step limit, not looked up: {skipped}")
        if not answered:
            output = {"answer": not_found_message(session), "sources": [], "citations": [],
                      "searched": list(passages) or [s for f in findings for s in f.get("sources", [])],
                      "steps": findings}
            result = TaskResult(job.application, output=output,
                              requires_human_review=True,
                              provenance_summary=f"not found: {len(steps)} research step(s) over {len(passages)} "
                                                 "passage(s), none answered",
                              detail="not found - flagged for review", log=log)
            trace.set_data("final", {"output": output, "requires_human_review": True,
                                     "provenance_summary": result.provenance_summary, "detail": result.detail})
            return result

        comparison = self.tool("source_compare", evidence=[{"query": f["question"], "sources": f["sources"]}
                                                            for f in answered], k=STEP_PASSAGES)
        trace.set_data("tools", self.tool_history)

        # Each step in turn, best passages first, so an early step's sources can't crowd out a later step's.
        turns = [n for depth in range(STEP_PASSAGES) for f in answered for n in f["sources"][depth:depth + 1]]
        used = list(dict.fromkeys(turns))[:SYNTHESIS_PASSAGES]
        cited = [passages[n] for n in used if n in passages]
        trace.start("synthesis")
        report = self._synthesize(question, answered)
        unanswered = [f["question"] for f in findings if not f["covered"]] + skipped
        summary = report.output or ""
        trace.finish("synthesis", "summary generated" if summary else "empty synthesis")
        trace.start("verification")
        text = summary + "\n\nWhat each step found:\n" + "\n".join(self._finding_line(f) for f in answered)
        if unanswered:
            text += "\n\nNot found in the sources: " + "; ".join(unanswered)
        partial = bool(unanswered) or any(f["hedged"] for f in answered) or answer_coverage(summary) != "answered"
        trace.finish("verification", f"{len(used)} cited source(s); {'limitations present' if partial else 'limitations recorded'}")
        output = {"answer": text, "sources": used,
                  "citations": citations(cited) if cited else [c for f in answered for c in f.get("citations", [])],
                  "steps": findings, "tools": list(self.tool_history), "source_comparison": comparison}
        result = TaskResult(
            application=job.application,
            output=output,
            requires_human_review=True,   # always: a summary is the model's own writing across documents
            provenance_summary=f"research over corpus: {len(answered)} of {len(steps)} step(s) answered; "
                               f"{len(used)} source(s)",
            detail="partly grounded - flagged for review" if partial else "corpus research", log=log,
        )
        trace.set_data("final", {"output": output, "requires_human_review": True,
                                 "provenance_summary": result.provenance_summary, "detail": result.detail})
        return result

    def _answer_step(self, step: str, found: list) -> tuple:
        if not found:
            return None, False, False
        result = Executor(self.cfg, llm=self.llm).run(step, {"passages": found, "not_found_marker": NOT_FOUND_MARKER,
                                                             "temperature": 0.0})
        covered = bool(result.output and not result.requires_human_review and answer_coverage(result.output) != "not_found")
        if not covered and self._topic_in(step, found):
            return self._quoted(step, found)
        return (result.output if covered else None), covered, False

    def _quoted(self, step: str, found: list) -> tuple:
        """The model can decline a broad question over passages full of its subject, because they're a fixture list
        rather than prose. So ask for fragments of the text itself, and keep only those that really are in it. A decline
        quotes nothing and stays not found, and nothing invented can pass. It goes to review either way."""
        reply = Executor(self.cfg, llm=self.llm).run(
            f"Quote up to {MAX_QUOTES} short fragments, word for word from these passages, that bear on this: {step}\n"
            f"Put each on its own line starting with \"- \". If none do, reply NONE.",
            {"passages": found, "temperature": 0.0}).output or ""
        source = _flat(" ".join(p.value.value or "" for p in found))
        quotes = [line[2:].strip() for line in reply.splitlines() if line.startswith("- ")]
        kept = list(dict.fromkeys(q for q in quotes if len(q) >= MIN_QUOTE_CHARS and _flat(q) in source))[:MAX_QUOTES]
        if not kept:
            return None, False, False
        return "The sources don't address this in prose. They list: " + "; ".join(kept) + ".", True, True

    def _topic_in(self, step: str, passages: list) -> bool:
        """Whether the passages hold what the step asks about: its own words, less any project it names."""
        names = self.retriever.project_terms(step) if hasattr(self.retriever, "project_terms") else set()
        topic = set(query_terms(step)) - names - {"plan", "project"}
        held = set(tokens(" ".join(p.value.value or "" for p in passages)))
        return bool(topic) and topic <= held

    @staticmethod
    def _sources_of(finding: dict) -> str:
        """The files a step read, by name. Citations with pages stay with the message."""
        names = (re.sub(r"#chunk\S*$", "", note.split(": ", 1)[-1]).rsplit("/", 1)[-1] for note in finding["sources"])
        return "; ".join(dict.fromkeys(names))

    @classmethod
    def _finding_line(cls, finding: dict) -> str:
        return f"- {finding['question']} {finding['answer']} (Read: {cls._sources_of(finding)})"

    def _synthesize(self, question: str, findings: list):
        notes = "\n".join(f"- {f['question']}\n  {f['answer']}" for f in findings)
        return Executor(self.cfg, llm=self.llm).run(
            f"Write a short answer to this research question from the findings below. They're shown beneath your answer "
            f"with their sources, so don't list sources yourself. Use nothing beyond the findings. Give each project only "
            f"what its own finding states. Where they differ, say so, even in a small detail: never merge two into "
            f"\"both require\". If there's no finding for something, say it wasn't found, never that a project doesn't "
            f"require it.\n\nQUESTION: {question}\n\nFINDINGS:\n{notes}", {"temperature": 0.0})

    def _unplanned(self, job: Job, question: str, why: str, log: list) -> TaskResult:
        """Without a plan this can't be called multi-step research. The direct answer is kept, and flagged."""
        log.append(f"no research plan: {why}")
        g = grounded_answer(self.cfg, self.retriever, question, llm=self.llm)
        session = bool(job.input.parameters.get("session_id"))
        return TaskResult(job.application,
                          output={"answer": g["answer"] if g["found"] else not_found_message(session),
                                  "sources": g["sources"], "citations": g["citations"], "searched": g["searched"]},
                          requires_human_review=True,
                          provenance_summary="no research plan could be made; a single search answered instead",
                          detail="not planned - flagged for review" if g["found"] else "not found - flagged for review",
                          log=log)

    def _checkpoint(self, job: Job, state: dict) -> None:
        """Persist only bounded public workflow state; never model reasoning text."""
        progress = dict(job.progress or {})
        progress["workflow"] = state
        progress["steps"] = state["steps"]
        events = list(progress.get("events") or [])
        events.append({"stage": "workflow", "workflow": state["id"], "state": state["state"]})
        progress["events"] = events[-12:]
        job.progress = progress
        self._job_updates()
