"""DXF layouts: what the file's entities state, and what can be computed from their geometry.

`read_layouts` runs in a worker process and returns plain values. The rest turns those values into
chunks for the session collection and into provenanced Space and Callout values for the Sheet.

Never-fabricate holds here too. A value comes from a real entity or is computed from one, and
nothing here says what geometry means: a closed polyline is an outline with an area, not a named
thing. Units come only from $INSUNITS, and without it they are reported as unknown. Block definitions
are not expanded, external references are not loaded, and a paper layout's scale is not read.
"""
from __future__ import annotations

import math
from collections import Counter
from typing import Optional

GEOMETRY_NOTE = "Computed from geometry in the file, not read as stated text"
_GEOMETRY_CONFIDENCE = 0.95  # exact arithmetic over the file's coordinates; nothing checks those coordinates
_CHUNK_BUDGET = 1100  # stay under the chunker's window, so a chunk breaks between lines, not inside one
_SUMMARY_NAMES = 25   # names listed per kind in the compact summary

_FOOT_M = 0.3048
_SURVEY_FOOT_M = 1200 / 3937
# $INSUNITS code -> (name, meters per unit). 0 means unitless, and anything else isn't defined.
_UNITS = {
    1: ("inches", 0.0254), 2: ("feet", _FOOT_M), 3: ("miles", 1609.344), 4: ("millimeters", 0.001),
    5: ("centimeters", 0.01), 6: ("meters", 1.0), 7: ("kilometers", 1000.0), 8: ("microinches", 2.54e-8),
    9: ("mils", 2.54e-5), 10: ("yards", 0.9144), 11: ("angstroms", 1e-10), 12: ("nanometers", 1e-9),
    13: ("microns", 1e-6), 14: ("decimeters", 0.1), 15: ("decameters", 10.0), 16: ("hectometers", 100.0),
    17: ("gigameters", 1e9), 18: ("astronomical units", 1.495978707e11), 19: ("light years", 9.4607304725808e15),
    20: ("parsecs", 3.0856775814913673e16), 21: ("US survey feet", _SURVEY_FOOT_M),
    22: ("US survey inches", _SURVEY_FOOT_M / 12), 23: ("US survey yards", _SURVEY_FOOT_M * 3),
    24: ("US survey miles", _SURVEY_FOOT_M * 5280),
}
_DIM_TYPES = {0: "linear", 1: "aligned", 2: "angular", 3: "diameter", 4: "radius", 5: "angular 3-point", 6: "ordinate"}
_CAPPED_KINDS = ("texts", "dimensions", "inserts", "closed_polylines")


# ---- reading (worker process) ------------------------------------------------------------------
# Text kept per layout. Item caps bound the structured lists; this bounds the searchable text itself.
_MAX_TEXT_CHARS = 8 * 1024 * 1024


def _finite(*values: float) -> None:
    """A damaged file can hold NaN or infinite coordinates. They are never passed on as numbers."""
    if not all(math.isfinite(v) for v in values):
        raise ValueError("non-finite coordinate")


def _bulge_segment(chord: float, bulge: float) -> tuple[float, float]:
    """A bulged polyline segment: (signed area between chord and arc, arc length)."""
    if chord == 0.0:
        return 0.0, 0.0
    theta = 4.0 * math.atan(abs(bulge))
    radius = chord / (2.0 * math.sin(theta / 2.0))
    return math.copysign(radius * radius / 2.0 * (theta - math.sin(theta)), bulge), radius * theta


def _flat_measure(points: list) -> tuple[float, float]:
    """Area and perimeter of a closed [(x, y, bulge)]. Shoelace plus each arc's segment. A self-crossing
    outline gets the net area, which is what the shoelace formula yields."""
    twice_area, arcs, perimeter = 0.0, 0.0, 0.0
    for (x0, y0, bulge), (x1, y1, _) in zip(points, points[1:] + points[:1]):
        _finite(x0, y0, bulge)
        twice_area += x0 * y1 - x1 * y0
        chord = math.hypot(x1 - x0, y1 - y0)
        if bulge:
            segment, length = _bulge_segment(chord, bulge)
            arcs += segment
            perimeter += length
        else:
            perimeter += chord
    area = abs(twice_area / 2.0 + arcs)
    _finite(area, perimeter)
    return area, perimeter


def _spatial_measure(points: list) -> tuple[Optional[float], float]:
    """Area and perimeter of a closed 3D outline. Newell's normal gives the area if it lies in one
    plane. If it doesn't, there is no single area to report, so area is None."""
    perimeter = sum(math.dist(a, b) for a, b in zip(points, points[1:] + points[:1]))
    nx = ny = nz = 0.0
    for (x0, y0, z0), (x1, y1, z1) in zip(points, points[1:] + points[:1]):
        nx += y0 * z1 - z0 * y1
        ny += z0 * x1 - x0 * z1
        nz += x0 * y1 - y0 * x1
    size = math.sqrt(nx * nx + ny * ny + nz * nz)
    _finite(size, perimeter)
    if size == 0.0:
        return 0.0, perimeter
    scale = max(1.0, max(abs(c) for p in points for c in p))
    ox, oy, oz = points[0]
    if any(abs((x - ox) * nx + (y - oy) * ny + (z - oz) * nz) / size > 1e-9 * scale for x, y, z in points):
        return None, perimeter
    return size / 2.0, perimeter


def _polyline_corners(e) -> list:
    """Vertices in world coordinates, as (x, y). All finite, or this raises."""
    if e.dxftype() == "LWPOLYLINE":
        corners = [(v.x, v.y) for v in e.vertices_in_wcs()]
    else:
        ocs = e.ocs()
        located = [v.dxf.location for v in e.vertices]
        corners = [(p.x, p.y) for p in (located if e.is_3d_polyline else (ocs.to_wcs(q) for q in located))]
    _finite(*(c for xy in corners for c in xy))
    return corners


def _measure_closed_polyline(e, corners: list) -> dict:
    if len(corners) < 2:
        raise ValueError("closed polyline with fewer than two vertices")
    if e.dxftype() == "LWPOLYLINE":
        area, perimeter = _flat_measure([(x, y, b) for x, y, b in e.get_points("xyb")])
    elif e.is_3d_polyline:
        area, perimeter = _spatial_measure([(p.x, p.y, p.z) for p in (v.dxf.location for v in e.vertices)])
    else:
        area, perimeter = _flat_measure([(v.dxf.location.x, v.dxf.location.y, v.dxf.get("bulge", 0.0)) for v in e.vertices])
    _finite(perimeter, *(() if area is None else (area,)))
    return {"area": None if area is None else round(area, 6), "perimeter": round(perimeter, 6), "vertices": len(corners)}


def _dimension(e) -> dict:
    kind = e.dimtype
    if kind not in _DIM_TYPES:
        raise ValueError(f"unknown dimension type {kind}")
    measured = e.get_measurement()
    if kind == 6:  # ezdxf returns the vector to the feature; bit 64 says which axis this one measures
        axis = "x" if e.dxf.dimtype & 64 else "y"
        measured = measured.x if axis == "x" else measured.y
    measured = float(measured)
    _finite(measured)
    raw = e.dxf.get("text", "") or ""
    # "" and "<>" show the measurement as it is, and a single space hides the text altogether.
    override = None
    if raw not in ("", "<>", " "):
        from ezdxf.tools.text import plain_mtext
        override = plain_mtext(raw).strip() or None
    at = e.dxf.get("text_midpoint")
    at = e.ocs().to_wcs(at) if at is not None else e.dxf.defpoint
    _finite(at.x, at.y)
    scale = 1.0
    try:
        scale = float(e.override().get("dimlfac", 1.0) or 1.0)
    except Exception:  # noqa: BLE001 — a missing style only costs the scale note, not the dimension
        pass
    return {"type": _DIM_TYPES[kind], "measured": round(measured, 6), "angle": kind in (2, 5), "override": override,
            "replaces_measurement": override is not None and "<>" not in raw, "text_hidden": raw == " ",
            "layer": e.dxf.layer, "x": round(at.x, 6), "y": round(at.y, 6), "dimlfac": None if scale == 1.0 else scale}


def _anchor(e, point) -> tuple[float, float]:
    p = e.ocs().to_wcs(point)
    _finite(p.x, p.y)
    return p.x, p.y


def _text_item(kind: str, text: str, xy: tuple, layer: str, height: float) -> dict:
    return {"kind": kind, "text": text, "x": round(xy[0], 6), "y": round(xy[1], 6), "layer": layer,
            "height": round(float(height), 6)}


class _Layout:
    """One layout's tally. Totals keep counting past the cap; only the kept items stop growing."""

    def __init__(self, layout, units: dict, file_state: dict, doc, max_items: int):
        self.doc = doc
        self.max_items = max_items
        self.out = {
            "layout": layout.name, "is_model": bool(layout.is_modelspace), "units": units, "extents": None,
            "text": "", "entity_total": 0, "entity_counts": Counter(), "layers": Counter(),
            "texts": [], "more_text": [], "dimensions": [], "inserts": [], "closed_polylines": [], "blocks": {},
            "linework": {}, "open_polylines": 0, "totals": Counter(), "capped": {}, "skipped": Counter(),
            "skipped_total": 0, "max_items": max_items, **file_state}
        self.strings: list = []
        self.text_seen = 0
        self.text_kept = 0
        self.box: Optional[list] = None

    def _grow(self, *points) -> None:
        for x, y in points:
            if self.box is None:
                self.box = [x, y, x, y]
            else:
                b = self.box
                b[0], b[1], b[2], b[3] = min(b[0], x), min(b[1], y), max(b[2], x), max(b[3], y)

    def _keep(self, kind: str, item: dict) -> bool:
        self.out["totals"][kind] += 1
        if len(self.out[kind]) < self.max_items:
            self.out[kind].append(item)
            return True
        self.out["capped"][kind] = {"kept": self.max_items, "total": self.out["totals"][kind]}
        return False

    def _text(self, kind: str, text: str, xy: tuple, layer: str, height: float) -> None:
        text = (text or "").strip()
        self._grow(xy)
        if not text:
            return
        positioned = self._keep("texts", _text_item(kind, text, xy, layer, height))
        self.text_seen += len(text)
        if self.text_kept + len(text) > _MAX_TEXT_CHARS:  # the bound on what leaves the worker process
            self.out["capped"]["text_chars"] = {"kept": self.text_kept, "total": self.text_seen}
            return
        self.text_kept += len(text)
        self.strings.append(text)
        if not positioned:
            self.out["more_text"].append(text)  # past the item cap it loses position, but stays searchable

    def _linework(self, kind: str, layer: str, length: float) -> None:
        if length < 0:
            raise ValueError("negative length")
        current = self.out["linework"].get(layer, {}).get(kind, {"length": 0.0})["length"]
        _finite(length, current + length)  # each value can be fine while their sum overflows
        row = self.out["linework"].setdefault(layer, {})
        entry = row.setdefault(kind, {"count": 0, "length": 0.0})
        entry["count"] += 1
        entry["length"] += length

    def _insert(self, e) -> None:
        name = e.dxf.name
        xy = _anchor(e, e.dxf.insert)
        attributes = []
        for a in e.attribs:
            try:
                value = a.plain_text()
                axy = _anchor(a, a.dxf.insert)
                self.out["entity_counts"]["ATTRIB"] += 1
                self.out["layers"][a.dxf.layer] += 1
                self._text("ATTRIB", value, axy, a.dxf.layer, a.dxf.get("height", 0.0))
                attributes.append({"tag": a.dxf.tag, "value": value.strip()})
            except Exception:  # noqa: BLE001 — one bad attribute doesn't lose the insert
                self.out["skipped"]["ATTRIB"] += 1
        self._grow(xy)
        block = self.out["blocks"].setdefault(name, {"count": 0, "external": False})
        block["count"] += 1
        definition = self.doc.blocks.get(name)
        block["external"] = bool(definition is not None and definition.block.is_xref)
        self._keep("inserts", {"name": name, "x": round(xy[0], 6), "y": round(xy[1], 6), "layer": e.dxf.layer,
                               "copies": int(e.mcount), "attributes": attributes})

    def add(self, e) -> None:
        kind = e.dxftype()
        self.out["entity_counts"][kind] += 1
        self.out["entity_total"] += 1
        layer = e.dxf.get("layer", "0")
        self.out["layers"][layer] += 1
        if kind == "TEXT" or kind == "ATTRIB":
            self._text(kind, e.plain_text(), _anchor(e, e.dxf.insert), layer, e.dxf.get("height", 0.0))
        elif kind == "MTEXT":
            at = e.dxf.insert  # MTEXT stores its position in world coordinates
            _finite(at.x, at.y)
            self._text(kind, e.plain_text(), (at.x, at.y), layer, e.dxf.get("char_height", 0.0))
        elif kind == "DIMENSION":
            item = _dimension(e)
            self._grow((item["x"], item["y"]))
            self._keep("dimensions", item)
        elif kind == "INSERT":
            self._insert(e)
        elif kind in ("LWPOLYLINE", "POLYLINE"):
            if kind == "POLYLINE" and (e.is_poly_face_mesh or e.is_polygon_mesh):
                return  # a mesh is counted by type and layer, but it isn't an outline
            corners = _polyline_corners(e)
            if not e.is_closed:  # only the file's closed flag counts: no outline is inferred from where one ends
                self._grow(*corners)
                self.out["open_polylines"] += 1
                return
            measured = _measure_closed_polyline(e, corners)
            self._grow(*corners)
            self._keep("closed_polylines", {"kind": kind, "layer": layer, "x": round(corners[0][0], 6),
                                            "y": round(corners[0][1], 6), **measured})
        elif kind == "LINE":
            s, t = e.dxf.start, e.dxf.end
            _finite(s.x, s.y, s.z, t.x, t.y, t.z)
            self._linework(kind, layer, s.distance(t))
            self._grow((s.x, s.y), (t.x, t.y))
        elif kind == "CIRCLE":
            r = e.dxf.radius
            self._linework(kind, layer, 2.0 * math.pi * r)
            self._grow(*((v.x, v.y) for v in e.vertices((0, 90, 180, 270))))
        elif kind == "ARC":
            r, a0, a1 = e.dxf.radius, e.dxf.start_angle, e.dxf.end_angle
            span = (a1 - a0) % 360.0
            self._linework(kind, layer, math.radians(span) * r)
            bounds = [a0, a1] + [q for q in (0.0, 90.0, 180.0, 270.0) if (q - a0) % 360.0 <= span]
            self._grow(*((v.x, v.y) for v in e.vertices(bounds)))

    def finish(self) -> dict:
        out = self.out
        out["text"] = "\n".join(self.strings)
        if self.box:
            out["extents"] = {"min": [round(self.box[0], 6), round(self.box[1], 6)],
                              "max": [round(self.box[2], 6), round(self.box[3], 6)]}
        out["skipped_total"] = sum(out["skipped"].values())
        for key in ("entity_counts", "layers", "totals", "skipped"):
            out[key] = dict(out[key])
        for kind in _CAPPED_KINDS:
            out["totals"].setdefault(kind, 0)
        return out


def _units(doc, is_model: bool) -> dict:
    """What the header states, and whether it applies here. A paper layout has its own scale, which
    isn't read, so $INSUNITS can't be taken to describe its coordinates."""
    code = doc.header.get("$INSUNITS", 0)
    spec = _UNITS.get(code)
    stated = {"code": code if spec else None, "stated_name": spec[0] if spec else None}
    if spec and is_model:
        return {**stated, "name": spec[0], "known": True, "meters_per_unit": spec[1]}
    return {**stated, "name": None, "known": False, "meters_per_unit": None}


def read_layouts(path: str, max_items: int) -> list:
    """Every layout as a dict of plain values. An entity that raises is skipped and counted. A file
    that can't be opened at all raises, and the pipeline reports the file as unreadable."""
    import ezdxf
    from ezdxf import recover
    file_state = {"recovered": False, "file_errors": 0}
    try:
        doc = ezdxf.readfile(path)
    except Exception:  # noqa: BLE001 — binary or damaged DXF: try the tolerant loader
        doc, auditor = recover.readfile(path)
        file_state = {"recovered": True, "file_errors": len(auditor.errors)}

    layouts = []
    for layout in doc.layouts:
        tally = _Layout(layout, _units(doc, bool(layout.is_modelspace)), file_state, doc, max_items)
        for e in layout:
            try:
                tally.add(e)
            except Exception:  # noqa: BLE001 — never fatal: the count is what reports it
                try:
                    tally.out["skipped"][e.dxftype()] += 1
                except Exception:  # noqa: BLE001
                    tally.out["skipped"]["UNKNOWN"] += 1
        layouts.append(tally.finish())
    return layouts


# ---- rendering (for the index and for the people reading it) -----------------------------------
def _num(v: float) -> str:
    text = f"{v:.4f}".rstrip("0").rstrip(".")
    return "0" if text in ("-0", "") else text


def _n(count: int, noun: str) -> str:
    plural = noun[:-1] + "ies" if noun.endswith("y") else noun + "s"
    return f"{count} {noun if count == 1 else plural}"


def _unit(layout: dict) -> str:
    return layout["units"]["name"] or "drawing units"


def _measure_text(layout: dict, value: float, *, square: bool = False, angle: bool = False) -> str:
    if angle:
        return f"{_num(value)} degrees"
    return f"{_num(value)} {'square ' if square else ''}{_unit(layout)}"


def units_statement(layout: dict) -> str:
    units = layout["units"]
    if units["known"]:
        return f"Units: {units['name']} ($INSUNITS {units['code']})."
    if units["stated_name"]:
        return (f"Units unknown for this layout: $INSUNITS states {units['stated_name']}, "
                "but a paper layout's scale isn't read.")
    return "Units unknown: $INSUNITS is not set to a defined unit."


def _dimension_line(layout: dict, d: dict) -> str:
    line = (f"Dimension {_measure_text(layout, d['measured'], angle=d['angle'])}, {d['type']}, on layer "
            f"\"{d['layer']}\" at ({_num(d['x'])}, {_num(d['y'])}).")
    if d["override"]:
        line += f" Text in the file: \"{d['override']}\"."
    if d["text_hidden"]:
        line += " The file hides this dimension's text."
    if d["dimlfac"]:
        line += f" Its style scales the shown value by {_num(d['dimlfac'])} (DIMLFAC)."
    return line


def _insert_line(i: dict) -> str:
    line = f"Block \"{i['name']}\" on layer \"{i['layer']}\" at ({_num(i['x'])}, {_num(i['y'])})."
    if i["copies"] > 1:
        line += f" Arrayed as {i['copies']} copies."
    if i["attributes"]:
        line += " Attributes: " + "; ".join(f"{a['tag']} = {a['value']}" for a in i["attributes"]) + "."
    return line


def _polyline_line(layout: dict, p: dict) -> str:
    area = (f"area {_measure_text(layout, p['area'], square=True)}" if p["area"] is not None
            else "area not computed because its vertices aren't in one plane")
    return (f"Closed {p['kind']} on layer \"{p['layer']}\" starting at ({_num(p['x'])}, {_num(p['y'])}): {area}, "
            f"perimeter {_measure_text(layout, p['perimeter'])}, {p['vertices']} vertices.")


def _linework_line(layout: dict, layer: str, row: dict) -> str:
    parts = [f"{row[k]['count']} {k} (total length {_measure_text(layout, row[k]['length'])})"
             for k in ("LINE", "ARC", "CIRCLE") if k in row]
    return f"Layer \"{layer}\": " + ", ".join(parts) + "."


def _text_line(t: dict) -> str:
    flat = " ".join(t["text"].split())
    return (f"{flat} [{t['kind']} on layer \"{t['layer']}\" at ({_num(t['x'])}, {_num(t['y'])}), "
            f"height {_num(t['height'])}]")


def review_reasons(layout: dict) -> list:
    """What a person should look at. Each of these sets requires_human_review on the job."""
    reasons = []
    totals = layout["totals"]
    if layout["recovered"]:
        reasons.append("the file was damaged and read by the tolerant loader, so some of it may be missing")
    if not layout["units"]["known"] and (totals["dimensions"] or totals["closed_polylines"]):
        reasons.append("units are unknown, so its measurements have no stated unit")
    if layout["skipped_total"]:
        reasons.append(f"{_n(layout['skipped_total'], 'entity')} raised errors and were skipped")
    for kind, cap in sorted(layout["capped"].items()):
        reasons.append(f"only the first {cap['kept']} of {cap['total']} {kind.replace('_', ' ')} were kept")
    replaced = sum(1 for d in layout["dimensions"] if d["replaces_measurement"])
    if replaced:
        reasons.append(f"{_n(replaced, 'dimension')} show text that replaces the measured value")
    external = sorted(n for n, b in layout["blocks"].items() if b["external"])
    if external:
        reasons.append(f"{_n(len(external), 'block')} point to external references, which aren't loaded")
    return reasons


def overview_lines(layout: dict) -> list:
    totals = layout["totals"]
    lines = [units_statement(layout)]
    box = layout["extents"]
    if box:
        lines.append(f"Extents from entity points: x {_num(box['min'][0])} to {_num(box['max'][0])}, "
                     f"y {_num(box['min'][1])} to {_num(box['max'][1])}.")
    counts = sorted(layout["entity_counts"].items(), key=lambda kv: (-kv[1], kv[0]))
    lines.append(f"{_n(layout['entity_total'], 'entity')}. By type: " + ", ".join(f"{k} {v}" for k, v in counts) + ".")
    lines.append(f"Read: {_n(totals['dimensions'], 'dimension')}, {_n(totals['inserts'], 'block insert')}, "
                 f"{_n(totals['closed_polylines'], 'closed polyline')}, {_n(layout['open_polylines'], 'open polyline')} "
                 f"with no area computed, {_n(totals['texts'], 'text item')}.")
    reasons = review_reasons(layout)
    if reasons:
        lines.append("To check: " + "; ".join(reasons) + ".")
    lines.append("This describes entities in the file. Nothing here says what the geometry represents.")
    layers = sorted(layout["layers"].items(), key=lambda kv: (-kv[1], kv[0]))
    lines += [f"Layer \"{name}\" has {_n(n, 'entity')}." for name, n in layers[:layout["max_items"]]]
    if len(layers) > layout["max_items"]:
        lines.append(f"{len(layers) - layout['max_items']} more layers aren't listed here.")
    return lines


def geometry_sections(layout: dict) -> list:
    """[(section name, sentence for every chunk's header, lines)], in reading order."""
    linework = sorted(layout["linework"].items())
    blocks = sorted(layout["blocks"].items(), key=lambda kv: (-kv[1]["count"], kv[0]))
    block_lines = [f"Block \"{name}\" is inserted {_n(b['count'], 'time')}."
                   + (" It is an external reference, which isn't loaded." if b["external"] else "")
                   for name, b in blocks]
    computed = f"{GEOMETRY_NOTE}."
    return [s for s in (
        ("overview", "", overview_lines(layout)),
        ("dimensions", f"Measured values: {computed}", [_dimension_line(layout, d) for d in layout["dimensions"]]),
        ("blocks", "", block_lines + [_insert_line(i) for i in layout["inserts"]]),
        ("closed polylines", f"Areas and perimeters: {computed}", [_polyline_line(layout, p) for p in layout["closed_polylines"]]),
        ("lines, arcs, and circles", f"Lengths: {computed}", [_linework_line(layout, k, v) for k, v in linework]),
    ) if s[2]]


def _pack(header: str, lines: list) -> list:
    """Whole lines into chunks that each start with the header, so every one keeps its context."""
    packed, current, size = [], [], len(header)
    for line in lines:
        if current and size + len(line) + 1 > _CHUNK_BUDGET:
            packed.append("\n".join([header, *current]))
            current, size = [], len(header)
        current.append(line)
        size += len(line) + 1
    if current:
        packed.append("\n".join([header, *current]))
    return packed


def layout_chunks(layout: dict, *, source: str, doc_type: str, ingest_run: str, provenance: dict) -> list:
    """Text and geometry chunks for one layout. Text stays `dxf_text`. Anything derived is
    `dxf_geometry`, and its payload says the value came from geometry through method `vector`."""
    from training.rag.ingestion import chunk_document
    name = layout["layout"]
    kept = [_text_line(t) for t in layout["texts"]] + layout["more_text"]
    chunks: list = []

    def add(text: str, extra: dict) -> None:
        chunks.extend(chunk_document(text, source=source, doc_type=doc_type, ingest_run=ingest_run,
                                     start_index=len(chunks), extra_provenance={**provenance, **extra}))

    for block in _pack(f"DXF layout \"{name}\", text.", kept):
        add(block, {"content_kind": "dxf_text", "dxf_section": "text"})
    for section, sentence, lines in geometry_sections(layout):
        header = " ".join(s for s in (f"DXF layout \"{name}\", {section}.", units_statement(layout), sentence) if s)
        for block in _pack(header, lines):
            add(block, {"content_kind": "dxf_geometry", "dxf_section": section, "value_method": "vector",
                        "value_note": GEOMETRY_NOTE})
    return chunks


def compact_summary(layout: dict) -> dict:
    """The small version, for the sheet row and the job result. Full lists stay out of the job record."""
    def top(items):
        return sorted(items, key=lambda kv: (-kv[1], kv[0]))[:_SUMMARY_NAMES]
    lines = {k: {"count": 0, "length": 0.0} for k in ("LINE", "ARC", "CIRCLE")}
    for row in layout["linework"].values():
        for k, v in row.items():
            lines[k]["count"] += v["count"]
            lines[k]["length"] += v["length"]
    totals = layout["totals"]
    return {
        "layout": layout["layout"], "units": layout["units"]["name"], "units_known": layout["units"]["known"],
        "units_note": units_statement(layout), "extents": layout["extents"], "entities": layout["entity_total"],
        "entity_counts": dict(top(layout["entity_counts"].items())),
        "layers_total": len(layout["layers"]), "layers": dict(top(layout["layers"].items())),
        "blocks_total": len(layout["blocks"]),
        "blocks": dict(top((n, b["count"]) for n, b in layout["blocks"].items())),
        "dimensions": totals["dimensions"], "inserts": totals["inserts"], "text_items": totals["texts"],
        "closed_polylines": totals["closed_polylines"], "open_polylines": layout["open_polylines"],
        "linework": {k: {"count": v["count"], "length": round(v["length"], 6)} for k, v in lines.items()},
        "capped": layout["capped"], "skipped": layout["skipped"], "skipped_total": layout["skipped_total"],
        "recovered": layout["recovered"], "review": review_reasons(layout),
    }


# ---- provenanced values ------------------------------------------------------------------------
def structured_values(layout: dict, sheet: str, page: int, filename: str) -> tuple[list, list]:
    """(spaces, callouts) from real entities. A dimension is a Callout. A closed polyline with an area
    is a Space, named for what it is, since nothing in the file says it's anything more. `area_sqft`
    is set only where the file states a unit to convert from."""
    from schemas.common import ExtractionMethod, Provenance, ProvenancedValue
    from schemas.document import BoundingBox, Callout, CalloutKind, Space

    def pv(value, note: str) -> ProvenancedValue:
        return ProvenancedValue(value=value, provenance=Provenance(
            source_sheet=sheet, source_page=page, source_filename=filename, source_scope="session",
            method=ExtractionMethod.vector, confidence=_GEOMETRY_CONFIDENCE, note=note))

    callouts = []
    for d in layout["dimensions"]:
        value = _measure_text(layout, d["measured"], angle=d["angle"])
        if not layout["units"]["known"] and not d["angle"]:
            value += " (units unknown)"
        note = f"{GEOMETRY_NOTE}: {d['type']} DIMENSION on layer {d['layer']}."
        if d["override"]:
            value += f"; text in the file: {d['override']}"
            note += " The text is as written in the file."
        if d["dimlfac"]:
            note += f" Its style scales the shown value by {_num(d['dimlfac'])} (DIMLFAC)."
        # Drawing coordinates, not PDF user space: the box is a point in this layout.
        callouts.append(Callout(kind=CalloutKind.dimension, value=pv(value, note),
                                location_on_sheet=BoundingBox(x=d["x"], y=d["y"], width=0.0, height=0.0, page=page)))

    spaces = []
    meters = layout["units"]["meters_per_unit"]
    for p in layout["closed_polylines"]:
        if not p["area"]:
            continue  # no area, or a degenerate outline with zero: nothing to report as an area
        where = f"{p['kind']} on layer {p['layer']} starting at ({_num(p['x'])}, {_num(p['y'])})"
        measures = (f"area {_measure_text(layout, p['area'], square=True)}, "
                    f"perimeter {_measure_text(layout, p['perimeter'])}")
        if not layout["units"]["known"]:
            measures += " (units unknown)"
        area_sqft = None
        if meters and math.isfinite(p["area"] * (meters / _FOOT_M) ** 2):
            area_sqft = pv(round(p["area"] * (meters / _FOOT_M) ** 2, 6),
                           f"{GEOMETRY_NOTE}: {where}, converted from {layout['units']['name']} stated by $INSUNITS.")
        spaces.append(Space(
            name=pv(f"Closed polyline on layer {p['layer']}",
                    f"Named from the entity and its layer. The file doesn't say what this outline is: {where}."),
            area_sqft=area_sqft,
            dimensions=pv(measures, f"{GEOMETRY_NOTE}: {where}.")))
    return spaces, callouts
