"""Rendering handoff/export — the HONEST integration path for external rendering tools.

The sealed platform does NOT drive an external renderer internally. The realistic
integration is a HANDOFF: the platform writes a portable manifest (prompt, params,
image refs, document context, project metadata) + asset reference(s) that an external tool
(D5 Render-style, NVIDIA Omniverse/Iray, etc.) can import.

This module DEFINES the handoff format and implements a minimal, REAL export stub
(`export_handoff`) that writes a valid manifest from a Image Refinement RenderJob.
It deliberately builds NO tool-specific importer — only the neutral handoff artifact.

Target notes (documented, not implemented):
  • NVIDIA Omniverse / Iray → OpenUSD (.usd / .usdz); import image/material refs as USD.
  • D5-style real-time tools → image/asset export (PNG/EXR + camera/material/lighting notes).
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

HANDOFF_MANIFEST_VERSION = "1.0"
HANDOFF_KIND = "alis.rendering.handoff"


def build_handoff_manifest(
    render_job: Any,
    *,
    backend_name: str = "stub",
    project_meta: Optional[dict] = None,
    document_context: Optional[dict] = None,
    now: Optional[datetime] = None,
) -> dict:
    """Build the neutral handoff manifest dict from a RenderJob (no I/O)."""
    ts = (now or datetime.now(timezone.utc)).isoformat()
    prov = getattr(render_job, "provenance", None)

    def _g(obj, attr, default=None):
        v = getattr(obj, attr, default)
        return v.value if hasattr(v, "value") else v  # unwrap enums

    return {
        "manifest_version": HANDOFF_MANIFEST_VERSION,
        "kind": HANDOFF_KIND,
        "created_at": ts,
        "source": {
            "platform": "ALIS Platform",
            "capability": "rendering_refinement",
            "backend": backend_name,
        },
        "render": {
            "job_id": _g(render_job, "job_id"),
            "instruction": _g(render_job, "instruction"),
            "refinement_type": _g(render_job, "refinement_type"),
            "workflow_ref": _g(render_job, "workflow_ref"),
            "source_image_ref": _g(render_job, "source_image_ref"),
            "output_image_ref": _g(render_job, "output_image_ref"),
            "provenance": None if prov is None else {
                "method": _g(prov, "method"),
                "verification": _g(prov, "verification"),
                "confidence": _g(prov, "confidence"),
                "note": _g(prov, "note"),
            },
        },
        "assets": [
            a for a in (
                {"role": "source", "ref": _g(render_job, "source_image_ref")},
                {"role": "output", "ref": _g(render_job, "output_image_ref")},
            ) if a["ref"]
        ],
        "project": project_meta or {},
        "document_context": document_context or {},
        "targets": {
            "omniverse_iray": {
                "format": "OpenUSD (.usd / .usdz)",
                "note": "Import asset refs as USD references; map materials/lighting in-tool.",
            },
            "d5_style": {
                "format": "image/asset export (PNG/EXR) + camera/material/lighting notes",
                "note": "Bring the output image + scene notes into the real-time renderer.",
            },
        },
        "handoff_note": (
            "Realistic integration is EXPORT/HANDOFF to an external renderer, NOT the sealed "
            "platform running a renderer internally. Every generated image is human-reviewed."
        ),
    }


def export_handoff(
    render_job: Any,
    out_dir: str | Path,
    *,
    backend_name: str = "stub",
    project_meta: Optional[dict] = None,
    document_context: Optional[dict] = None,
    now: Optional[datetime] = None,
) -> Path:
    """Write a valid handoff manifest (manifest.json) into out_dir. Returns its path.
    Real + testable; writes no tool-specific importer."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    manifest = build_handoff_manifest(
        render_job, backend_name=backend_name,
        project_meta=project_meta, document_context=document_context, now=now,
    )
    path = out / "manifest.json"
    path.write_text(json.dumps(manifest, indent=2))
    return path
