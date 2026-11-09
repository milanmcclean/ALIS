"""Vision-fallback interface for 'blind' pages (image-dominant, no usable text layer).

A scanned or fully-rastered sheet has no text layer for vector extraction to read. Such a page
is routed through this interface to a vision model.

This is the SPARK tree's copy. It stages the REAL backend (Qwen3VLVisionFallback) behind the
same VisionFallback Protocol, selected by config (`vision_backend: stub|qwen3vl`). On the PC
bench the default stays `stub` (no document-vision model here; qwen3-14b is NOT one and must not
be wired). On the Spark, `config.spark.yaml` sets `qwen3vl` to use the served Qwen3-VL. 

Never-fabricate is preserved end to end: a vision backend returns only what it actually read, and
the parser wraps those into ProvenancedValue(method=vision, verification=unverified) — never as
confirmed facts. If the backend cannot read a value it omits it, and the parser flags the page.
"""
from __future__ import annotations

import base64
import json
import re
from dataclasses import dataclass, field
from typing import Optional, Protocol

from app.plugins import make, register
from schemas.document import CalloutKind

from .ocr_quality import MAX_FOREIGN_LETTERS, MIN_QUIET_SHARE, assess_text, quiet_share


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

    `resolved` is True ONLY when a real model actually produced content. A stub / failed read
    returns resolved=False with empty content, which the parser treats as "still unread" — it
    never fabricates a value from an unresolved result.

    Content shape (consumed by the parser's _apply_vision):
      title_block_fields : {field_name: (value, confidence)}
      spaces             : [(name, area_sqft_or_None, confidence), ...]
      callouts           : [(kind, value, confidence), ...]

    A backend may instead (or additionally) return `ocr_text`: the recovered text layer of the
    page as plain/markdown text. When present, the parser runs its existing never-fabricate
    extractors over it (method=vision) and stores it as the sheet's raw_text — i.e. an OCR/parse
    backend recovers the text layer and the vector pipeline reads it. `ocr_text` carries only what
    the backend actually transcribed; empty means nothing was read (still-unread page).
    """
    resolved: bool
    title_block_fields: dict = field(default_factory=dict)
    spaces: list = field(default_factory=list)
    callouts: list = field(default_factory=list)
    ocr_text: str = ""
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
    """Spark-deferred stub used on the PC test bench (and the default everywhere until deploy).

    There is no document-vision model here, so this NEVER invents content. It returns an
    unresolved VisionResult, causing the parser to mark the page requires_vision and increment
    the flagged counter — never-fabricate preserved.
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


# Qwen-recommended document prompt: transcribe + extract structured fields, explicitly forbidding
# invention. The "omit if absent" instruction is never-fabricate enforced at the prompt layer too.
_DOC_PROMPT = (
    "You are reading a single document sheet. Transcribe what is actually printed "
    "and return ONLY a JSON object with keys: "
    "title_block (object of field:value among project_name, project_address, parcel_apn, "
    "sheet_number, sheet_title, document_date, revision_id, designer_org), "
    "spaces (array of {name, area_sqft}), "
    "callouts (array of {kind, value} where kind is one of " + ", ".join(k.value for k in CalloutKind) + "). "
    "CRITICAL: include a field ONLY if it is legibly present on the sheet. If something is not "
    "there or is unreadable, OMIT it — never guess, never fill a placeholder. Return JSON only."
)


def _parse_area_sqft(value) -> Optional[float]:
    """Extract a square-foot NUMBER from a vision `area_sqft` value ('137 SF', '1,370 sq ft',
    137, '137.5'). Returns None when nothing legible and positive is present — an unreadable or
    absent area stays ABSENT, never fabricated into a 0 or a guess (never-fabricate at the parse
    layer). Booleans and non-positive numbers are rejected (a room area is a positive quantity)."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value) if value > 0 else None
    if not isinstance(value, str):
        return None
    m = re.search(r"\d[\d,]*(?:\.\d+)?", value)
    if not m:
        return None
    try:
        f = float(m.group(0).replace(",", ""))
    except ValueError:
        return None
    return f if f > 0 else None


class Qwen3VLVisionFallback:
    """Real document-vision backend: the Spark's served Qwen3-VL via the OpenAI-compatible API.

    Not exercised on hosts without the model. Construction is offline-safe
    (it only builds a client); a network call happens solely inside read_blind_page. Uses the
    Qwen Instruct document settings (temperature 0.7, top_p 0.8) and a markdown/JSON document
    prompt. Honors never-fabricate: returns only what the model reported it actually read; the
    parser wraps values as ProvenancedValue(method=vision, verification=unverified).
    """

    name = "qwen3vl"

    def __init__(self, cfg: dict, client=None):
        # cfg is the loaded config (config/loader.load_config()).
        self.endpoint = cfg.get("vision_model_endpoint")
        self.model = cfg.get("vision_model_name")
        self.temperature = 0.7
        self.top_p = 0.8
        self.max_tokens = max(int(cfg.get("model_min_max_tokens", 512)), 1024)
        self._client = client  # injectable for tests; built lazily otherwise (no call at construct)

    def _ensure_client(self):
        if self._client is None:
            from openai import OpenAI  # imported lazily so construction never needs the network
            self._client = OpenAI(base_url=self.endpoint, api_key="spark")
        return self._client

    def read_blind_page(self, page: BlindPage) -> VisionResult:
        if not page.image_png:
            return VisionResult(resolved=False, note="no rendered image supplied for blind page")
        try:
            data_uri = "data:image/png;base64," + base64.b64encode(page.image_png).decode()
            client = self._ensure_client()
            resp = client.chat.completions.create(
                model=self.model,
                temperature=self.temperature,
                top_p=self.top_p,
                max_tokens=self.max_tokens,
                messages=[{
                    "role": "user",
                    "content": [
                        {"type": "text", "text": _DOC_PROMPT},
                        {"type": "image_url", "image_url": {"url": data_uri}},
                    ],
                }],
            )
            raw = resp.choices[0].message.content or ""
            return self._parse(raw, page)
        except Exception as e:  # never-fabricate: any failure => unresolved, nothing invented
            return VisionResult(resolved=False, note=f"qwen3vl read failed: {e!r}")

    @staticmethod
    def _parse(raw: str, page: BlindPage) -> VisionResult:
        """Parse the model's JSON into the parser's content shape. Unparseable => unresolved."""
        m = re.search(r"\{.*\}", raw, re.S)
        if not m:
            return VisionResult(resolved=False, note="qwen3vl returned no JSON object")
        try:
            data = json.loads(m.group(0))
        except json.JSONDecodeError:
            return VisionResult(resolved=False, note="qwen3vl JSON did not parse")

        conf = 0.75  # vision read — unverified; a human still confirms. Never presented as fact.
        tb = {}
        for k, v in (data.get("title_block") or {}).items():
            if isinstance(v, str) and v.strip():
                tb[k] = (v.strip(), conf)
        spaces = []
        for s in (data.get("spaces") or []):
            name = (s or {}).get("name")
            if isinstance(name, str) and name.strip():
                # area_sqft is captured when legible, else None (absent, never fabricated)
                spaces.append((name.strip(), _parse_area_sqft((s or {}).get("area_sqft")), conf))
        callouts = []
        for c in (data.get("callouts") or []):
            kind = (c or {}).get("kind")
            val = (c or {}).get("value")
            if isinstance(kind, str) and isinstance(val, str) and val.strip():
                callouts.append((kind.strip(), val.strip(), conf))

        resolved = bool(tb or spaces or callouts)
        return VisionResult(
            resolved=resolved,
            title_block_fields=tb,
            spaces=spaces,
            callouts=callouts,
            note=("qwen3vl read" if resolved else "qwen3vl returned nothing legible — page flagged"),
        )


# --- OCR-engine transport seam (kind "ocr_transport") -----------------------------------------
# The engine-specific part of a document-OCR backend is ONLY the HTTP shape: POST a PNG crop, get
# back a list of {bbox, text} elements. The crop-first tiling (whole + title-block corner + edge
# strips) is engine-agnostic and stays in NemotronParseVisionFallback. Extracting the HTTP shape as
# a registered transport makes a different OCR engine (e.g. MinerU) a one-line register() + a config
# `ocr_transport:` entry that REUSES the tiling — the adapter's only job is to normalize the engine's
# response to the common element contract: a list of {"bbox": [x, y, ...], "text": "..."} dicts.
@register("ocr_transport", "nemotron_parse")
def _build_nemotron_parse_transport(params: dict):
    endpoint = (params.get("endpoint") or "http://localhost:8100").rstrip("/")
    timeout = int(params.get("timeout", 240))

    def _post(png_bytes: bytes) -> list:
        import requests  # lazy: construction never needs the network
        resp = requests.post(
            endpoint + "/parse",
            files={"file": ("page.png", png_bytes, "image/png")},
            timeout=timeout,
        )
        resp.raise_for_status()
        return resp.json().get("elements", []) or []

    return _post


class NemotronParseVisionFallback:
    """Real document-OCR backend: NVIDIA Nemotron-Parse served on the Spark (:8100, serve.py).

    Nemotron-Parse is an OCR + document-layout model, not a semantic field extractor: POST an
    image, get back {elements:[{class, bbox, text}]} — the transcribed text regions of the page.
    This backend RECOVERS THE TEXT LAYER of a blind (image-only) sheet: it renders/crops the page,
    POSTs each crop to /parse, and aggregates the transcribed text into VisionResult.ocr_text. The
    parser then runs its existing never-fabricate extractors over that text (method=vision) — the
    same code path that reads a real text-layer page — and keeps the full text as raw_text.

    TILING (measured necessity, not a nicety): on a large-format plotted sheet (E-size, ~3000pt),
    Parse downsamples its input to a fixed working resolution, so a whole-sheet render loses the
    small title-block text and returns ~nothing. Cropping the title-block EDGE STRIPS (which sit on
    the right OR bottom edge depending on the sheet) recovers it. So each blind page is read as:
    whole (downscaled) + right strip + bottom strip, and the transcriptions are merged. The whole
    pass still covers text-dense cover/index sheets; the strips cover sheet title blocks.

    CROP-FIRST TITLE-BLOCK STAGE: the edge strips still share a downscale budget with
    the whole sheet edge — a full-height right strip on a 6000px render is scaled DOWN toward
    strip_long_edge, so the small corner title-block text loses resolution exactly where it is
    densest. A title block overwhelmingly sits in a COMPACT CORNER (bottom-right), so we add an
    EXPLICIT corner crop read at (near-)NATIVE resolution: because the corner is a small fraction of
    the sheet, its native pixel size already lands in Parse's sweet spot, so it is NOT downscaled and
    the title-block text keeps the full rendered ppi. This is the resolution fix the literature
    reports at 86-95% vs. OCR-ing a downscaled full sheet. The strips are KEPT (they still catch an
    elongated full-edge title block and text-dense sheets); the corner is additive, config-gated.

    Never-fabricate: only text the model actually emitted is returned. A crop that errors or reads
    nothing contributes nothing (it is not a value, and no placeholder is invented). If NO crop
    yields text, the result is unresolved and the parser flags the page. The corner crop NEVER
    invents a sheet number — it only feeds cleaner pixels to the same OCR + same extractors.
    """

    name = "nemotron_parse"

    # Fractions of the (already-rendered) raster taken as title-block edge strips, and the long-edge
    # each crop is downscaled toward before POSTing (Parse works best around ~1600-2700px; a huge
    # crop is downsampled internally and loses small text). Overridable via config.
    _DEFAULT_ENDPOINT = "http://localhost:8100"
    _DEFAULT_STRIP_FRAC = 0.22
    _DEFAULT_WHOLE_LONG_EDGE = 1600
    _DEFAULT_STRIP_LONG_EDGE = 2700
    _DEFAULT_TIMEOUT = 240
    # Explicit title-block corner crop. The corner box is a fraction of width x height; it is read at
    # native resolution UNLESS it exceeds corner_long_edge (kept high so a typical corner passes
    # through untouched). Default to the single bottom-right corner — the dominant title-block
    # location — so only ONE extra /parse call is added per blind page.
    _DEFAULT_CORNERS = ("br",)
    _DEFAULT_CORNER_FRAC_X = 0.33
    _DEFAULT_CORNER_FRAC_Y = 0.46
    _DEFAULT_CORNER_LONG_EDGE = 3200
    _VALID_CORNERS = ("br", "bl", "tr", "tl")

    def __init__(self, cfg: dict, client=None):
        self.min_quiet_share = float(cfg.get("ocr_min_quiet_share", MIN_QUIET_SHARE))
        self.max_foreign_letters = float(cfg.get("ocr_max_foreign_letters", MAX_FOREIGN_LETTERS))
        self.endpoint = (cfg.get("parse_endpoint") or self._DEFAULT_ENDPOINT).rstrip("/")
        self.strip_frac = float(cfg.get("parse_edge_strip_frac", self._DEFAULT_STRIP_FRAC))
        self.whole_long_edge = int(cfg.get("parse_whole_long_edge_px", self._DEFAULT_WHOLE_LONG_EDGE))
        self.strip_long_edge = int(cfg.get("parse_strip_long_edge_px", self._DEFAULT_STRIP_LONG_EDGE))
        self.timeout = int(cfg.get("parse_timeout_s", self._DEFAULT_TIMEOUT))
        # Corner-crop config (title-block crop-first stage). An empty list disables the stage.
        corners = cfg.get("parse_titleblock_corners", list(self._DEFAULT_CORNERS))
        self.corners = tuple(c for c in (corners or []) if c in self._VALID_CORNERS)
        self.corner_frac_x = float(cfg.get("parse_titleblock_frac_x", self._DEFAULT_CORNER_FRAC_X))
        self.corner_frac_y = float(cfg.get("parse_titleblock_frac_y", self._DEFAULT_CORNER_FRAC_Y))
        self.corner_long_edge = int(cfg.get("parse_titleblock_long_edge_px", self._DEFAULT_CORNER_LONG_EDGE))
        self._client = client  # injectable for tests (a callable png_bytes -> elements list)
        # OCR-engine HTTP shape is a registered transport (kind "ocr_transport"); default is the
        # Nemotron-Parse /parse shape. Swap engines by registering another transport + setting
        # `ocr_transport:` in config. Resolved lazily so construction never needs the network.
        self.ocr_transport_name = (cfg.get("ocr_transport") or "nemotron_parse").lower()
        self._transport = None

    def _parse_crop(self, png_bytes: bytes) -> list:
        """Send one PNG crop to the OCR engine; return its elements (or [] on any failure)."""
        if self._client is not None:  # test seam: bypass the network entirely
            return self._client(png_bytes) or []
        if self._transport is None:
            self._transport = make(
                "ocr_transport", self.ocr_transport_name,
                {"endpoint": self.endpoint, "timeout": self.timeout},
                default="nemotron_parse")
        return self._transport(png_bytes) or []

    @staticmethod
    def _downscale(img, long_edge: int):
        from PIL import Image  # lazy import
        w, h = img.size
        longest = max(w, h)
        if longest <= long_edge:
            return img
        s = long_edge / float(longest)
        return img.resize((max(1, int(w * s)), max(1, int(h * s))), Image.LANCZOS)

    @staticmethod
    def _to_png(img) -> bytes:
        import io
        buf = io.BytesIO()
        img.save(buf, "PNG")
        return buf.getvalue()

    @staticmethod
    def _corner_box(W: int, H: int, corner: str, fx: float, fy: float):
        """Pure geometry: the pixel box (x0,y0,x1,y1) of a title-block corner crop.

        `fx`/`fy` are the corner's size as a fraction of width/height (clamped to [0.05, 1.0]).
        Returns None for an unknown corner. Unit-testable without PIL (see test_titleblock_crop)."""
        fx = min(max(fx, 0.05), 1.0)
        fy = min(max(fy, 0.05), 1.0)
        cw, ch = max(1, int(W * fx)), max(1, int(H * fy))
        if corner == "br":
            return (W - cw, H - ch, W, H)
        if corner == "bl":
            return (0, H - ch, cw, H)
        if corner == "tr":
            return (W - cw, 0, W, ch)
        if corner == "tl":
            return (0, 0, cw, ch)
        return None

    @staticmethod
    def _elements_text(elements: list) -> list:
        """Ordered, cleaned text lines from Parse elements (reading order: top-to-bottom by bbox)."""
        rows = []
        for e in elements:
            t = (e.get("text") or "").strip()
            if not t:
                continue  # never-fabricate: an empty region is not a value
            bbox = e.get("bbox") or [0, 0, 0, 0]
            y = bbox[1] if len(bbox) > 1 else 0
            rows.append((float(y), t))
        rows.sort(key=lambda r: r[0])
        return [t for _, t in rows]

    def read_blind_page(self, page: BlindPage) -> VisionResult:
        if not page.image_png:
            return VisionResult(resolved=False, note="no rendered image supplied for blind page")
        try:
            import io
            from PIL import Image
            base = Image.open(io.BytesIO(page.image_png)).convert("RGB")
        except Exception as e:  # never-fabricate: cannot even decode -> unresolved, nothing invented
            return VisionResult(resolved=False, note=f"nemotron_parse: could not decode raster: {e!r}")

        if quiet_share(base) < self.min_quiet_share:
            return VisionResult(resolved=False, note="nemotron_parse not asked: the page is noise or texture, with "
                                                     "no quiet background — page flagged")

        W, H = base.size
        f = min(max(self.strip_frac, 0.05), 0.9)
        # Crops: whole (downscaled) + EXPLICIT title-block corner(s) at native res + right/bottom
        # edge strips. The corner is read BEFORE the strips so its higher-resolution title-block
        # lines seed the dedup set first; the strips still catch elongated full-edge title blocks.
        # A corner crop is only downscaled if it exceeds corner_long_edge (kept high), so a typical
        # compact corner keeps the full rendered ppi — the resolution fix.
        crops = [("whole", self._downscale(base, self.whole_long_edge))]
        for corner in self.corners:
            box = self._corner_box(W, H, corner, self.corner_frac_x, self.corner_frac_y)
            if box is not None:
                crops.append((f"tb_{corner}",
                              self._downscale(base.crop(box), self.corner_long_edge)))
        crops += [
            ("right", self._downscale(base.crop((int(W * (1 - f)), 0, W, H)), self.strip_long_edge)),
            ("bottom", self._downscale(base.crop((0, int(H * (1 - f)), W, H)), self.strip_long_edge)),
        ]

        lines: list = []
        seen: set = set()
        notes: list = []
        ok_crops = 0
        for label, crop in crops:
            try:
                elements = self._parse_crop(self._to_png(crop))
            except Exception as e:  # a failed crop contributes nothing; never a fabricated value
                notes.append(f"{label}:err({e!r})")
                continue
            ok_crops += 1
            added = 0
            for t in self._elements_text(elements):
                key = t.lower()
                if key in seen:
                    continue  # strips overlap the whole; drop exact-duplicate lines
                seen.add(key)
                lines.append(t)
                added += 1
            notes.append(f"{label}:{added}")

        ocr_text = "\n".join(lines).strip()
        if not ocr_text:
            return VisionResult(
                resolved=False,
                note=f"nemotron_parse read nothing legible ({', '.join(notes)}) — page flagged",
            )
        verdict = assess_text(ocr_text, max_foreign=self.max_foreign_letters)
        if not verdict.ok:
            return VisionResult(
                resolved=False,
                note=f"nemotron_parse output refused: {verdict.reason} ({', '.join(notes)}) — page flagged",
            )
        return VisionResult(
            resolved=True,
            ocr_text=verdict.text,
            note=f"nemotron_parse OCR ({ok_crops}/{len(crops)} crops; {', '.join(notes)})",
        )


# --- vision-fallback seam (kind "vision") -----------------------------------------------------
# The whole-backend seam: each builder constructs a VisionFallback the parser consumes via the
# Protocol. Adding a backend (a different OCR engine with its own tiling, or a VLM) is a
# register("vision", "<name>") + `vision_backend: <name>` config entry — no caller changes.
@register("vision", "nemotron_parse")
def _build_nemotron_parse(cfg: dict, client=None):
    return NemotronParseVisionFallback(cfg, client=client)


@register("vision", "qwen3vl")
def _build_qwen3vl(cfg: dict, client=None):
    return Qwen3VLVisionFallback(cfg, client=client)


@register("vision", "stub")
def _build_stub(cfg: dict, client=None):
    return StubVisionFallback()


def make_vision_fallback(cfg: dict, client=None) -> VisionFallback:
    """Select the vision backend from config. `vision_backend: stub|qwen3vl|nemotron_parse`.

    PC/local config -> stub (no model present). config.spark.yaml -> nemotron_parse (served
    Nemotron-Parse OCR; the blind-page default on the Spark), with qwen3vl still selectable. This is
    the single switch the orchestrator calls; the parser accepts whichever fallback it is handed.
    An unknown backend name degrades safely to the stub (which never fabricates)."""
    backend = (cfg.get("vision_backend") or "stub").lower()
    return make("vision", backend, cfg, default="stub", client=client)
