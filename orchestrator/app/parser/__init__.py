"""Document-reading parser — the shared substrate every application consumes.

Vector-first extraction (PyMuPDF/pdfplumber) producing a validated DocumentSet, with a
vision-fallback hook for image-dominant ("blind") pages. Never fabricates: a value exists
only when it was actually extracted; otherwise it is left absent and the page is flagged.

Spark tree: the real Qwen3VLVisionFallback is staged behind the VisionFallback Protocol and
selected via make_vision_fallback(cfg) (config `vision_backend: stub|qwen3vl`, default stub).
"""
from .extract import extract_document_set
from .vision import (
    BlindPage,
    Qwen3VLVisionFallback,
    StubVisionFallback,
    VisionFallback,
    VisionResult,
    make_vision_fallback,
)

__all__ = [
    "extract_document_set",
    "VisionFallback",
    "StubVisionFallback",
    "Qwen3VLVisionFallback",
    "make_vision_fallback",
    "BlindPage",
    "VisionResult",
]
