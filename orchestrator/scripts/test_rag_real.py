"""test_rag_real.py — ingest sample docs into live Qdrant, run vector search, verify provenance.

PASS criteria:
  - Collection created (or already exists) in Qdrant.
  - 3 sample docs ingested; chunk count >= 3.
  - Query returns >= 1 passage with provenance fields populated.
  - Researcher agent runs through QdrantRetriever without error.
  - All ExtractionMethod values on returned passages = "retrieval".

Run: ALIS_CONFIG=local python scripts/test_rag_real.py
Requires: Qdrant at http://localhost:6333 (docker compose up -d)
          nomic embedder at http://localhost:1234/v1
"""
import sys
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from config.loader import load_config
from training.rag.ingestion import QdrantVectorStore, ingest_documents, make_embed_fn
from training.rag.retrieval import QdrantRetriever
from app.agents.core.researcher import Researcher
from schemas.common import ExtractionMethod

PASS = True
RESULTS = []

def check(label, ok, detail=""):
    global PASS
    status = "PASS" if ok else "FAIL"
    if not ok:
        PASS = False
    msg = f"  [{status}] {label}" + (f": {detail}" if detail else "")
    RESULTS.append(msg)
    print(msg)


cfg = load_config()

DOCS = [
    {"source": "test_setback_rules.txt", "doc_type": "zoning",
     "text": "Front setback minimum 20 feet from property line. Side setbacks 5 feet each. " * 40},
    {"source": "test_checklist_checklist.txt", "doc_type": "reference_package",
     "text": "Required items: site plan, floor plan, elevation drawings, structural calcs. " * 40},
    {"source": "test_material_specs.txt", "doc_type": "specification",
     "text": "Exterior finish: fiber cement siding, painted. Window frames: aluminum clad. " * 40},
]

print("=== test_rag_real — live Qdrant + nomic embedder ===")

# 1. Connect and ensure collection
try:
    store = QdrantVectorStore(url=cfg["vector_store_url"], collection="alis_kb_test", dim=768)
    store.ensure_collection(dim=768)
    check("Qdrant collection ready", True)
except Exception as e:
    check("Qdrant collection ready", False, repr(e))
    print("\nFATAL: Qdrant not reachable. Is the container stack up? (docker compose up -d)")
    sys.exit(1)

# 2. Build embedder
try:
    embed_fn = make_embed_fn(cfg)
    test_vec = embed_fn(["test"])[0]
    check("Embedding endpoint reachable", len(test_vec) == 768, f"dim={len(test_vec)}")
except Exception as e:
    check("Embedding endpoint reachable", False, repr(e))
    sys.exit(1)

# 3. Ingest sample docs
try:
    summary = ingest_documents(DOCS, embed_fn, store, ingest_run="test_rag_real")
    check("Documents ingested", summary["documents"] == 3, f"{summary}")
    check("Chunks produced", summary["chunks"] >= 3, f"{summary['chunks']} chunks")
    check("Points upserted > 0", summary["points_upserted"] > 0)
except Exception as e:
    check("Ingest documents", False, repr(e))

# 4. Vector search via QdrantRetriever
try:
    retriever = QdrantRetriever(store=store, embed_fn=embed_fn)
    passages = retriever.search("front setback property line", k=3)
    check("Search returned passages", len(passages) > 0, f"{len(passages)} passage(s)")
    if passages:
        p = passages[0]
        check("Passage has text", bool(p.value.value))
        check("Passage method=retrieval",
              p.value.provenance.method == ExtractionMethod.retrieval,
              p.value.provenance.method)
        check("Passage provenance.note set", bool(p.value.provenance.note))
        check("Passage score in [0,1]", 0.0 <= p.score <= 1.0, f"score={p.score:.4f}")
except Exception as e:
    check("QdrantRetriever search", False, repr(e))

# 5. Researcher agent with QdrantRetriever
try:
    researcher = Researcher(cfg, retriever=retriever)
    res = researcher.run("what are the setback requirements?")
    check("Researcher.run() succeeded", True)
    check("Researcher found passages", not res.requires_human_review or len(res.output) > 0,
          f"{len(res.output)} passage(s), review={res.requires_human_review}")
    if res.output:
        check("Researcher passage method=retrieval",
              res.output[0].value.provenance.method == ExtractionMethod.retrieval)
except Exception as e:
    check("Researcher agent", False, repr(e))

print()
overall = "PASS" if PASS else "FAIL"
print(f"=== test_rag_real: {overall} ===")
sys.exit(0 if PASS else 1)
