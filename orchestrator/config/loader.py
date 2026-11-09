"""Central config loader for the ALIS platform.

Every component reads settings ONLY through load_config(). The active config is
selected by the ALIS_CONFIG env var ("local" default, or "spark"). The matching
config/config.<env>.yaml is loaded; "~" is expanded in secrets_path; and every entry
under paths: is resolved to an absolute path against the project root (the parent of
this config/ directory) so callers never depend on the current working directory.
"""
import os
from pathlib import Path

import yaml

_CONFIG_DIR = Path(__file__).resolve().parent
_PROJECT_ROOT = _CONFIG_DIR.parent


def load_config():
    # Isolated tests may point at a file outside the source tree. That path wins,
    # the deploy.yaml overlay is skipped, and production URLs cannot leak in.
    path_override = os.environ.get("ALIS_CONFIG_PATH") or os.environ.get("MCCLEAN_CONFIG_PATH")
    skip_overlay = bool(path_override) or os.environ.get("ALIS_IGNORE_DEPLOY_OVERLAY") == "1"
    if path_override:
        config_file = Path(os.path.expanduser(path_override))
        env = (os.environ.get("ALIS_CONFIG") or os.environ.get("MCCLEAN_CONFIG") or "isolated")
        if not config_file.exists():
            raise FileNotFoundError(
                f"ALIS_CONFIG_PATH not found: {config_file}. Isolated tests must supply a real file."
            )
    else:
        # ALIS_CONFIG, else an untracked config/active_env written at deployment, else local.
        active = _CONFIG_DIR / "active_env"
        env = (os.environ.get("ALIS_CONFIG") or os.environ.get("MCCLEAN_CONFIG")
               or (active.read_text().strip() if active.exists() else "") or "local")
        config_file = _CONFIG_DIR / f"config.{env}.yaml"
        if not config_file.exists():
            raise FileNotFoundError(
                f"Config not found: {config_file}. Set ALIS_CONFIG=local or =spark."
            )
    with open(config_file) as f:
        cfg = yaml.safe_load(f)

    # A deployment's own values live in an untracked overlay, so the tracked config stays neutral.
    overlay = _CONFIG_DIR / "deploy.yaml"
    if overlay.exists() and not skip_overlay:
        with open(overlay) as f:
            cfg.update(yaml.safe_load(f) or {})

    # Expand ~ in secrets_path so it points at the real home dir.
    if cfg.get("secrets_path"):
        cfg["secrets_path"] = os.path.expanduser(cfg["secrets_path"])

    # Resolve every paths: entry to an absolute path against the project root.
    resolved = {}
    for key, val in (cfg.get("paths") or {}).items():
        p = Path(os.path.expanduser(str(val)))
        if not p.is_absolute():
            p = _PROJECT_ROOT / p
        resolved[key] = str(p.resolve())
    cfg["paths"] = resolved

    # Resolve source_root (the READ-ONLY source boundary) to an absolute path.
    if cfg.get("source_root"):
        _sr = Path(os.path.expanduser(str(cfg["source_root"])))
        if not _sr.is_absolute():
            _sr = _PROJECT_ROOT / _sr
        cfg["source_root"] = str(_sr.resolve())

    cfg["_environment"] = env
    cfg["_project_root"] = str(_PROJECT_ROOT)
    return cfg


if __name__ == "__main__":
    import json

    c = load_config()
    print(f"Loaded config for environment: {c['_environment']}")
    print(json.dumps(c, indent=2))
