"""Regression: a QdrantRetriever built from the loaded config must honour an evidence flag set via its CONFIG
KEY, not only the environment variable. Before the fix the retriever never stored cfg, so flag(self.cfg, ...)
always saw None and the documented cfg-key mechanism (app.evidence.config) was silently inert for the
mutation-aware lexical signal."""
from __future__ import annotations
import os, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.pop("ALIS_LEXICAL_MUTATION_AWARE", None)
from training.rag.retrieval import QdrantRetriever  # noqa: E402
P, F = [], []
def ck(c, l): (P if c else F).append(l)
ef = lambda xs: [[0.0] * 768 for _ in xs]
ck(QdrantRetriever(store=object(), embed_fn=ef)._mutation_aware() is False, "no cfg + no env -> off")
ck(QdrantRetriever(store=object(), embed_fn=ef, cfg={"lexical_mutation_aware_enabled": True})._mutation_aware() is True,
   "cfg key True -> on (cfg-key mechanism works)")
os.environ["ALIS_LEXICAL_MUTATION_AWARE"] = "1"
ck(QdrantRetriever(store=object(), embed_fn=ef)._mutation_aware() is True, "env var still enables (unchanged)")
for l in F: print("  [FAIL]", l)
print(f"{'FAIL' if F else 'PASS'}: test_retriever_cfg_flag ({len(P)}/{len(P)+len(F)} passed, {len(F)} failed)")
sys.exit(1 if F else 0)
