"""Mutation-aware invalidation signal for the in-process lexical (BM25) index.

The problem: the lexical index was invalidated on collection POINT COUNT only. That misses every same-count
mutation — content replaced in place (deterministic chunk ids → an upsert overwrites the same point), a point
deleted and a different one inserted, or project/revision metadata changed — so stale lexical scoring persists.

This module computes a CONTENT signature over every point's (id, text, scope-bearing metadata). The signature
changes on any of those mutations, including across independent workers (they all read the same shared store's
current payloads). It is computed from the same ``all_payloads()`` scroll the rebuild already needs, so the
extra cost is the hash, not an extra read. Enabled behind the default-off ``lexical_mutation_aware`` flag; when
off, the legacy count-only signal is used (fully backwards compatible).
"""
from __future__ import annotations

import hashlib
from typing import Iterable

# Metadata keys whose change must invalidate the index (they steer scope/attribution, not just display).
_SCOPE_KEYS = ("source", "source_relpath", "source_project", "source_filename", "source_scope",
               "source_page", "revision_id", "document_status")


def content_signature(points: Iterable[tuple]) -> str:
    """A stable hash over sorted (id, text, scope-metadata) for every point. Deterministic and order-independent
    (we sort), so two workers over the same store compute the same signature. Changes iff some point's id,
    text, or scope metadata changed, a point was added, or a point was removed."""
    h = hashlib.sha256()
    rows = []
    for pid, payload in points:
        payload = payload or {}
        meta = "|".join(f"{k}={payload.get(k)!r}" for k in _SCOPE_KEYS)
        text = payload.get("text") or ""
        rows.append(f"{pid}\x1f{len(text)}\x1f{hashlib.sha256(text.encode('utf-8')).hexdigest()}\x1f{meta}")
    for row in sorted(rows):
        h.update(row.encode("utf-8"))
        h.update(b"\x1e")
    return h.hexdigest()


def collection_signature(store, *, content_aware: bool):
    """The cache key for the lexical index.

    content_aware=False → legacy count-only signal ``("count", n)`` (misses same-count mutations).
    content_aware=True  → ``("content", count, <content hash>)`` which changes on any content/metadata/membership
    change. Falls back to the count-only signal if the store cannot enumerate payloads."""
    count = store.count()
    if not content_aware or not hasattr(store, "all_payloads"):
        return ("count", count)
    return ("content", count, content_signature(store.all_payloads()))
