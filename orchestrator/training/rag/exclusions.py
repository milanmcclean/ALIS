"""Durable ingest exclusions — what must never re-enter the curated knowledge base.

Deleting points from the index is not enough: the sources stay on the read-only drive, so the next
ingest would put them straight back. A deployment's own list names them by hash, and every
curated-corpus ingest checks each file against it before reading a page.

The list is deployment data, so the repository ships none: config/ingest_exclusions.example.txt shows
the format. The redeploy installs a deployment's list as config/ingest_exclusions.txt, which git ignores.

With no list at that path and no ingest_exclusions_file set, nothing is excluded, and the ingest says so.
Fail-closed otherwise: a configured list that's missing, or any list that's malformed, stops the ingest
instead of quietly re-adding what was removed.
Uploads don't pass through here. They go to their own session collection, never the curated one.
"""
from __future__ import annotations

import hashlib
import sys
from pathlib import Path
from typing import Iterable, Optional

DEFAULT_MANIFEST = "config/ingest_exclusions.txt"
# Anchored to this tree, not the working directory: run from elsewhere, a relative path would miss the
# list and exclude nothing.
TREE_ROOT = Path(__file__).resolve().parents[2]


class ExclusionManifestError(RuntimeError):
    """The manifest is missing or malformed. An ingest must not proceed without it."""


def sha256_file(path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def sha256_relpath(rel: str) -> str:
    return hashlib.sha256(str(rel).replace("\\", "/").encode()).hexdigest()


class IngestExclusions:
    def __init__(self, files: Iterable[str] = (), paths: Iterable[str] = ()):
        self.files = set(files)
        self.paths = set(paths)

    def reason(self, path, rel: str) -> Optional[str]:
        """Why this file is excluded, or None. Checks the path first because it costs no read."""
        if sha256_relpath(rel) in self.paths:
            return "path"
        if self.files and sha256_file(path) in self.files:
            return "file"
        return None

    def __len__(self) -> int:
        return len(self.files) + len(self.paths)


def parse_manifest(text: str) -> IngestExclusions:
    ex = IngestExclusions()
    for n, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        valid = (len(parts) == 2 and parts[0] in ("file", "path") and len(parts[1]) == 64
                 and all(c in "0123456789abcdef" for c in parts[1]))
        if not valid:
            raise ExclusionManifestError(f"exclusion manifest line {n}: expected 'file|path <sha256>'")
        (ex.files if parts[0] == "file" else ex.paths).add(parts[1])
    return ex


def load_exclusions(cfg: dict) -> IngestExclusions:
    configured = cfg.get("ingest_exclusions_file")
    p = Path(configured or DEFAULT_MANIFEST)
    if not p.is_absolute():
        p = Path(cfg.get("_project_root") or TREE_ROOT) / p
    if not p.is_file():
        if configured:
            raise ExclusionManifestError(
                f"exclusion manifest not found: {p}. Refusing to ingest, because that could re-add removed documents.")
        print(f"no exclusion list at {p}: nothing is excluded", file=sys.stderr, flush=True)
        return IngestExclusions()
    exclusions = parse_manifest(p.read_text())
    print(f"exclusion list: {len(exclusions)} entries from {p}", file=sys.stderr, flush=True)
    return exclusions


# Non-corpus noise in a source tree that's a whole user profile: application data, templates, temp and
# spool files, and recycle bins. Neither ingest path takes them unless asked.
_JUNK_SUBSTR = ("/appdata/", "/adobe/", "sketchup", "preflight", "/temp/", "xpsprint")


def is_junk_path(rel: str) -> bool:
    top = rel.replace("\\", "/").split("/", 1)[0]
    if top.startswith("$"):        # recycle-bin folders
        return True
    lp = "/" + rel.lower()
    return any(j in lp for j in _JUNK_SUBSTR)


def filter_excluded(pdfs: Iterable[Path], root: Path, exclusions: IngestExclusions) -> tuple[list, list]:
    """Split paths into (kept, excluded). Each exclusion is logged by name for the operator."""
    kept, excluded = [], []
    for pdf in pdfs:
        rel = str(pdf.relative_to(root))
        why = exclusions.reason(pdf, rel)
        if why is None:
            kept.append(pdf)
        else:
            excluded.append({"relpath": rel, "matched": why})
            print(f"excluded ({why} hash listed): {rel}", file=sys.stderr, flush=True)
    return kept, excluded
