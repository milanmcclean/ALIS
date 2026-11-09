"""Checklists as data: declarative JSON or YAML files, validated against the Checklist schema.

config/checklists/ ships one labelled example. Real checklists are deployment data, kept out of the
repository in the untracked directory named by the `checklists_dir` config key. A checklist is looked up
by its declared id, never by a path from a request, so a job can't name a file to read.

A file that doesn't validate is reported, not fatal, and not silently dropped: GET /checklists lists it.
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import yaml
from pydantic import ValidationError

from app.obs import get_logger
from schemas.checklist import Checklist

_log = get_logger(__name__)

APPLICATIONS = ("checklist_check", "checklist_draft")
_SHIPPED = Path(__file__).resolve().parents[1] / "config" / "checklists"
_SUFFIXES = (".json", ".yaml", ".yml")
_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_MAX_BYTES = 1024 ** 2  # a checklist is a short list of requirements; this only stops an accident


@dataclass
class Catalog:
    checklists: dict[str, Checklist] = field(default_factory=dict)
    sources: dict[str, str] = field(default_factory=dict)  # checklist id -> "shipped" | "deployment"
    errors: list[dict] = field(default_factory=list)       # files that were refused, and why


def _deployment_dir(cfg: dict) -> Optional[Path]:
    configured = cfg.get("checklists_dir")
    if not configured:
        return None
    path = Path(os.path.expanduser(str(configured)))
    return path if path.is_absolute() else Path(cfg.get("_project_root") or ".") / path


def _read(path: Path) -> Checklist:
    if path.stat().st_size > _MAX_BYTES:
        raise ValueError("file is too large to be a checklist")
    text = path.read_text()
    checklist = Checklist.model_validate(json.loads(text) if path.suffix == ".json" else yaml.safe_load(text))
    if not _ID_RE.match(checklist.checklist_id or ""):
        raise ValueError("checklist_id must be lower-case letters, digits, '-' or '_', at most 64")
    if not (checklist.title or "").strip():
        raise ValueError("title is required")
    if not checklist.items:
        raise ValueError("it lists no requirements")
    ids = [i.requirement_id for i in checklist.items]
    if len(set(ids)) != len(ids):
        raise ValueError("requirement_id values must be unique")
    return checklist


def _why(e: Exception) -> str:
    if isinstance(e, ValidationError):  # names the field, and leaves out the file's own values
        first = e.errors()[0]
        return f"{'.'.join(str(p) for p in first['loc']) or 'file'}: {first['msg']}"
    if isinstance(e, (yaml.YAMLError, json.JSONDecodeError)):
        return "not valid JSON or YAML"
    if isinstance(e, ValueError):  # the rules this module raises itself, with no paths in them
        return str(e)
    return "couldn't be read"


def load_catalog(cfg: dict) -> Catalog:
    """Read on each call, so a file added to the deployment directory needs no restart."""
    catalog = Catalog()
    deployment = _deployment_dir(cfg)
    if deployment is not None and not deployment.is_dir():
        catalog.errors.append({"file": "checklists_dir", "error": "the configured directory doesn't exist"})
    for source, directory in (("shipped", _SHIPPED), ("deployment", deployment)):
        if directory is None or not directory.is_dir():
            continue
        for path in sorted(p for p in directory.iterdir() if p.is_file() and p.suffix in _SUFFIXES):
            try:
                checklist = _read(path)
                if checklist.checklist_id in catalog.checklists:
                    raise ValueError(f"checklist_id {checklist.checklist_id!r} is already in use")
            except (OSError, ValueError, TypeError, yaml.YAMLError) as e:
                catalog.errors.append({"file": path.name, "error": _why(e)})
                _log.warning("checklist %s refused: %s", path.name, _why(e))
                continue
            catalog.checklists[checklist.checklist_id] = checklist
            catalog.sources[checklist.checklist_id] = source
    return catalog


def get(cfg: dict, checklist_id: object) -> Optional[Checklist]:
    return load_catalog(cfg).checklists.get(checklist_id) if isinstance(checklist_id, str) else None


def listing(cfg: dict) -> dict:
    """What GET /checklists returns. Real checklists sort ahead of examples."""
    catalog = load_catalog(cfg)
    rows = [{"checklist_id": c.checklist_id, "title": c.title, "description": c.description, "example": c.example,
             "version": c.version, "requirements": len(c.items), "source": catalog.sources[c.checklist_id]}
            for c in catalog.checklists.values()]
    return {"checklists": sorted(rows, key=lambda r: (r["example"], r["title"].lower())), "errors": catalog.errors}
