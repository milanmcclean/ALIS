"""Vision-fallback interface for 'blind' pages (image-dominant, no usable text layer).

A scanned or fully-rastered sheet has no text layer for vector extraction to read. Such a
page is routed through this interface to a vision model. The REAL implementation (Qwen3-VL
or the chosen Spark vision model) is wired in during the Spark deployment phase.

qwen3-14b is NOT a document-vision model and must NOT be placed behind this interface —
using it would produce unreliable, invented content, violating the platform's never-fabricate
guarantee. On the PC test bench there is therefore no real model: the stub below refuses to
invent anything and returns an unresolved result, so the parser flags the page rather than
guessing. Only the model behind the interface is deferred; the interface, the blind-page
detection, and the routing are built and tested now.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional, Protocol


@dataclass
class BlindPage:
    """A page that vector extraction could not read, handed to a VisionFallback."""
    page_number: int
    image_png: Optional[bytes] = None  # rendered raster of the page, supplied by the parser
    width: float = 0.0
    height: float = 0.0
    reason: str = "image_dominant_no_text_layer"


@dataclass
class VisionResult:
    """What a vision model returns for a blind page.

    `resolved` is True ONLY when a real model actually produced content. The stub returns
    resolved=False with empty content, which the parser treats as "still unread" — it never
    fabricates a value from an unresolved result.
    """
    resolved: bool
    # field_name -> (value, confidence). Empty unless a real model populated it.
    title_block_fields: dict = field(default_factory=dict)
    spaces: list = field(default_factory=list)
    callouts: list = field(default_factory=list)
    note: str = ""


class VisionFallback(Protocol):
    """The clean interface the parser routes blind pages through.

    Implementations MUST NOT fabricate. If the model cannot read a value, omit it; the parser
    will flag the page rather than guess.
    """

    name: str

    def read_blind_page(self, page: BlindPage) -> VisionResult:
        ...


class StubVisionFallback:
    """Spark-deferred stub used on the PC test bench.

    There is no document-vision model here, so this NEVER invents content. It returns an
    unresolved VisionResult, causing the parser to mark the page requires_vision and increment
    the flagged counter — never-fabricate preserved. Swap in the real Spark vision model later.
    """

    name = "stub-deferred-to-spark"

    def read_blind_page(self, page: BlindPage) -> VisionResult:
        return VisionResult(
            resolved=False,
            note=(
                f"page {page.page_number} requires vision ({page.reason}); no document-vision "
                "model on this bench — deferred to Spark (Qwen3-VL). Content intentionally left "
                "unresolved (never-fabricate)."
            ),
        )
