"""Questions about this system itself: what it can do, which models are loaded, what's in the archive, what was uploaded last.

None of that is in the documents, so retrieval only finds something that looks like an answer, such as a date in a filename
read as an upload date. These are answered from the system's real state, with no model and no retrieval, so they work even
when no model fits. The match is deliberately narrow: anything that could be about a project goes to the documents.
"""
from __future__ import annotations

import os
import re
from collections import Counter
from datetime import datetime
from typing import Optional

import requests
from schemas.jobs import ApplicationType, Job

from app.uploads.policy import settings as upload_settings

from .base import TaskAgent, TaskResult

_MODEL_WORD = r"(?:(?:ai|llm|language|local|chat) )?models?"
_ARCHIVE = r"(?:corpus|archive|index|knowledge base|kb|library|database)"
_THE = r"(?:the |your |this |our |my )?"
_THINGS = r"(?:documents?|docs?|files?|pdfs?|passages?|chunks?|records?)"
_SYSTEM = r"(?:system|assistant|app|application|tool|platform|thing|ai|program|software|place)"
_NEW = r"(?:most recent(?:ly)?|latest|last|newest)"
# what an upload question may start with, so "what's the ceiling height in the last upload" stays a question about the upload
_ASK = (r"^(?:(?:can|could|would) you |please )*(?:tell me |show me |give me |list |find )?"
        r"(?:(?:what|which|when)(?:'s| is| was| were| are| did)? )?(?:the |my |your |our )?")
_AFTER = (rf"(?: (?:you have|you've got|i made|i did|in here|here|by me|of mine|file|document|called|named"
          rf"|(?:to|in|on) {_THE}(?:system|{_ARCHIVE})))*$")

_TOPICS: tuple = (
    ("uploads", (
        rf"{_ASK}{_NEW} (?:\w+ )?(?:uploads?|uploaded)(?: \w+)?{_AFTER}",
        r"^(?:what|which)(?: \w+){0,2} (?:did i|have i) (?:\w+ )?upload(?:ed)?(?: \w+)?$",
        r"^when did i (?:\w+ )?upload(?: \w+)?$",
        r"^(?:what(?:'s| is| are| were)? |list |show |show me )my (?:recent |latest |last )?uploads?$",
        rf"{_ASK}{_NEW} (?:\w+ )?(?:document|file|doc|pdf)s? (?:in|added to|added|uploaded to|indexed in|indexed|ingested)(?: {_THE}{_ARCHIVE})?$",
        r"^what was (?:\w+ )?(?:added|uploaded|indexed|ingested) (?:last|most recently)$",
        rf"^when was {_THE}{_ARCHIVE} (?:last )?(?:updated|indexed|built)$",
    )),
    ("models", (
        rf"^(?:which|what) {_MODEL_WORD} (?:are|is) (?:currently |now |right now )?(?:loaded|running|installed|available|active|in use|being used|on (?:this|the) (?:machine|system|server|box)|here|there)(?: right now| now)?$",
        rf"^(?:which|what) {_MODEL_WORD} (?:are you|am i|is this|answered|answers|do you|does this|can i|is answering|are there|have you)\b.*$",
        rf"^(?:is|are) (?:a |any |the )?{_MODEL_WORD} loaded$",
        r"^what are you running(?: on)?$",
        rf"^(?:list|show|show me) (?:the |your |all )*{_MODEL_WORD}$",
    )),
    ("archive", (
        rf"^how (?:many|much) (?:\w+ )?{_THINGS}(?: (?:are|is))?(?: there)?(?: indexed| stored| loaded)?(?: (?:in|on|inside) {_THE}{_ARCHIVE})$",
        rf"^how (?:many|much) (?:\w+ )?{_THINGS} (?:do you have|have you got|you have|does it have)(?: indexed| stored| loaded| access to)?$",
        rf"^how many projects (?:are (?:there )?)?(?:do you have|have you got|you have|in {_THE}{_ARCHIVE})$",
        rf"^how (?:big|large) is {_THE}{_ARCHIVE}$",
        rf"^{_THE}{_ARCHIVE} (?:stats|statistics|size|summary)$",
        rf"^what(?:'s| is| do you have)? in {_THE}{_ARCHIVE}$",
        rf"^what (?:documents?|files?|projects?|records|data|information) (?:do you have|have you got|does it have)(?: indexed| stored| access to)?(?: in {_THE}{_ARCHIVE})?$",
        rf"^what (?:documents?|files?|projects?|records) are (?:indexed |stored )?in {_THE}{_ARCHIVE}$",
        r"^what do you have access to$",
        rf"^(?:list|show|show me) (?:the |your |all )*(?:projects|documents|files) in {_THE}{_ARCHIVE}$",
    )),
    ("status", (
        r"^(?:what is |what's )?(?:the )?system status$",
        rf"^(?:is|are) (?:the )?(?:{_SYSTEM}|everything|services?|all services|all the services) (?:up|running|working|ok|okay|online|healthy)$",
        r"^are you (?:up|online|working|running)$",
        r"^how much (?:memory|ram|vram) (?:is |do you have |does it have )?(?:left|free|available|used|in use)?$",
    )),
    ("privacy", (
        r"^(?:does|do|will|can) (?:anything|any of (?:this|it)|this|it|data|my \w+|our \w+|the (?:data|documents?|files?|questions?|uploads?)|what i \w+) (?:ever )?(?:leave|go outside) (?:the )?(?:building|office|network|premises)$",
        r"^where (?:does|do|is|are) (?:my |the |our )?(?:data|documents?|files?|uploads?|questions?)(?: go| get sent| kept| stored| sent)?$",
        rf"^(?:is|are) (?:this|my|the|our) (?:{_SYSTEM}|data|documents?|files?|uploads?|questions?) (?:private|confidential|secure|safe)$",
        r"^(?:do|are) you (?:use|using|connected to|talk to|on|send \w+ to) (?:the )?(?:internet|cloud|chatgpt|openai|anthropic|claude)$",
        r"^is this private$",
    )),
    ("help", (
        rf"^what can (?:you|this|(?:the|this) {_SYSTEM}) do(?: here)?$",
        r"^(?:what do you do|what are you|who are you|how do you work|how can you help(?: me)?|help|help me|i need help)$",
        rf"^(?:what is|what's) this {_SYSTEM}$",
        rf"^how (?:does|do) (?:this|the|your) {_SYSTEM} work$",
        rf"^how (?:do|should|can) i use (?:this|you|the {_SYSTEM}|this {_SYSTEM})$",
        r"^what can i (?:ask|ask you|do|do here|use this for)$",
        r"^what are (?:your|the) (?:capabilities|features|limits|limitations)$",
        r"^what are you (?:able to do|capable of|good at|for)$",
    )),
)
_COMPILED = tuple((topic, tuple(re.compile(p) for p in patterns)) for topic, patterns in _TOPICS)
# With a document open, these mean the document.
_DEICTIC = re.compile(r"^(?:how does this work|what is this|what's this|what can this do|how many (?:\w+ )?(?:pages|sheets))$")
_BARE = re.compile(r"^(?:how does this work|what is this|what's this)$")


def _normal(question: str) -> str:
    q = question.lower().replace("\u2019", "'").strip()
    q = re.sub(r"\s+", " ", q).strip(" ?!.,:;\"")
    return re.sub(r"^(?:hi|hello|hey|ok|okay|so|um)[, ]+", "", q)


def classify(question: str, in_document: bool = False) -> Optional[str]:
    """The topic, if this asks about the system itself. Otherwise None, and it goes to the documents as usual."""
    q = _normal(question or "")
    if _BARE.match(q):
        return None if in_document else "help"
    if in_document and _DEICTIC.match(q):
        return None
    for topic, patterns in _COMPILED:
        if any(p.match(q) for p in patterns):
            return topic
    return None


def _inventory(cfg: dict) -> dict:
    from app.orchestrator import models  # the orchestrator imports this package
    return models.inventory(cfg)


def _archive_rows(cfg: dict) -> list:
    """One row per passage, payload only, read straight from the index. Read-only."""
    url = str(cfg.get("vector_store_url") or "").rstrip("/")
    name = cfg.get("vector_store_collection")
    rows, offset = [], None
    while True:
        body = {"limit": 1000, "with_vector": False, "with_payload": ["source", "doc_type"]}
        if offset is not None:
            body["offset"] = offset
        res = requests.post(f"{url}/collections/{name}/points/scroll", json=body, timeout=15)
        res.raise_for_status()
        result = res.json()["result"]
        rows += [p.get("payload") or {} for p in result["points"]]
        offset = result.get("next_page_offset")
        if offset is None:
            return rows


def archive_documents(cfg: dict, query: str, limit: int = 30) -> list:
    """The archive's documents whose path has every word of the query in it, by name. Read-only."""
    words = [w for w in re.split(r"\W+", (query or "").lower()) if w]
    if not words:
        return []
    seen, out = set(), []
    for row in _archive_rows(cfg):
        source = str(row.get("source") or "")
        if source in seen or not all(w in source.lower() for w in words):
            continue
        seen.add(source)
        folder, _, name = source.rpartition("/")
        out.append({"source": source, "filename": name, "folder": folder})
        if len(out) >= limit:
            break
    return sorted(out, key=lambda d: d["filename"].lower())


def _newest_file(cfg: dict, sources: set) -> Optional[tuple]:
    """(filename, modified date) of the newest file in the archive, by the file itself. Never by what's in its name."""
    root = cfg.get("corpus_root")
    newest = None
    if not root:
        return None
    for source in sources:
        try:
            mtime = os.stat(os.path.join(root, source)).st_mtime
        except OSError:
            continue
        if newest is None or mtime > newest[0]:
            newest = (mtime, source)
    return (os.path.basename(newest[1]), datetime.fromtimestamp(newest[0]).strftime("%B %-d, %Y")) if newest else None


def _gb(value: float) -> str:
    return f"{value:.0f} GB"


def _models_answer(cfg: dict, job: Job) -> str:
    try:
        inv = _inventory(cfg)
    except Exception:  # noqa: BLE001 — the answer is that it can't be reached
        return "I can't reach the model server right now, so I can't say which models are loaded. Your administrator can check it."
    loaded = [m["name"] for m in inv["models"] if m["loaded"]]
    lines = [f"Loaded right now: {', '.join(loaded)}." if loaded else "No chat model is loaded right now. The next question loads one, which takes a little while."]
    lines.append("Installed on this machine:")
    for m in inv["models"]:
        lines.append(f"- {m['name']}, {m['parameters']} parameters, {m['size_gb']} GB, {'loaded' if m['loaded'] else 'not loaded'}"
                     + (f", last load took {m['last_load_seconds']} s" if m.get("last_load_seconds") else ""))
    chosen = job.input.parameters.get("model")
    if chosen:
        lines.append(f"Your answers come from {chosen}. The label under the message box changes that.")
    lines.append(f"Memory: {_gb(inv['memory_available_gb'])} free of {_gb(inv['memory_total_gb'])}.")
    return "\n".join(lines)


def _archive_answer(cfg: dict) -> str:
    try:
        rows = _archive_rows(cfg)
    except Exception:  # noqa: BLE001
        return "I can't reach the archive's index right now, so I can't give its numbers. Your administrator can check it."
    docs = {r.get("source"): r for r in rows if r.get("source")}
    kinds = Counter(r.get("doc_type") for r in docs.values())
    scanned = sum(n for kind, n in kinds.items() if "ocr" in str(kind))
    lines = [f"The shared archive holds {len(docs):,} documents, split into {len(rows):,} searchable passages."]
    if scanned:
        lines.append(f"{len(docs) - scanned:,} were read from their text and {scanned:,} from scans.")
    folders = Counter("/".join(str(s).split("/")[:-1]) for s in docs)
    if folders:
        lines.append("Where most of them are:")
        lines += [f"- {folder or '(top level)'}: {n}" for folder, n in folders.most_common(6)]
    lines.append("The index doesn't record a project for each document, so I can't give you a count of projects. "
                 "Documents you upload stay with their conversation and aren't added to the archive.")
    return "\n".join(lines)


def _when(item: dict) -> str:
    conversation = f', in "{item["conversation"]}"' if item.get("conversation") else ""
    return f"{item.get('filename')}, uploaded {item.get('when')}{conversation}"


def _uploads_answer(cfg: dict, job: Job) -> str:
    mine = job.input.parameters.get("your_uploads")
    if mine:
        lines = [f"Your most recent upload is {_when(mine[0])}."]
        if len(mine) > 1:
            lines.append("Before that:")
            lines += [f"- {_when(item)}" for item in mine[1:]]
    elif mine is None:
        lines = ["I don't have your upload history for this question."]
    else:
        lines = ["You haven't uploaded anything yet."]
    try:
        newest = _newest_file(cfg, {r.get("source") for r in _archive_rows(cfg) if r.get("source")})
    except Exception:  # noqa: BLE001
        newest = None
    note = "The shared archive doesn't record when each document was added."
    if newest:
        note += (f" By the files themselves, the most recently changed is {newest[0]} ({newest[1]}), "
                 "which is when that file last changed, not when it was added.")
    lines.append(f"{note} I don't take dates from filenames.")
    return "\n".join(lines)


def _status_answer(cfg: dict) -> str:
    lines = []
    try:
        inv = _inventory(cfg)
        loaded = [m["name"] for m in inv["models"] if m["loaded"]]
        lines.append(f"Model server: up, {len(inv['models'])} models installed, {len(loaded)} loaded"
                     + (f" ({', '.join(loaded)})" if loaded else "") + ".")
        lines.append(f"Memory: {_gb(inv['memory_available_gb'])} free of {_gb(inv['memory_total_gb'])}.")
    except Exception:  # noqa: BLE001
        lines.append("Model server: not answering.")
    try:
        rows = _archive_rows(cfg)
        lines.append(f"Archive index: up, {len(rows):,} passages.")
    except Exception:  # noqa: BLE001
        lines.append("Archive index: not answering.")
    return "\n".join(lines)


def _privacy_answer(cfg: dict) -> str:
    keep = upload_settings(cfg)["retain_days"]
    return ("Your questions and documents are handled on your organization's own machines. The models answering you run here, "
            "and nothing you ask or upload is sent to an outside AI service.\n"
            f"What you upload stays with its conversation, only you can see it, and it's dropped after {keep} days idle unless you keep it. "
            "It isn't added to the shared archive.\n"
            "If your administrator turns web search on, that's the one exception, and only when you run it yourself: the words you search for go out to the search provider.")


def _help_answer(cfg: dict) -> str:
    from .registry import capabilities_report
    modes = [m for m in capabilities_report(cfg)["modes"] if not m.get("hidden")]
    lines = ["I answer questions from your organization's document archive and from documents you upload here, on your organization's own machines.",
             "What you can do:"]
    lines += [f"- {m['label']}: {m['blurb']}" for m in modes]
    lines += ["How answers work: I look through the documents, answer from what I find, and cite it. If nothing answers the question, I say so instead of guessing. "
              "I assist and don't certify: anything that needs your judgement is flagged for review, and research and plan reviews always are.",
              "To upload a document, use the + beside the message box. The label under the box shows which model answers you and lets you change it.",
              "You can also ask me about the system itself: which models are loaded, what's in the archive, or what you uploaded last."]
    return "\n".join(lines)


class SystemInfoAgent(TaskAgent):
    application = ApplicationType.general_assist
    name = "system_info"
    uses_model = False

    def __init__(self, cfg: dict, topic: str):
        super().__init__(cfg)
        self.topic = topic

    def handle(self, job: Job) -> TaskResult:
        answer = {"uploads": lambda: _uploads_answer(self.cfg, job), "models": lambda: _models_answer(self.cfg, job),
                  "archive": lambda: _archive_answer(self.cfg), "status": lambda: _status_answer(self.cfg),
                  "privacy": lambda: _privacy_answer(self.cfg), "help": lambda: _help_answer(self.cfg)}[self.topic]()
        return TaskResult(job.application, output={"answer": answer, "sources": [], "citations": []},
                          requires_human_review=False,
                          provenance_summary="from the system's own state, not the documents",
                          detail=f"system answer: {self.topic}", log=[f"system answer: {self.topic}"])


def for_job(job: Job, cfg: dict) -> Optional[SystemInfoAgent]:
    """The agent for this job if it asks about the system. Only for the questions a person types, not document jobs."""
    if job.application != ApplicationType.general_assist:
        return None
    topic = classify(job.input.instruction or "", bool(job.input.parameters.get("session_id")))
    return SystemInfoAgent(cfg, topic) if topic else None
