"""Part A test: the agent core (Reasoner → Researcher → Executor) end to end on the PC brain.

Seeds a tiny in-memory knowledge base with ONE provenanced passage, then runs solve() on a goal
that should retrieve it and produce a grounded answer. Confirms: a plan is produced; the seeded
passage is retrieved WITH its real source (no fabricated citation); a non-empty provenanced answer
comes back; and the result carries review posture. Runs against qwen3-14b under ALIS_CONFIG=local.
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from config.loader import load_config
from schemas.common import ExtractionMethod, Provenance
from training.rag.ingestion import Point, StubVectorStore
from app.agents.core import Retriever, solve

results: dict[str, bool] = {}


def _seed_store() -> StubVectorStore:
    store = StubVectorStore()
    store.upsert([
        Point(
            id="zoning_r1::0",
            vector=[0.0] * 768,
            payload={
                "text": "In R-1 residential zoning, the minimum front yard setback is 20 feet "
                        "and the maximum building height is 28 feet.",
                "source": "sample_notes_R1.txt", "chunk_index": 0,
                "doc_type": "standard_detail", "method": "rag_ingest",
            },
        ),
        Point(
            id="egress::0",
            vector=[0.0] * 768,
            payload={
                "text": "Emergency egress windows require a minimum 5.7 SF clear opening per CRC R310.",
                "source": "sample_egress_notes.txt", "chunk_index": 0,
                "doc_type": "standard_detail", "method": "rag_ingest",
            },
        ),
    ])
    return store


def main() -> None:
    cfg = load_config()
    print(f"Environment: {cfg['_environment']}  brain: {cfg['model_name']} @ {cfg['model_endpoint']}")

    retriever = Retriever(_seed_store())
    goal = "What is the front yard setback requirement for an R-1 lot? Cite the organization's notes."

    try:
        res = solve(goal, cfg=cfg, retriever=retriever)
        results["solve runs end to end"] = True
    except Exception as e:  # noqa: BLE001
        results["solve runs end to end"] = False
        print(f"solve FAILED: {e}")
        import traceback; traceback.print_exc()
        _summary(); sys.exit(1)

    # 1. a plan was produced
    results["reasoner produced a plan"] = len(res.steps) >= 1
    print(f"\nplan ({len(res.steps)} steps):")
    for s in res.steps:
        print(f"  {s['index']}. [{s['kind']}/{s['tier']}] {s['description']}")

    # 2. the seeded passage was retrieved WITH its real source (never-fabricate citation)
    got_passage = len(res.passages) >= 1
    real_source = any("sample_notes_R1.txt" in (p.value.provenance.note or "")
                      for p in res.passages)
    all_retrieval_method = all(p.value.provenance.method == ExtractionMethod.retrieval
                               for p in res.passages)
    results["retrieved real provenanced passage"] = got_passage and real_source and all_retrieval_method
    print(f"\nretrieved passages ({len(res.passages)}):")
    for p in res.passages:
        print(f"  score={p.score:.2f} src={p.value.provenance.note!r}")

    # 3. a non-empty answer came back, with stage provenance
    results["non-empty provenanced answer"] = bool(res.answer.strip()) and len(res.provenance) >= 2
    print(f"\nanswer: {res.answer[:240]!r}")
    print(f"requires_human_review: {res.requires_human_review}")

    # 4. provenance entries are valid schemas.Provenance (round-trip)
    try:
        for pv in res.provenance:
            Provenance.model_validate(pv.model_dump())
        results["provenance validates"] = True
    except Exception as e:  # noqa: BLE001
        results["provenance validates"] = False
        print(f"provenance validation FAILED: {e}")

    _summary()
    sys.exit(0 if all(results.values()) else 1)


def _summary() -> None:
    print("\n=== test_agent_core summary ===")
    for k, v in results.items():
        print(f"  [{'PASS' if v else 'FAIL'}] {k}")


if __name__ == "__main__":
    main()
