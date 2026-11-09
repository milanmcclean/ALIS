"""Real file-based application logging.

journald-only was not enough: swallowed failures left no trace anyone could debug. This wires a
rotating file log at paths.logs/alis.log so job failures, model-call errors, and degraded
results are visible on disk to someone who isn't the developer. Console (journald) is kept too.
"""
from __future__ import annotations

import logging
import os
from logging.handlers import RotatingFileHandler

_CONFIGURED = False
_ROOT = "alis"


def setup_logging(cfg: dict | None = None, level: int = logging.INFO) -> str:
    """Idempotent. Attach a rotating file handler (+ console) to the 'alis' logger tree."""
    global _CONFIGURED
    root = logging.getLogger(_ROOT)
    if _CONFIGURED:
        return getattr(root, "_logfile", "")
    log_dir = (cfg or {}).get("paths", {}).get("logs") if cfg else None
    if not log_dir:
        here = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        log_dir = os.path.join(here, "logs")
    os.makedirs(log_dir, exist_ok=True)
    logfile = os.path.join(log_dir, "alis.log")
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(name)s | %(message)s")
    fh = RotatingFileHandler(logfile, maxBytes=10 * 1024 * 1024, backupCount=5)
    fh.setFormatter(fmt)
    sh = logging.StreamHandler()
    sh.setFormatter(fmt)
    root.setLevel(level)
    root.handlers[:] = [fh, sh]
    root.propagate = False
    root._logfile = logfile  # type: ignore[attr-defined]
    _CONFIGURED = True
    root.info("logging initialized -> %s", logfile)
    return logfile


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(_ROOT + "." + name.replace("app.", "").replace("__main__", "main"))
