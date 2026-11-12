"""Explicit, default-OFF feature flags for the evidence-intelligence components.

Each capability can be enabled, disabled and rolled back independently. All default to False so installing these
modules changes NO runtime behavior until a deployment turns a flag on. Flags are read from cfg first
(a key in the loaded config), then the environment (ALIS_<FLAG>), so they can be toggled without a code change.

    from app.evidence.config import flag
    if flag(cfg, "direct_document"): ...
"""
from __future__ import annotations

import os
from typing import Any

# name -> (cfg key, env var, default)
FLAGS: dict[str, tuple[str, str, bool]] = {
    "direct_document":     ("evidence_direct_document_enabled",   "ALIS_EVIDENCE_DIRECT_DOCUMENT",   False),
    "deterministic_tables": ("evidence_tables_enabled",           "ALIS_EVIDENCE_TABLES",            False),
    "evidence_contract":   ("evidence_contract_enabled",          "ALIS_EVIDENCE_CONTRACT",          False),
    "project_revision":    ("evidence_project_revision_enabled",  "ALIS_EVIDENCE_PROJECT_REVISION",  False),
    "lexical_mutation_aware": ("lexical_mutation_aware_enabled",  "ALIS_LEXICAL_MUTATION_AWARE",     False),
}


def _as_bool(v: Any) -> bool:
    if isinstance(v, bool):
        return v
    return str(v).strip().lower() in {"1", "true", "yes", "on"}


def flag(cfg: dict | None, name: str) -> bool:
    """Whether an evidence capability is enabled. cfg value wins over the env var; both default off."""
    if name not in FLAGS:
        raise KeyError(f"unknown evidence flag {name!r}; have {sorted(FLAGS)}")
    cfg_key, env_var, default = FLAGS[name]
    if cfg and cfg_key in cfg:
        return _as_bool(cfg[cfg_key])
    if env_var in os.environ:
        return _as_bool(os.environ[env_var])
    return default
