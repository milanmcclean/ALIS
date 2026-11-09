"""Document-reading parser — the shared substrate every application consumes.

Vector-first extraction (PyMuPDF/pdfplumber) producing a validated DocumentSet, with a
vision-fallback hook for image-dominant ("blind") pages. Never fabricates: a value exists
only when it was actually extracted; otherwise it is left absent and the page is flagged.
"""
from .extract import extract_document_set
from .vision import BlindPage, StubVisionFallback, VisionFallback, VisionResult

__all__ = [
    "extract_document_set",
    "VisionFallback",
    "StubVisionFallback",
    "BlindPage",
    "VisionResult",
]
