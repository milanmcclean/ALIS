"""A fictional five-page ROM ("Brackenfell Lodge") and the plumbing to ask the real answer path about it.

Every name and figure here is made up. The document is shaped the way a real text-layer ROM extracts:

  page 1  cover
  page 2  systems narrative, long enough to be stored as two chunks
  page 3  more narrative
  page 4  a client questionnaire with the stated QUANTITIES, long enough for two chunks, and carrying lines with
          two numbers on them ("TVs between 60" - 100"", "Enhanced ($18K - 32K)") that are NOT a budget table
  page 5  the Low / High budget table with a stated total

Budget table (fictional), in document order:

    line item                                   Low        High
    Structured Cabling                       58,410     104,880
    Network and Wi-Fi                        11,260      27,945
    Lighting Control System                  96,300     188,640
    Motorized Shading                       131,700     352,190
    Intrusion and Fire Detection             18,950      81,420
    Surveillance Cameras                     24,800      79,360
    Entry Intercom                            2,140       5,275
    Distributed Audio                        97,520     243,815
    Televisions                              51,640     207,330
    Media Room                               15,900      29,480
    Home Control                             60,250      91,705
    Architectural Finishes & Concealment     97,520     288,460
    Total Range                             666,390   1,700,500

The largest High figure is mid-table; the second largest is the LAST row, whose label carries its Low figure on
the same line; a Lighting row sits between them in document order (the item the wrong production answer put
second). The second-largest item's share is 16.96...%, so truncating gives 16.9% and correct rounding 17.0%.

The tests work their expected values out from ROWS below with their own arithmetic, never from the engine.
"""
from __future__ import annotations

import sys
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import answer_path_harness as H  # noqa: E402

FILENAME = "Brackenfell Lodge ROM.pdf"
CURATED_FILENAME = "Tarnwick House budget.pdf"

# (label, low, high, section heading printed before it or None)
ROWS = [
    ("Structured Cabling", 58410, 104880, "Infrastructure:"),
    ("Network and Wi-Fi", 11260, 27945, None),
    ("Lighting Control System", 96300, 188640, "Lighting Controls and Shades Budget"),
    ("Motorized Shading", 131700, 352190, None),
    ("Intrusion and Fire Detection", 18950, 81420, "Security and Communications:"),
    ("Surveillance Cameras", 24800, 79360, None),
    ("Entry Intercom", 2140, 5275, None),
    ("Distributed Audio", 97520, 243815, "Entertainment:"),
    ("Televisions", 51640, 207330, None),
    ("Media Room", 15900, 29480, None),
    ("Home Control", 60250, 91705, ""),
    ("Architectural Finishes & Concealment", 97520, 288460, None),
]
LOW_TOTAL = sum(r[1] for r in ROWS)
HIGH_TOTAL = sum(r[2] for r in ROWS)
assert (LOW_TOTAL, HIGH_TOTAL) == (666390, 1700500)


def money(n) -> str:
    return f"${int(n):,}"


def pct(value, total, places=1) -> str:
    q = Decimal(10) ** -places
    return str((Decimal(value) / Decimal(total) * 100).quantize(q, rounding=ROUND_HALF_UP))


def top(rows=ROWS, n=3, column=2, largest=True) -> list:
    """The n rows with the largest (or smallest) value in `column`, worked out here."""
    return sorted(rows, key=lambda r: r[column], reverse=largest)[:n]


def budget_page(rows=ROWS, *, headers=("Low", "High"), total_label="Total Range:", totals=None,
                inline_last=True, value_order=("low", "high"), with_total=True) -> str:
    """The budget page as a text layer extracts it: each label on its own line followed by its two figures on
    their own lines, section headings with no figures, the last label carrying its first figure inline, and a
    total line whose two figures sit together."""
    out = ["BRACKENFELL   I    LODGE   I   ESTATE", "", "", "BUDGET", "", "Home Square Footage: 16,240",
           "-Main Level: 12,460", "-Lower Level/Mechanical/Garage: 3,780", ""]
    out += list(headers)
    for i, (label, low, high, section) in enumerate(rows):
        if section is not None:
            if section:
                out += [section, "", ""]
            else:
                out += ["", ""]
        first, second = (low, high) if value_order == ("low", "high") else (high, low)
        if inline_last and i == len(rows) - 1:
            out += [f"{label} {first:,} ", f"{second:,}"]
        else:
            out += [f"    {label} Budget ", f"{first:,} ", f"{second:,}"]
    if with_total:
        lo, hi = totals or (sum(r[1] for r in rows), sum(r[2] for r in rows))
        a, b = (lo, hi) if value_order == ("low", "high") else (hi, lo)
        out += [total_label, f"${a:,} ${b:,}"]
    return "\n".join(out)


PAGE1 = ("BRACKENFELL   I    LODGE   I   ESTATE\n\nRough Order of Magnitude\nLow-Voltage and Technology Systems\n\n"
         "Brackenfell Lodge Residence\nPrepared for the Owner's Representative\nLocation: Marrowmere, WA\n")

PAGE2 = ("BRACKENFELL   I    LODGE   I   ESTATE\n\nSCOPE NARRATIVE\n\n"
         "This rough order of magnitude describes the technology systems proposed for the residence. The approach is "
         "brand agnostic: equipment manufacturers and model numbers are selected later, during design development, "
         "and nothing in this document selects a specific product.\n\n"
         "Network: the range runs from standard Wi-Fi access points on Cat6 wiring to a multi-layer managed network "
         "with Cat6a and optical fiber connections for video endpoints and redundant switching.\n\n"
         "Lighting: the range runs from static lighting control to Dim-to-Warm, Tunable White and full RGBWW "
         "fixtures with whole-house and exterior scene control.\n\n"
         "Alarm and Security: the range runs from standard 4MP cameras with a standard-capacity recorder to "
         "AI-powered 8MP cameras with extended retention. Access control ranges from a video doorbell to advanced "
         "credentialed entry at gates and doors.\n\n"
         "Shading: motorized shades are proposed throughout, wired or battery powered depending on the opening, "
         "with fabric selections by others.\n\n"
         "Audio and Video: distributed audio ranges from background music to higher-quality sound with "
         "architectural speakers; televisions are sized by room; one media room is planned.\n\n"
         "Control: a single-app home control system ties music, television, lights, climate, alarm, shades, "
         "cameras, pool, locks, gates and garage together.\n\n"
         "Power: whole-house backup is discussed as an option, from battery backup of the equipment racks to "
         "generator and solar integration.\n")

PAGE3 = ("BRACKENFELL   I    LODGE   I   ESTATE\n\nASSUMPTIONS AND EXCLUSIONS\n\n"
         "Pricing assumes new construction with open framing. Budget brackets reflect feature levels, not final "
         "equipment selections. Fixture and shade fabric selections are by others. Electrical rough-in by the "
         "electrical contractor. Permits, engineering stamps and structural backing are excluded. The design team "
         "will confirm quantities and locations during design development.\n")

PAGE4 = ("BRACKENFELL   I    LODGE   I   ESTATE\n\n\n\n\n\nCountry:  \nUnited States \n \nZip / Postal Code:  \n98290 \n \n"
         "Square Feet \n16,200 \n \nDescribe the cost-of-living / cost of labor for your \narea: \nExpensive \n \n"
         "Wiring Situation:  \nNew Construction \n \nHow extensive / future-ready would you like your \nhome's wiring to "
         "be?:  \nFull Technology Package  \n \nHow about Wi-Fi? :  \nConsumer-grade \n \n"
         "Music: Higher-quality sound or higher-grade \narchitectural finishes.:  \nYes: 9 zones \n \n"
         "Music: Basic Background Music:  \nYes: 22 Zones \n \nTVs between 60\" - 100\" diagonal size :  \nYes: 11 \n \n"
         "TVs between 32\" - 55\" diagonal size :  \nYes: 2 \n \nDo you plan on outfitting a room in your house \n"
         "with a surround sound system?:  \nEnhanced ($18K - 32K) \n \nDo you want a security and fire detection \n"
         "system? : \nYes \n \nHow many security cameras do you think you \nneed to cover your home? :  \n19 \n \n"
         "Do you need an access control / entry \nintercom? :  \nYes \n \n    Entry level (video doorbell only): \n0 \n \n"
         "    Advanced access control: \n1 \n \nDo you want a lighting control system for the \nwhole house? :  \n"
         "Yes, for the whole house and \nexterior \n \nDo you want high-quality architectural lighting? :  \nNo \n \n"
         "Do you want any motorized shading?: \nYes: 48 \n \nDo you want to control your house through \n"
         "different multiple apps? :  \nSingle App \n \nWhat home systems do you want to control on a \nsingle app?:  \n"
         "Music, tv, lights, climate, alarm, \nshades, cameras, pool, locks, \ngates, garage \n \n"
         "Does this home require very high-end \narchitectural finishes that would apply to the \n"
         "home's technology systems?: \nYes")

PAGE5 = budget_page()
PAGES = [(1, PAGE1), (2, PAGE2), (3, PAGE3), (4, PAGE4), (5, PAGE5)]

# A curated organization record that would be a WRONG source for any question about the uploaded document.
CURATED = [(1, "Tarnwick House budget summary. Total budget $2,400,000. The three highest budget line items are "
               "Pool Automation $512,000, Motorized Shading $431,000 and Lighting Control System $388,000. The "
               "selected automation processor is the Orrin HX-900. Music zones: 40. Televisions: 21. Surveillance "
               "cameras: 30. Motorized shades: 77.")]

QUANTITIES_ANSWER = (
    "The uploaded document (Brackenfell Lodge ROM.pdf, page 4) states:\n\n"
    "- Music zones: 22 zones (basic background music) and 9 zones (higher-quality sound or higher-grade "
    "architectural finishes), totaling 31 music zones.\n"
    "- Televisions: 11 TVs between 60\" - 100\" diagonal size and 2 TVs between 32\" - 55\" diagonal size, totaling "
    "13 televisions.\n"
    "- Surveillance cameras: 19 cameras.\n"
    "- Motorized shades: 48 units.\n\n"
    "These values are directly stated on page 4 of the document.")

Q_QUANTITIES = ("Using only the uploaded Brackenfell Lodge ROM.pdf, identify the total number of music zones, "
                "televisions, surveillance cameras, and motorized shades. Include any stated breakdowns. Cite page 4 "
                "and do not use other documents or organizational knowledge-base records.")
Q_CRITICISM = ('The document quantities are correct and cite page 4, but the answer includes an unrelated budget total '
               'and exposes internal computation instructions beginning "COMPUTED FROM THE SOURCE TABLE." The interface '
               'also continues displaying persistent document and checklist controls beneath the latest response, '
               'obstructing the conversation. The source answer is correct, but the overall response and presentation '
               'are not acceptable.')
Q_RANKING = ("Using only page 5 of the uploaded Brackenfell Lodge ROM.pdf, identify the three individual budget line "
             "items with the highest high-end estimates, ranked from highest to lowest. For each, show the category "
             f"name, dollar amount, and percentage of the stated {money(HIGH_TOTAL)} high-end total, rounded to one "
             "decimal place. Show the division equation for each percentage and cite page 5. Do not combine "
             "categories, use other documents, or include unrelated calculations.")
Q_MISSING_SPEC = ("Using only the uploaded Brackenfell Lodge ROM.pdf, identify the exact manufacturer and model number "
                  "of:\n\n1. The selected home automation processor.\n2. The selected motorized shade motors.\n"
                  "3. The selected security surveillance cameras.\n\nFor each item, cite the document page supporting "
                  "the selection. If the document does not specify an exact manufacturer and model, explicitly state "
                  "\"Not specified in the ROM.\"\n\nDistinguish proposed system capabilities from actual equipment "
                  "selections. Do not use organizational knowledge-base records, other projects, assumptions, or "
                  "product recommendations.")
MISSING_SPEC_ANSWER = (
    "1. The selected home automation processor: Not specified in the ROM.  \n"
    "2. The selected motorized shade motors: Not specified in the ROM.  \n"
    "3. The selected security surveillance cameras: Not specified in the ROM.  \n\n"
    "Supporting evidence: The document states the approach is brand agnostic and lists only budget brackets and "
    "feature levels (e.g., \"standard 4MP cameras\" to \"AI-powered 8MP cameras\") without specifying exact "
    "manufacturers or model numbers for any of the equipment. No model or brand is named for the processor, shade "
    "motors, or cameras.  \n\n[src: uploaded-document: Brackenfell Lodge ROM.pdf p.2 sheet p2]")


def wrong_production_shape(rows=ROWS, total=None) -> str:
    """The shape of the wrong production answer: rank 1 right; rank 2 a smaller item (the lighting row); rank 3
    the true second with its percentage TRUNCATED instead of rounded; each with a division equation and a
    citation. Built from this fixture's own figures."""
    total = total or sum(r[2] for r in rows)
    by = {r[0]: r for r in rows}
    ordered = top(rows)
    first, second = ordered[0], ordered[1]
    lighting = by["Lighting Control System"]

    def trunc(v):
        return str((Decimal(v) / Decimal(total) * 100).quantize(Decimal("0.1"), rounding="ROUND_DOWN"))

    src = "[src: uploaded-document: Brackenfell Lodge ROM.pdf p.5 sheet p5]"
    return (f"1. {first[0]} Budget — {money(first[2])} ({first[2]:,} ÷ {total:,} = {pct(first[2], total)}% of the "
            f"{money(total)} high-end total) {src}  \n"
            f"2. {lighting[0]} Budget — {money(lighting[2])} ({lighting[2]:,} ÷ {total:,} = {pct(lighting[2], total)}% "
            f"of the {money(total)} high-end total) {src}  \n"
            f"3. {second[0]} — {money(second[2])} ({second[2]:,} ÷ {total:,} = {trunc(second[2])}% of the "
            f"{money(total)} high-end total) {src}")


def correct_model_answer(rows=ROWS, total=None) -> str:
    total = total or sum(r[2] for r in rows)
    src = "[src: uploaded-document: Brackenfell Lodge ROM.pdf p.5 sheet p5]"
    return "\n".join(f"{i}. {r[0]} Budget — {money(r[2])} ({r[2]:,} ÷ {total:,} = {pct(r[2], total)}% of the "
                     f"{money(total)} high-end total) {src}" for i, r in enumerate(top(rows), 1))


# ------------------------------------------------------------------------------------------ plumbing
def chunked_store(embedder, pages, *, filename=FILENAME, scope="session", drop=()):
    """A Qdrant-shaped store holding `pages` chunked by the REAL chunk_document, exactly as an upload stores them.
    `drop` removes (page, chunk_index) entries, to model a page that is only partly present."""
    from training.rag.ingestion import chunk_document
    st = H.FakeStore()
    for page, text in pages:
        prov = {"source_scope": scope, "source_filename": filename, "source_relpath": filename,
                "source_page": page, "source_sheet": f"p{page}", "content_kind": "vector"}
        for c in chunk_document(text, source=f"up-1/{filename}#p{page}", doc_type="upload_pdf",
                                ingest_run="upload-up-1", extra_provenance=prov):
            if (page, c.provenance["chunk_index"]) in drop:
                continue
            st.add(f"{scope}::{page}::{c.provenance['chunk_index']}", embedder.embed(c.text),
                   {"text": c.text, **c.provenance})
    return st


def retriever_for(question, pages=PAGES, *, with_curated=True, drop=(), whole_document=True, extra_queries=()):
    """The real SessionRetriever over the real QdrantRetriever, with the curated boundary decided exactly as the
    orchestrator decides it (app/orchestrator/orchestrator.py: restricted when the request is document-only or a
    whole-document coverage question)."""
    from app.query_scope import document_coverage_intent, document_only_request
    from app.uploads.retrieval import SessionRetriever
    from training.rag.retrieval import QdrantRetriever
    emb = H.Embedder([t for _, t in pages] + [t for _, t in CURATED], [question, *extra_queries])
    sess = QdrantRetriever(store=chunked_store(emb, pages, drop=drop), embed_fn=emb.many, min_score=0.0)
    if not whole_document:
        sess.document_passages = lambda query, limit=120: []      # a backend that can only do top-k
    curated = None
    if with_curated:
        curated = QdrantRetriever(store=chunked_store(emb, CURATED, filename=CURATED_FILENAME, scope="curated"),
                                  embed_fn=emb.many, min_score=0.0, rerank_fn=H._lexical_rerank)
    restricted = document_only_request(question) or document_coverage_intent(question) is not None
    return SessionRetriever(sess, curated, curated_k=3, curated_reference=not restricted)


class ScriptedLLM:
    """Returns a scripted reply and records every prompt it was given."""

    def __init__(self, reply):
        self.reply = reply
        self.prompts: list = []
        self.systems: list = []

    def complete_meta(self, prompt, *, system=None, tier=None, max_tokens=512, temperature=0.3):
        from app.agents.core.base import CompletionResult
        self.prompts.append(prompt)
        self.systems.append(system)
        text = self.reply(prompt) if callable(self.reply) else self.reply
        return CompletionResult(text=text, finish_reason="stop", empty=not text.strip(), truncated=False)

    def complete(self, prompt, **kw):
        return self.complete_meta(prompt, **kw).text


FLAGS = {"vector_store_backend": "fake", "model_endpoint": None,
         # the production evidence configuration: tables + contract on; direct-document and project-revision off
         "evidence_tables_enabled": True, "evidence_contract_enabled": True,
         "evidence_direct_document_enabled": False, "evidence_project_revision_enabled": False}


class patched_model:
    """Route every model call the answer path makes to `llm`, and give the session a coverage record."""

    def __init__(self, llm, *, sheets_total=5, sheets_indexed=5, pending=0):
        self.llm = llm
        self.cov = {"uploads": 1, "pending": pending, "sheets_indexed": sheets_indexed, "sheets_total": sheets_total}

    def __enter__(self):
        import app.agents.core as core
        import app.agents.core.base as base
        import app.uploads.sessions as sessions
        self._saved = (base.LLMClient, core.LLMClient, sessions.coverage)
        base.LLMClient = lambda cfg, **kw: self.llm
        core.LLMClient = lambda cfg, **kw: self.llm
        sessions.coverage = lambda cfg, sid: dict(self.cov)
        return self

    def __exit__(self, *exc):
        import app.agents.core as core
        import app.agents.core.base as base
        import app.uploads.sessions as sessions
        base.LLMClient, core.LLMClient, sessions.coverage = self._saved
        return False


def ask(question, reply, *, pages=PAGES, mode="knowledge_qa", cfg=None, session_id="conv-nf", **retr):
    """Run one question through the real task agent (general_assist -> knowledge_qa / plain chat) and return
    (TaskResult, ScriptedLLM). The answer under test is result.output["answer"]: what the user reads."""
    from app.agents.tasks.general_assist import GeneralAssistAgent
    llm = reply if isinstance(reply, ScriptedLLM) else ScriptedLLM(reply)
    retriever = retriever_for(question, pages, **retr)
    job = H.make_job(question, session_id=session_id, mode=mode)
    with patched_model(llm):
        result = GeneralAssistAgent(cfg or FLAGS, retriever=retriever).handle(job)
    return result, llm


def passage(text, page, chunk=0, *, filename=FILENAME, scope="session"):
    """One passage as the retriever would hand it to the Executor."""
    from training.rag.retrieval import QdrantRetriever
    return QdrantRetriever(store=None, embed_fn=lambda xs: [0.0])._passage(
        {"text": text, "source_scope": scope, "source_filename": filename, "source_relpath": filename,
         "source_page": page, "source_sheet": f"p{page}", "chunk_index": chunk,
         "source": f"up-1/{filename}#p{page}"}, 0.9)

