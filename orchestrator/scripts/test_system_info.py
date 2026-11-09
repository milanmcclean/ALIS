"""Proof that questions about the system go to its real state, and questions about projects still go to the documents. Run with ./build.sh."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.agents.tasks import system_info  # noqa: E402
from app.agents.tasks.system_info import classify  # noqa: E402
from app.orchestrator import models as model_mod  # noqa: E402
from app.orchestrator.orchestrator import Orchestrator  # noqa: E402
from schemas.common import ModelTier  # noqa: E402
from schemas.jobs import ApplicationType, Job, JobInput, JobStatus  # noqa: E402

PASSED: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    if not ok:
        raise SystemExit(f"FAIL: {name} {detail}")
    PASSED.append(name)
    print(f"  ok  {name}")


# What was actually asked of the real system, and near misses that must keep going to the documents.
SYSTEM = {
    "help": ["How does this work?", "what can you do", "What can this system do?", "Who are you?", "help", "How do I use this?",
             "how does the system work", "What are your capabilities?", "what can I ask", "Hi, what can you do?", "What are you able to do?"],
    "models": ["Which models are loaded?", "what models are installed", "What model are you?", "which model am I using",
               "What models are available?", "is a model loaded", "what are you running on", "list the models", "which AI models are running right now"],
    "archive": ["How many documents are in the corpus?", "how many files do you have", "How big is the archive?", "corpus stats",
                "What's in the archive?", "What documents do you have?", "how many passages are indexed in the index", "what do you have access to",
                "how many projects do you have", "What projects do you have?", "List the documents in the corpus"],
    "uploads": ["What is the most recent upload?", "most recent upload", "What's my last upload?", "what did i upload last", "What was uploaded most recently?",
                "When did I last upload?", "Show my uploads", "what is the newest file in the archive", "What's the latest document added to the corpus?",
                "what was the last file uploaded", "when was the index last updated", "What was the latest upload?"],
    "status": ["system status", "Is everything working?", "are you online", "how much memory is free"],
    "privacy": ["Does anything leave the building?", "Is this private?", "where does my data go", "are you using the cloud", "Is my data private?"],
}
DOCUMENTS = [
    "What is the most recent RFI at Varrow Way?", "What's the latest revision of the Quorvale plans?", "How many doors are on the Selvarin door schedule?",
    "How many sheets are in the Varrow Way set?", "which window models are specified at Quorvale", "What models of toilet are in the plumbing schedule?",
    "What is the ceiling height in the last upload?", "Summarize the most recent upload", "What does my upload say about guardrails?",
    "how does the TV lift work", "How does the pool cover work at Varrow Way?", "What does the archive say about guardrails?",
    "What's in the archive about pool fences?", "How many documents mention Quorvale?", "what documents are required for a plan check",
    "How do the shear walls work?", "what is the structural model used for the roof", "How many files are required for permit submission?",
    "Is the Vantrell lift installed and running?", "What are the system requirements for the HVAC?", "Is the system loaded for wind?",
    "What are the limits on building height?", "help with the door schedule", "What is the last page of the Quorvale set?", "what did the client upload to the portal in 2021",
    "Where does the data cable go at Pellmore?", "Is the door private at Quorvale?", "does the water leave the building at the roof drain", "when was the building last updated",
]
for topic, questions in SYSTEM.items():
    wrong = [(q, classify(q)) for q in questions if classify(q) != topic]
    check(f"asked about {topic}, it goes to the system's state", not wrong, str(wrong))
wrong = [(q, classify(q)) for q in DOCUMENTS if classify(q) is not None]
check(f"{len(DOCUMENTS)} near misses still go to the documents", not wrong, str(wrong))
check("with a document open, 'how does this work' means the document", classify("How does this work?", in_document=True) is None and classify("How does this work?") == "help")
check("with a document open, 'what is this' means the document", classify("what is this", True) is None and classify("what is this") == "help")
check("but asking about the system itself still works there", classify("What can this system do?", True) == "help" and classify("what is the most recent upload", True) == "uploads")
check("nothing typed is nothing", classify("") is None and classify("   ") is None)


class Stand(BaseHTTPRequestHandler):
    """A model server and an index: what the answers must come from."""
    fail = False
    models_ok = True

    def _send(self, body, status=200):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if not Stand.models_ok:
            return self._send({}, 500)
        if self.path == "/api/tags":
            return self._send({"models": [{"name": "chat:one", "size": 20_000_000_000, "details": {"family": "x", "parameter_size": "14B"}},
                                          {"name": "chat:two", "size": 30_000_000_000, "details": {"family": "x", "parameter_size": "30B"}}]})
        if self.path == "/api/ps":
            return self._send({"models": [{"name": "chat:one", "size": 20_000_000_000}]})
        self._send({}, 404)

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length) or b"{}")
        if Stand.fail:
            return self._send({}, 500)
        if body.get("offset") is None:
            return self._send({"result": {"next_page_offset": 2, "points": [
                {"payload": {"source": "Firm/Jobs/RFI_02-24-2021.pdf", "doc_type": "pdf"}},
                {"payload": {"source": "Firm/Jobs/RFI_02-24-2021.pdf", "doc_type": "pdf"}}]}})
        self._send({"result": {"next_page_offset": None, "points": [{"payload": {"source": "Firm/Scans/old.pdf", "doc_type": "pdf_blind_ocr"}}]}})

    def log_message(self, *a):
        pass


server = HTTPServer(("127.0.0.1", 0), Stand)
threading.Thread(target=server.serve_forever, daemon=True).start()
base = f"http://127.0.0.1:{server.server_port}"
root = Path(tempfile.mkdtemp(prefix="sysinfo-"))
for rel, day in (("Firm/Jobs/RFI_02-24-2021.pdf", 1_500_000_000), ("Firm/Scans/old.pdf", 1_600_000_000)):
    (root / rel).parent.mkdir(parents=True, exist_ok=True)
    (root / rel).write_bytes(b"x")
    os.utime(root / rel, (day, day))
cfg = {"model_endpoint": f"{base}/v1", "vector_store_url": base, "vector_store_collection": "kb", "corpus_root": str(root), "agent_modules": []}


system_info._inventory = lambda c: model_mod.inventory(c, memory=lambda: (121.0, 70.0))  # memory comes from the kernel, supplied here


def job(question, application=ApplicationType.general_assist, **parameters):
    now = datetime.now(timezone.utc)
    return Job(job_id="j1", created_at=now, updated_at=now, application=application, model_tier=ModelTier.everyday,
               input=JobInput(instruction=question, parameters=parameters))


def asked(question, **parameters):
    agent = system_info.for_job(job(question, **parameters), cfg)
    assert agent, question
    return agent.handle(job(question, **parameters))


r = asked("Which models are loaded?", model="chat:two")
a = r.output["answer"]
check("the loaded model comes from the server", "Loaded right now: chat:one." in a, a)
check("every installed model is listed", "chat:one" in a and "chat:two, 30B" in a, a)
check("it says which one answers you", "Your answers come from chat:two" in a, a)
check("it's not flagged, it cites nothing, and it says where it came from", not r.requires_human_review and r.output["sources"] == [] and "system's own state" in r.provenance_summary)

a = asked("How big is the archive?").output["answer"]
check("the archive's numbers are counted, across every page", "2 documents, split into 3 searchable passages" in a, a)
check("scans are told apart", "1 were read from their text and 1 from scans" in a, a)
check("it doesn't claim a project count it hasn't got", "can't give you a count of projects" in a, a)

mine = [{"filename": "Later.pdf", "when": "November 7, 2026 at 9:00 AM PST", "conversation": "Pool"}, {"filename": "Earlier.pdf", "when": "November 1, 2026 at 8:00 AM PST", "conversation": None}]
a = asked("What is the most recent upload?", your_uploads=mine).output["answer"]
check("the most recent upload is this user's real last one", a.startswith('Your most recent upload is Later.pdf, uploaded November 7, 2026 at 9:00 AM PST, in "Pool".'), a)
check("the one before is listed", "- Earlier.pdf, uploaded November 1" in a, a)
check("the archive's newest comes from the file, not its name", "old.pdf (September" in a and "February 24" not in a and "2021" not in a.split("old.pdf")[1], a)
a = asked("What is the most recent upload?", your_uploads=[]).output["answer"]
check("no uploads says so", a.startswith("You haven't uploaded anything yet."), a)
a = asked("What is the most recent upload?").output["answer"]
check("without a history, it doesn't guess", a.startswith("I don't have your upload history"), a)

a = asked("What can you do?").output["answer"]
check("help lists the real capabilities", "Grounded Q&A:" in a and "Research:" in a and "Checklist Drafting" in a, a)
check("what's on hold isn't offered", "Image Refinement" not in a, a)
check("nor is the hidden home", "Assistant:" not in a, a)
cfg_on = {**cfg, "image_refinement_enabled": True}
check("and comes back with its flag", "Image Refinement" in system_info.SystemInfoAgent(cfg_on, "help").handle(job("help")).output["answer"])
a = asked("Is this private?").output["answer"]
check("privacy states the upload retention from the settings", "14 days idle" in a, a)

found = system_info.archive_documents(cfg, "rfi 2021")
check("the archive is searched by name, every word", [d["filename"] for d in found] == ["RFI_02-24-2021.pdf"] and found[0]["folder"] == "Firm/Jobs", str(found))
check("and once per document, however many passages it has", len(system_info.archive_documents(cfg, "firm")) == 2)
check("nothing typed finds nothing", system_info.archive_documents(cfg, "  ") == [])
Stand.fail, Stand.models_ok = True, False
check("with the model server down, it says so", "can't reach the model server" in asked("Which models are loaded?").output["answer"])
check("with the index down, it says so", "can't reach the archive" in asked("How big is the archive?").output["answer"])
a = asked("What is the most recent upload?", your_uploads=mine).output["answer"]
check("uploads still answer with the index down", "Later.pdf" in a and "don't take dates from filenames" in a, a)
a = asked("system status").output["answer"]
check("status names what's down", "Model server: not answering" in a and "Archive index: not answering" in a, a)
Stand.fail, Stand.models_ok = False, True


class NoAgent:
    name = "documents"
    uses_model = True
    called = False

    def handle(self, job):
        NoAgent.called = True
        return SimpleNamespace(output="doc", requires_human_review=False, provenance_summary="docs", log=[])


calls = []
orch = Orchestrator.__new__(Orchestrator)
orch.cfg, orch.resolve, orch.retriever, orch.failures, orch.last_job, orch._results = cfg, lambda *a, **k: NoAgent(), None, 0, None, {}
orch.queue = SimpleNamespace(update=lambda j: None, processed=0)
real_choice = model_mod.choice_for
model_mod.choice_for = lambda c, m: calls.append(m) or m
real_fits = model_mod.require_fits
# run_job's admission check reads free memory from the kernel. Supply it, as for the inventory above,
# so these routing checks don't depend on how much memory the test host has free.
model_mod.require_fits = lambda c, name, memory=None: real_fits(c, name, memory=lambda: (121.0, 70.0))
done = orch.run_job(job("Which models are loaded?", model="chat:two"))
check("through the orchestrator, the job completes without a model or retrieval", done.status == JobStatus.completed and not calls and not NoAgent.called, str(done.log))
check("and doesn't claim a model answered", "model:" not in done.provenance_summary, done.provenance_summary)
done = orch.run_job(job("What is the ceiling height at Varrow Way?", model="chat:two"))
check("a document question still goes to the documents, on the chosen model", NoAgent.called and calls == ["chat:two"] and "model: chat:two" in done.provenance_summary, str(done.log))
check("document jobs are never taken over", system_info.for_job(job("what can you do", application=ApplicationType.document_ingest), cfg) is None)
model_mod.choice_for = real_choice
model_mod.require_fits = real_fits
server.shutdown()
print(f"=== test_system_info: PASS ({len(PASSED)} checks) ===")
