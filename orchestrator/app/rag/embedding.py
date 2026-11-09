"""Embedding-model seam + the embedding-dimension safety net.

See docs/ADD-A-BACKEND.md: the embedding model is a *config-only*
swap while it stays OpenAI-compatible (`/embeddings`) — change `embedding_model`/`embedding_endpoint`.
This module standardizes that seam onto the common register/make convention (kind "embedding",
default builder "openai_compat") so a different embedder is a one-line register() + config entry.

THE DIMENSION TRAP this guards: nomic-embed-text is 768-dim; a swap to e.g. qwen3-embedding has a
DIFFERENT dimension, which means the existing Qdrant collection (built at 768) must be recreated at
the new dim. If the embedding model and the live collection disagree on dimension, retrieval does
not crash — it silently returns garbage (cosine over mismatched spaces), which on a never-fabricate
platform is the worst outcome: confident wrong grounding. So `assert_embedding_dim` fails LOUD at
startup on a PROVEN mismatch, turning a silent corruption into an obvious refusal to start.

Fail-SAFE by construction: the assertion raises ONLY when both dimensions are known AND differ. If
either is unknown (no `embedding_dim` configured, Qdrant unreachable, collection absent, or a
stub/non-qdrant store) it does NOT block — it cannot prove a mismatch, so it must not strand the
box. No model call and no re-embedding is ever performed here.
"""
from __future__ import annotations

import json
import urllib.request
from typing import Optional

from app.plugins import make, register

_DEFAULT_COLLECTION = "alis_kb"


class EmbeddingDimMismatch(RuntimeError):
    """The configured embedding dimension does not match the live Qdrant collection. Fail-closed."""


# --- the embedder seam (kind "embedding") -----------------------------------------------------
class OpenAICompatEmbedder:
    """Thin embedder over any OpenAI-compatible `/embeddings` endpoint (Ollama/nomic today).

    Construction is offline-safe (only builds a client); a network call happens solely in embed().
    This is the default; a non-OpenAI embedder becomes register("embedding", "<name>") + config."""

    name = "openai_compat"

    def __init__(self, cfg: dict, client=None):
        self.endpoint = cfg.get("embedding_endpoint")
        self.model = cfg.get("embedding_model")
        self._client = client

    def _ensure(self):
        if self._client is None:
            from openai import OpenAI  # lazy: construction never needs the network
            self._client = OpenAI(base_url=self.endpoint, api_key="alis")
        return self._client

    def embed(self, text: str) -> list[float]:
        resp = self._ensure().embeddings.create(model=self.model, input=text)
        return list(resp.data[0].embedding)

    def embed_many(self, texts: list) -> list:
        resp = self._ensure().embeddings.create(model=self.model, input=texts)
        return [list(d.embedding) for d in resp.data]

    def probe_dim(self) -> Optional[int]:
        """Live output dimension (one tiny embed). Optional — only call when a model probe is wanted;
        returns None on any failure so a down model never strands a caller."""
        try:
            return len(self.embed("dimension probe"))
        except Exception:  # noqa: BLE001
            return None


@register("embedding", "openai_compat")
def _build_openai_embedder(cfg: dict, client=None):
    return OpenAICompatEmbedder(cfg, client=client)


class HashEmbedder:
    """Offline embedder for tests: hashed word counts, so shared words score high and nothing else
    has meaning. Selected only by `embedding_backend: hash`. Never for a real index."""

    name = "hash"

    def __init__(self, cfg: dict, client=None):
        self.dim = int(cfg.get("embedding_dim") or 768)

    def embed(self, text: str) -> list[float]:
        import hashlib
        import re
        vec = [0.0] * self.dim
        for word in re.findall(r"[a-z0-9]+", (text or "").lower()):
            vec[int(hashlib.md5(word.encode()).hexdigest(), 16) % self.dim] += 1.0
        return vec

    def embed_many(self, texts: list) -> list:
        return [self.embed(t) for t in texts]


@register("embedding", "hash")
def _build_hash_embedder(cfg: dict, client=None):
    return HashEmbedder(cfg, client=client)


def make_embedder(cfg: dict, client=None):
    """Select the embedding backend from config (`embedding_backend`, default openai_compat)."""
    name = (cfg.get("embedding_backend") or "openai_compat").lower()
    return make("embedding", name, cfg, default="openai_compat", client=client)


# --- the dimension safety net -----------------------------------------------------------------
def configured_dim(cfg: dict) -> Optional[int]:
    """The operator-declared embedding dimension (config `embedding_dim`), or None if unset."""
    d = cfg.get("embedding_dim")
    try:
        return int(d) if d is not None else None
    except (TypeError, ValueError):
        return None


def collection_name(cfg: dict) -> str:
    return cfg.get("vector_store_collection") or _DEFAULT_COLLECTION


def collection_dim(cfg: dict, *, timeout: float = 5.0) -> Optional[int]:
    """The live Qdrant collection's vector dimension, read over HTTP (read-only GET). Returns None
    when it cannot be determined (not a qdrant backend, unreachable, collection absent, odd shape) —
    an indeterminate read must never be treated as a mismatch."""
    if (cfg.get("vector_store_backend") or "").lower() != "qdrant":
        return None
    url = cfg.get("vector_store_url")
    if not url:
        return None
    try:
        req = urllib.request.Request(
            f"{url.rstrip('/')}/collections/{collection_name(cfg)}", method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 localhost
            d = json.load(r)
        vectors = (((d.get("result") or {}).get("config") or {}).get("params") or {}).get("vectors")
        # Qdrant returns either {"size": N, "distance": ...} or {"<name>": {"size": N, ...}}.
        if isinstance(vectors, dict) and "size" in vectors:
            return int(vectors["size"])
        if isinstance(vectors, dict) and vectors:
            first = next(iter(vectors.values()))
            if isinstance(first, dict) and "size" in first:
                return int(first["size"])
        return None
    except Exception:  # noqa: BLE001 — unreachable / 404 / malformed => indeterminate, not a mismatch
        return None


def check_embedding_dim(cfg: dict) -> dict:
    """Non-raising report: {configured, collection, ok, reason}. `ok` is False ONLY on a proven
    mismatch; it is True when matched OR when the comparison is indeterminate (cannot prove a fault)."""
    cdim = configured_dim(cfg)
    qdim = collection_dim(cfg)
    if cdim is None:
        return {"configured": cdim, "collection": qdim, "ok": True,
                "reason": "no embedding_dim configured — dim guard inactive"}
    if qdim is None:
        return {"configured": cdim, "collection": qdim, "ok": True,
                "reason": "collection dim indeterminate (not qdrant / unreachable / absent) — guard skipped"}
    if cdim == qdim:
        return {"configured": cdim, "collection": qdim, "ok": True,
                "reason": f"embedding_dim {cdim} matches collection {qdim}"}
    return {"configured": cdim, "collection": qdim, "ok": False,
            "reason": (f"EMBEDDING DIM MISMATCH: configured embedding_dim={cdim} but Qdrant "
                       f"collection {collection_name(cfg)!r} is {qdim}-dim. Retrieval would be "
                       f"silently wrong. Recreate the collection at {cdim} (re-ingest) or fix "
                       f"embedding_dim/embedding_model.")}


def assert_embedding_dim(cfg: dict) -> dict:
    """Fail-closed startup guard: raise EmbeddingDimMismatch on a PROVEN dimension mismatch, else
    return the check report. Safe to call at orchestrator startup — it raises only when it can prove
    a fault, never merely because Qdrant is slow or the dim is unconfigured."""
    report = check_embedding_dim(cfg)
    if not report["ok"]:
        raise EmbeddingDimMismatch(report["reason"])
    return report
