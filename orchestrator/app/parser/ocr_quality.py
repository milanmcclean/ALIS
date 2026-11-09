"""Is an OCR result a reading of the page, or something the model made up?

Asked to read a page with no text on it, the OCR model can answer with a plausible-looking invention. On pure noise
it returned a Chinese table of years. It reports no confidence, so these checks stand in for one, and text that
fails them is never indexed. Two checks, one on each side of the model:

- Before: a document has quiet background. Blocks of noise or texture have almost none. Measured on 377 real scanned
  pages, the quiet share was 0.12 at the lowest and 0.55 at the median. On noise and textures it was 0 to 0.03.
- After: the text is cleaned of the model's layout markup, then has to hold something, in the script this
  deployment reads. No script but Latin appears in the 1,026 OCR passages this was measured on, where the most
  letters from any other script in one passage was 1.7%.
"""
from __future__ import annotations

import io
import re
from collections import Counter
from dataclasses import dataclass

MIN_QUIET_SHARE = 0.08
MAX_FOREIGN_LETTERS = 0.2
MIN_REPEAT_TOKENS = 12
MAX_REPEAT_SHARE = 0.5
_BLOCK = 16
_QUIET_STD = 6.0
_LONG_EDGE = 1000

_MODEL_TOKENS = re.compile(r"</?(?:x_|y_|class_)[^>\s]*>")
_EMPTY_ROW = re.compile(r"^[\s&]*\\\\[\s&\\]*$", re.M)
_RUNAWAY_CELLS = re.compile(r"(?:\s*&\s*(?:\\\\\s*)?){6,}")
_TABLE_SYNTAX = re.compile(r"\\begin\{tabular\}\{[^}]*\}|\\end\{tabular\}|\\hline|\\\\|&|\*\*")


@dataclass(frozen=True)
class Verdict:
    ok: bool
    text: str = ""
    reason: str = ""


def quiet_share(image) -> float:
    """The share of the page in blocks with almost no variation, read from a PIL image."""
    import numpy as np
    small = image.convert("L")
    small.thumbnail((_LONG_EDGE, _LONG_EDGE))
    pixels = np.asarray(small, dtype=np.float32)
    h, w = pixels.shape
    rows, cols = h // _BLOCK, w // _BLOCK
    if not rows or not cols:
        return 1.0
    blocks = pixels[:rows * _BLOCK, :cols * _BLOCK].reshape(rows, _BLOCK, cols, _BLOCK).std(axis=(1, 3))
    return float((blocks < _QUIET_STD).mean())


def page_is_noise(png_bytes: bytes, min_quiet: float = MIN_QUIET_SHARE) -> bool:
    from PIL import Image
    return quiet_share(Image.open(io.BytesIO(png_bytes))) < min_quiet


def assess_text(text: str, *, max_foreign: float = MAX_FOREIGN_LETTERS) -> Verdict:
    """Clean what the model emitted, and say whether what's left can be a reading of a page."""
    cleaned = _MODEL_TOKENS.sub(" ", text or "")
    cleaned = _RUNAWAY_CELLS.sub(" ", cleaned)
    cleaned = _EMPTY_ROW.sub("", cleaned)
    cleaned = "\n".join(line.rstrip() for line in cleaned.splitlines() if line.strip()).strip()
    content = _TABLE_SYNTAX.sub(" ", cleaned)
    if not any(c.isalnum() for c in content):
        return Verdict(False, reason="only layout markup, no text")
    letters = [c for c in content if c.isalpha()]
    foreign = sum(1 for c in letters if ord(c) > 0x24F)
    if letters and foreign / len(letters) > max_foreign:
        return Verdict(False, reason="text in a script this deployment doesn't read")
    words = content.split()
    if len(words) >= MIN_REPEAT_TOKENS and Counter(words).most_common(1)[0][1] / len(words) > MAX_REPEAT_SHARE:
        return Verdict(False, reason="the same token repeated")
    return Verdict(True, text=cleaned)
