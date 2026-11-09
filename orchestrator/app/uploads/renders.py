"""Files behind image refinement: the source a user sends, and what the model made from it.

A result stays on the compute node, under data/renders, until its conversation is deleted. The source is needed only
for the job, so it goes when the job ends. A source is re-encoded on the way in, so only pixels reach the image
service, and no metadata comes along. ComfyUI runs with its input and output folders under data/renders/work, so its
own copies can be removed too, because it has no route for that.
"""
from __future__ import annotations

import io
import re
import secrets
import time
from pathlib import Path

TREE_ROOT = Path(__file__).resolve().parents[2]
FEATURE_FLAG = "image_refinement_enabled"
MAX_SOURCE_BYTES = 64 * 1024 * 1024
MAX_SOURCE_EDGE = 4096
# A source no job came for, such as a page closed between the upload and the job.
UNUSED_SOURCE_S = 24 * 3600
_SOURCE_REF = re.compile(r"^rsrc-[0-9a-f]{32}$")
_JOB_ID = re.compile(r"^[A-Za-z0-9_-]{1,80}$")


class NotAnImage(ValueError):
    pass


def _root(cfg: dict) -> Path:
    return Path(cfg.get("renders_dir") or TREE_ROOT / "data" / "renders")


def save_source(cfg: dict, data: bytes) -> str:
    from PIL import Image, UnidentifiedImageError
    try:
        with Image.open(io.BytesIO(data)) as image:
            image.load()
            rgb = image.convert("RGB")
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError) as e:
        raise NotAnImage("That file isn't a readable image.") from e
    rgb.thumbnail((MAX_SOURCE_EDGE, MAX_SOURCE_EDGE))
    ref = f"rsrc-{secrets.token_hex(16)}"
    folder = _root(cfg) / "sources"
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    for old in folder.glob("rsrc-*.png"):
        if time.time() - old.stat().st_mtime > UNUSED_SOURCE_S:
            old.unlink(missing_ok=True)
    rgb.save(folder / f"{ref}.png", "PNG")
    return ref


def source_path(cfg: dict, ref: str) -> Path:
    """Where a source lives. A ref that isn't one of ours, such as a path, is refused."""
    if not _SOURCE_REF.match(ref or ""):
        raise FileNotFoundError("not a source reference")
    path = _root(cfg) / "sources" / f"{ref}.png"
    if not path.is_file():
        raise FileNotFoundError("that source image is gone")
    return path


def output_path(cfg: dict, job_id: str) -> Path:
    if not _JOB_ID.match(job_id or ""):
        raise FileNotFoundError("not a job id")
    return _root(cfg) / "outputs" / f"{job_id}.png"


def save_output(cfg: dict, job_id: str, data: bytes) -> None:
    path = output_path(cfg, job_id)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.write_bytes(data)


def forget_source(cfg: dict, ref: str) -> None:
    try:
        source_path(cfg, ref).unlink(missing_ok=True)
    except FileNotFoundError:
        pass


def clean_work(cfg: dict, job_id: str) -> None:
    """Remove ComfyUI's own copies of this job's image and result."""
    if not _JOB_ID.match(job_id or ""):
        return
    work = _root(cfg) / "work"
    (work / "input" / f"{job_id}.png").unlink(missing_ok=True)
    for made in (work / "output").glob(f"alis_{job_id}_*"):
        made.unlink(missing_ok=True)


def delete_job(cfg: dict, job_id: str) -> None:
    output_path(cfg, job_id).unlink(missing_ok=True)
    clean_work(cfg, job_id)
