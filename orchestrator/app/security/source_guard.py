"""Source-file access guard — HARD design rule.

Every read of an organization source file MUST go through resolve_source_path(), which confines reads to
cfg['source_root'] and hard-fails on anything outside it. Symlink-escape-proof (realpath both
sides). There is NO bypass and NO disable flag.

This is LAYER 2 of the read-only guarantee. LAYER 1 is an OS read-only mount on source_root, so
any WRITE fails with EROFS regardless of code. The promise to the organization ("the AI cannot alter
their files") holds STRUCTURALLY only if BOTH layers are present: the front-end / file source
MUST present files to the Spark via a READ-ONLY mount (2TB drive ro, or share ro). Never a
read-write path a job can point at.
"""
from __future__ import annotations

import os
from pathlib import Path


class SourceAccessError(Exception):
    """A source path was outside source_root (or source_root unset). Fail-closed; no bypass."""


def resolve_source_path(path, cfg: dict) -> Path:
    """Resolve `path` and confirm it lies within cfg['source_root']. Raise SourceAccessError otherwise.

    Uses os.path.realpath on BOTH the root and the target so symlinks cannot escape the root.
    Fail-closed: if source_root is unset, refuse everything.

    CROSS-MACHINE. The front-end BFF runs on a DIFFERENT
    machine and hands us the ABSOLUTE path where the upload landed on ITS filesystem — a path
    that does not exist on the Spark. The same bytes are visible here UNDER source_root (the
    front-end presents the converted-DXF output dir to the Spark READ-ONLY as source_root), but
    at a different absolute path. So: if `path` does not resolve under source_root as given, we
    RE-ANCHOR it by BASENAME into source_root and re-check. This is pure translation INTO the
    root — the same realpath + relative_to confinement runs on the re-anchored target, so it can
    never point outside source_root and BOTH read-only layers are preserved. The corpus / local
    case is untouched: an absolute path already under source_root matches on the first check and
    never re-anchors. Basename-only strips every directory component, so a traversal-laden
    front-end-side path collapses to a plain name and is still confined (and refused if no such file
    exists under the root).
    """
    root_cfg = cfg.get("source_root")
    if not root_cfg:
        raise SourceAccessError(
            "source_root not configured — refusing to open any source (fail-closed).")
    root = Path(os.path.realpath(os.path.expanduser(str(root_cfg))))

    def _confine(candidate: Path):
        # realpath => symlink-escape-proof; relative_to => confinement; exists => real file only.
        real = Path(os.path.realpath(str(candidate)))
        try:
            real.relative_to(root)
        except ValueError:
            return None
        return real if real.exists() else None

    # (1) As given — the co-located / corpus case (absolute path already under source_root).
    hit = _confine(Path(os.path.expanduser(str(path))))
    if hit is not None:
        return hit
    # (2) Cross-machine: re-anchor the reference by name UNDER source_root. A front-end-side absolute
    #     path (or any out-of-root reference) maps to <source_root>/<name>; _confine re-checks it,
    #     so a traversal/symlink name still cannot escape.
    name = Path(str(path)).name
    if name:
        hit = _confine(root / name)
        if hit is not None:
            return hit
    raise SourceAccessError(
        "source path %s could not be resolved under read-only source_root %s "
        "(tried as-given and re-anchored by name) — refused." % (path, root))
