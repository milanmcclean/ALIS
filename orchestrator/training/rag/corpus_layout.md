# Corpus layout — staging a curated document set for RAG

The organization's archive is staged into `data/seed_staging/` (gitignored; never committed, never egresses)
before ingestion. `ingestion.py` reads from there, chunks, embeds, and upserts into Qdrant.

## Directory layout
```
data/seed_staging/
  reference_packages/      # filed, approved packages (the gold standard)
  standard_details/     # the organization's reusable details and general notes
  correspondence/       # review comments and responses
  project_records/      # per-project records, specs, calcs
  sheets_text/          # extracted text layers from past sheets (from app/parser)
```

## Document-type handling
| doc_type          | handling                                                                 |
|-------------------|--------------------------------------------------------------------------|
| reference_package    | chunk by section; tag authority + year; highest-trust source          |
| standard_detail   | small chunks; these are reusable boilerplate — high retrieval value      |
| correspondence    | chunk by message; capture sender/authority                            |
| project_record    | chunk by document; tag project id                                        |
| sheets_text       | per-sheet; link back to the DocumentSet sheet_number                         |

## Provenance captured on every chunk
Each chunk stores: `source` (file), `doc_type`, `chunk_index`, `method` (`rag_ingest`),
`ingest_run`. Stored in the Qdrant point payload alongside the text, so any retrieved passage is
traceable to its origin document — retrieval can cite, and nothing is presented as a free-floating
fact. This is the RAG counterpart of the parser's never-fabricate guarantee.

## Ingestion
```bash
# on the Spark, after Qdrant is up (container phase) and embeddings are served:
ALIS_CONFIG=spark .venv/bin/python -c "
from training.rag.ingestion import ingest_documents, make_embed_fn, QdrantVectorStore
from config.loader import load_config
cfg = load_config()
store = QdrantVectorStore(cfg['vector_store_url'])
# ... load docs from data/seed_staging, then ingest_documents(docs, make_embed_fn(cfg), store, ...)
"
```
Dry-run (no Qdrant, no embedder): `training/rag/ingestion.py::dry_run` (run by `scripts/spark_dryrun.py`).
