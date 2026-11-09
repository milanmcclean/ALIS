"""Rendering-refinement schema — lean but real.

The data contract for the image-to-image application (local equivalent of the organization's
cloud render-enhancement workflow). Pipeline internals (ComfyUI graphs, models) fill in
when that app is built; here we pin only the contract. Output is always `generated`, so
its Provenance records that.
"""
from datetime import datetime
from enum import Enum
from typing import Optional

from pydantic import BaseModel

from .common import Provenance


class RefinementType(str, Enum):
    photoreal = "photoreal"
    relight = "relight"
    material_change = "material_change"
    upscale = "upscale"
    cleanup = "cleanup"
    style_transfer = "style_transfer"
    other = "other"


class RenderJob(BaseModel):
    job_id: str
    source_image_ref: str
    instruction: str                    # the edit prompt
    refinement_type: RefinementType
    workflow_ref: Optional[str] = None  # which ComfyUI workflow / model was used
    output_image_ref: Optional[str] = None
    provenance: Provenance              # method should be `generated`
    created_at: datetime
