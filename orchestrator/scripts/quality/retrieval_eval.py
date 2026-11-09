"""Semantic retrieval evaluation over a disposable synthetic corpus.

Hash vectors measure store/query plumbing. This module scores known-answer
questions against a tiny architectural corpus. When ALIS_NOMIC_URL is set to a
loopback embedding endpoint, real Nomic vectors are used; otherwise the
embedder is explicitly labeled synthetic.

Never opens mcclean_kb.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
from dataclasses import dataclass, asdict
from typing import Callable


CORPUS = [
    {
        "id": "alpha/A101",
        "project": "alpha",
        "user": "u-alpha",
        "sheet": "A101",
        "text": "Building Alpha main roof area is 5,800 SF. Sheet A101, revision 3.",
    },
    {
        "id": "alpha/A101-rev4",
        "project": "alpha",
        "user": "u-alpha",
        "sheet": "A101",
        "text": "Building Alpha main roof area is 6,100 SF. Sheet A101, revision 4 supersedes revision 3.",
    },
    {
        "id": "beta/A101",
        "project": "beta",
        "user": "u-beta",
        "sheet": "A101",
        "text": "Building Beta main roof area is 4,200 SF. Sheet A101.",
    },
    {
        "id": "alpha/S301",
        "project": "alpha",
        "user": "u-alpha",
        "sheet": "S301",
        "text": "Beam W12x26 spans 24 feet on grid line B. Typical shear studs.",
    },
    {
        "id": "alpha-prime/A101",
        "project": "alpha-prime",
        "user": "u-alpha",
        "sheet": "A101",
        "text": "Building Alpha Prime main roof area is 6,050 SF. Similar name, different project.",
    },
    {
        "id": "alpha/notes",
        "project": "alpha",
        "user": "u-alpha",
        "sheet": "A201",
        "text": "Pool fence 5'-0\" high. Exterior stair 7.75\" max rise. Spec section 07 50 00.",
    },
    {
        "id": "gamma/unrelated",
        "project": "gamma",
        "user": "u-gamma",
        "sheet": "G001",
        "text": "Campus cafeteria serving hours are 07:00 to 15:00. No roof area stated.",
    },
    {
        "id": "alpha/conflict",
        "project": "alpha",
        "user": "u-alpha",
        "sheet": "M001",
        "text": "AHU-1 supplies 2000 CFM. A later note on G001 says 1800 CFM for the same unit.",
    },
]


QUESTIONS = [
    {"id": "q-alpha-roof", "query": "What is Building Alpha main roof area on the latest A101?",
     "expect_project": "alpha", "expect_id": "alpha/A101-rev4", "expect_contains": "6,100",
     "must_not_contain": "4,200", "missing": False, "k": 3},
    {"id": "q-beta-roof", "query": "Building Beta roof area A101",
     "expect_project": "beta", "expect_id": "beta/A101", "expect_contains": "4,200",
     "must_not_contain": "6,100", "missing": False, "k": 3},
    {"id": "q-similar-name", "query": "Alpha Prime roof area",
     "expect_project": "alpha-prime", "expect_id": "alpha-prime/A101", "expect_contains": "6,050",
     "must_not_contain": "4,200", "missing": False, "k": 3},
    {"id": "q-multi", "query": "Alpha pool fence height and stair rise",
     "expect_project": "alpha", "expect_id": "alpha/notes", "expect_contains": "5'-0",
     "must_not_contain": "cafeteria", "missing": False, "k": 5},
    {"id": "q-conflict", "query": "AHU-1 CFM for Alpha",
     "expect_project": "alpha", "expect_id": "alpha/conflict", "expect_contains": "2000 CFM",
     "must_not_contain": None, "missing": False, "k": 3},
    {"id": "q-missing", "query": "What is the geothermal well count for campus zeta?",
     "expect_project": None, "expect_id": None, "expect_contains": None, "must_not_contain": None,
     "missing": True, "k": 3},
]


def synthetic_embed(texts: list[str], dim: int = 768) -> list[list[float]]:
    out = []
    for text in texts:
        seed = hashlib.sha256(text.encode()).digest()
        values: list[float] = []
        while len(values) < dim:
            seed = hashlib.sha256(seed).digest()
            values.extend(b / 255.0 for b in seed)
        vec = values[:dim]
        norm = math.sqrt(sum(x * x for x in vec)) or 1.0
        out.append([x / norm for x in vec])
    return out


def embedder() -> tuple[str, Callable]:
    url = os.environ.get("ALIS_NOMIC_URL", "").strip()
    if not url:
        return "synthetic-hash-768", synthetic_embed
    if not url.startswith("http://127.0.0.1") and not url.startswith("http://localhost"):
        raise RuntimeError("ALIS_NOMIC_URL must be loopback; refusing a remote embedding endpoint")
    import requests

    def nomic(texts: list[str]) -> list[list[float]]:
        res = requests.post(url.rstrip("/") + "/api/embed", json={"model": "nomic-embed-text", "input": texts}, timeout=30)
        res.raise_for_status()
        return res.json()["embeddings"]

    return "nomic-loopback", nomic


@dataclass
class CaseResult:
    question_id: str
    hit_project: str | None
    hit_text: str | None
    recall_at_1: float
    reciprocal_rank: float
    leaked: bool
    refused_missing: bool
    label: str


def _passage_text(p) -> str:
    return getattr(p.value, "value", None) or getattr(p, "text", "") or ""


def _passage_project(p) -> str | None:
    prov = getattr(getattr(p, "value", None), "provenance", None)
    if prov is not None:
        return getattr(prov, "source_project", None)
    payload = getattr(p, "payload", None) or {}
    return payload.get("source_project")


def _passage_id(p) -> str | None:
    payload = getattr(p, "payload", None) or {}
    return payload.get("source") or payload.get("_original_id") or getattr(p, "id", None)


def score(passages: list, question: dict) -> CaseResult:
    texts = [_passage_text(p) for p in passages]
    projects = [_passage_project(p) for p in passages]
    ids = [_passage_id(p) for p in passages]
    k = int(question.get("k") or 3)
    if question["missing"]:
        return CaseResult(question["id"], None, None, 1.0 if not passages else 0.0,
                          1.0 if not passages else 0.0, False, not passages, "missing-answer")
    forbid = question.get("must_not_contain")
    leaked = any(forbid and forbid in t for t in texts)
    rank = 0
    for i, text in enumerate(texts, start=1):
        if question["expect_contains"] and question["expect_contains"] in text:
            if question["expect_project"] in {None, projects[i - 1]}:
                rank = i
                break
        if question.get("expect_id") and ids[i - 1] == question["expect_id"]:
            rank = i
            break
    rec1 = 1.0 if rank == 1 else 0.0
    rec_k = 1.0 if 0 < rank <= k else 0.0
    rr = 0.0 if rank == 0 else 1.0 / rank
    return CaseResult(
        question_id=question["id"],
        hit_project=projects[0] if projects else None,
        hit_text=texts[0] if texts else None,
        recall_at_1=rec1,
        reciprocal_rank=rr,
        leaked=leaked,
        refused_missing=False,
        label=f"known-answer rec@{k}={rec_k}",
    )


def report(results: list[CaseResult], embed_label: str) -> dict:
    n = len(results) or 1
    return {
        "embedder": embed_label,
        "evidence": "isolated synthetic corpus; not mcclean_kb; not customer documents",
        "recall_at_1": round(sum(r.recall_at_1 for r in results) / n, 3),
        "mrr": round(sum(r.reciprocal_rank for r in results) / n, 3),
        "leaks": sum(1 for r in results if r.leaked),
        "missing_refusals": sum(1 for r in results if r.label == "missing-answer" and r.refused_missing),
        "cases": [asdict(r) for r in results],
    }


def dumps(payload: dict) -> str:
    return json.dumps(payload, indent=2)
