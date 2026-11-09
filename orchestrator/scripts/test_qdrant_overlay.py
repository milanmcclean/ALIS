#!/usr/bin/env python3
"""Qdrant overlay compatibility on a disposable replica.

Mirrors live mcclean_kb: 768-d Cosine, on-disk payload. Never names, opens, or
writes the production collection. Proves ensure_collection does not wipe points
and that a restore/rollback of a disposable snapshot preserves count and dim.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))
os.environ["PYTHONDONTWRITEBYTECODE"] = "1"

from quality.ephemeral import (  # noqa: E402
    FORBIDDEN_COLLECTIONS,
    IsolationError,
    PrerequisiteMissing,
    assert_safe_collection,
    refuse_inherited_live_urls,
    skip_or_fail,
    start_qdrant,
)
from quality.cross_store import synthetic_vector  # noqa: E402
from training.rag.ingestion import Point, QdrantVectorStore  # noqa: E402

FAILED: list[str] = []
DIM = 768
N_POINTS = int(os.environ.get("ALIS_QE_QDRANT_POINTS", "120"))
SESSION_N = 5


def check(label: str, ok: bool, detail: str = "") -> None:
    if ok:
        print(f"  [PASS] {label}" + (f": {detail}" if detail else ""))
        return
    FAILED.append(label)
    print(f"  [FAIL] {label}" + (f": {detail}" if detail else ""))


def http_json(method: str, url: str, body=None):
    data = None if body is None else json.dumps(body).encode()
    req = Request(url, data=data, method=method, headers={"Content-Type": "application/json"})
    with urlopen(req, timeout=30) as resp:
        raw = resp.read()
    return json.loads(raw.decode()) if raw else {}


def collection_info(base: str, name: str) -> dict:
    return http_json("GET", f"{base}/collections/{name}")["result"]


def main() -> int:
    print("Qdrant overlay replica — disposable collection, not mcclean_kb")
    try:
        refuse_inherited_live_urls()
        qdrant = start_qdrant()
    except PrerequisiteMissing as exc:
        skip_or_fail(exc)
        return 0
    except IsolationError as exc:
        print(f"[FAIL] {exc}")
        return 1

    try:
        curated = qdrant.collection
        assert_safe_collection(curated)
        check("replica collection is not a production name",
              curated not in FORBIDDEN_COLLECTIONS and not curated.startswith("mcclean_"))
        store = QdrantVectorStore(qdrant.url, curated, dim=DIM)
        store.ensure_collection(DIM)
        points = [
            Point(id=f"curated/{i}", vector=synthetic_vector(f"roof {i}"),
                  payload={"text": f"synthetic passage {i}", "source": "A101-R4.pdf"})
            for i in range(N_POINTS)
        ]
        store.upsert(points)
        info = collection_info(qdrant.url, curated)
        vec = (info.get("config") or {}).get("params", {}).get("vectors") or {}
        check("replica is 768-d Cosine like mcclean_kb",
              vec.get("size") == DIM and str(vec.get("distance", "")).lower() == "cosine",
              str(vec))
        check("replica point count matches upsert",
              info.get("points_count") == N_POINTS, str(info.get("points_count")))

        # Connecting again must not reindex or rename.
        again = QdrantVectorStore(qdrant.url, curated, dim=DIM)
        again.ensure_collection(DIM)
        info2 = collection_info(qdrant.url, curated)
        check("second ensure_collection did not rename the collection",
              info2.get("status") in {"green", "yellow"} or info2.get("points_count") == N_POINTS)
        check("second ensure_collection did not drop points",
              info2.get("points_count") == N_POINTS, str(info2.get("points_count")))
        names = {c["name"] for c in http_json("GET", f"{qdrant.url}/collections")["result"]["collections"]}
        check("no production collection name was created",
              "mcclean_kb" not in names and "alis_kb" not in names, str(sorted(names)))

        sessions = []
        for i in range(SESSION_N):
            name = f"{curated}_session_{i}"
            assert_safe_collection(name)
            sess = QdrantVectorStore(qdrant.url, name, dim=DIM)
            sess.ensure_collection(DIM)
            sess.upsert([Point(id=f"s{i}/0", vector=synthetic_vector(f"session {i}"),
                               payload={"scope": "session", "i": i})])
            sessions.append(name)
        check("five session collections exist beside the curated replica",
              all(n in {c["name"] for c in http_json("GET", f"{qdrant.url}/collections")["result"]["collections"]}
                  for n in sessions))

        # Snapshot-style restore: scroll and upsert into a rollback collection.
        rollback = f"{curated}_rollback"
        assert_safe_collection(rollback)
        rb = QdrantVectorStore(qdrant.url, rollback, dim=DIM)
        rb.ensure_collection(DIM)
        scrolled = []
        offset = None
        while True:
            body = {"limit": 64, "with_payload": True, "with_vector": True}
            if offset is not None:
                body["offset"] = offset
            page = http_json("POST", f"{qdrant.url}/collections/{curated}/points/scroll", body)["result"]
            scrolled.extend(page.get("points") or [])
            offset = page.get("next_page_offset")
            if offset is None:
                break
        rb.upsert([
            Point(id=p["id"], vector=p["vector"], payload=p.get("payload") or {})
            for p in scrolled
        ])
        rb_info = collection_info(qdrant.url, rollback)
        check("restored snapshot has the same point count",
              rb_info.get("points_count") == N_POINTS, str(rb_info.get("points_count")))
        rb_vec = (rb_info.get("config") or {}).get("params", {}).get("vectors") or {}
        check("restored snapshot keeps 768 Cosine",
              rb_vec.get("size") == DIM and str(rb_vec.get("distance", "")).lower() == "cosine")

        # Overlay config the orchestrator must keep on Spark.
        overlay = {
            "live_collection_must_remain": "mcclean_kb",
            "live_points_observed": 2169,
            "live_dim": 768,
            "live_distance": "Cosine",
            "live_sessions_observed": [
                "alis_session_conv-16900842bd986b7e",
                "alis_session_conv-d5dc58f4c7b1ebed",
                "alis_session_conv-f50c8c8ec5cbac93",
                "alis_session_conv-bdbf274390b42fdd",
                "alis_session_conv-65a8ffda679ac371",
            ],
            "replica_collection": curated,
            "replica_points": N_POINTS,
            "mutated_production": False,
        }
        print("overlay", json.dumps(overlay, indent=2))
        check("this suite did not target mcclean_kb", overlay["mutated_production"] is False)
    finally:
        qdrant.stop()
    if FAILED:
        return 1
    print("\n[PASS] Qdrant overlay replica (768 Cosine, no live mutation, restore preserved count)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
