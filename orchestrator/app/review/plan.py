"""Plan review: read a drawing set, flag what might be wrong, and mark exactly where.

This is the highest-liability thing the system does, so it's built to say little and be right:
- Rules do most of the finding. Counts that don't add up, a stair that breaks a limit written on the same sheet, two
  notes giving one element different heights, a height outside the usual range, a superseded code named. Each points
  at the words it read.
- The vision model reads each sheet as well. What it raises is kept only when the words it quotes are on the sheet
  and a second, separate look at just those words agrees. Anything that names a code it can't show is dropped.
- The firm's own records are quoted beside a finding when they bear on it, word for word, for comparison only.
- Nothing is a ruling. It's a list for a person to check, and it doesn't check against building codes.
"""
from __future__ import annotations

import base64
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

import fitz

# ── reading notes off a sheet ────────────────────────────────────────────────
_NUMBERED = re.compile(r"^\d{1,3}\.\s")
_SHEET_ID = re.compile(r"^[A-Z]{1,3}[-. ]?\d{1,3}(?:\.\d{1,2})?[A-Z]?$")
_NUMBER_ONLY = re.compile(r"^\d{1,3}\.$")
MIN_WORDS_FOR_TEXT = 5  # fewer, and the sheet is a scan whose text comes from the upload's OCR, when there is some


@dataclass
class Note:
    page: int               # index into the review's pages
    text: str
    rect: fitz.Rect         # page coordinates, as text and annotations use them
    placed: bool = True     # False when only the sheet is known (a scan's OCR text)


def _norm(text: str) -> str:
    text = text.upper().replace("“", '"').replace("”", '"').replace("’", "'").replace("''", '"')
    return re.sub(r"\s+", " ", text).strip()


def page_notes(page: fitz.Page, index: int) -> list[Note]:
    """Each note as one piece of text: a numbered note keeps the lines that wrap under it."""
    lines = []
    for block in page.get_text("dict")["blocks"]:
        if block.get("type") != 0:
            continue
        for line in block["lines"]:
            text = "".join(s["text"] for s in line["spans"]).strip()
            if text:
                rect = fitz.Rect(line["bbox"])
                lines.append((rect, rect * page.rotation_matrix, text))  # grouped as a reader sees the sheet
    lines.sort(key=lambda l: (round(l[1].y0, 1), l[1].x0))
    lines = _numbers_joined(lines)
    notes: list[list] = []  # [first shown rect, last shown rect, [page rects], [texts], numbered]
    for rect, shown, text in lines:
        height = max(shown.height, 1.0)
        joined = None
        if not _NUMBERED.match(text):
            for n in reversed(notes[-40:]):
                gap = shown.y0 - n[1].y1
                # only a numbered note wraps onto the lines under it; a stack of labels stays a stack
                if n[4] and len(n[3]) < 8 and -0.2 * height <= gap <= 0.9 * height and n[0].x0 - 2 <= shown.x0 <= n[0].x0 + 4 * height:
                    joined = n
                    break
        if joined:
            joined[1] = shown
            joined[2].append(rect)
            joined[3].append(text)
        else:
            notes.append([shown, shown, [rect], [text], bool(_NUMBERED.match(text))])
    out = []
    for _, _, rects, texts, _ in notes:
        union = fitz.Rect(rects[0])
        for r in rects[1:]:
            union |= r
        out.append(Note(index, " ".join(texts), union))
    return out


def _numbers_joined(lines: list) -> list:
    """A note's number is often its own piece of text beside the note. Put it back in front."""
    out, used = [], set()
    for i, (rect, shown, text) in enumerate(lines):
        if i in used:
            continue
        if _NUMBER_ONLY.match(text):
            h = max(shown.height, 1.0)
            j = next((j for j in range(i + 1, min(i + 12, len(lines))) if j not in used
                      and abs(lines[j][1].y0 - shown.y0) < 0.5 * h and 0 <= lines[j][1].x0 - shown.x1 < 4 * h), None)
            if j is not None:
                used.add(j)
                out.append((rect | lines[j][0], shown | lines[j][1], f"{text} {lines[j][2]}"))
                continue
        out.append((rect, shown, text))
    return out


def text_notes(text: str, index: int, page_rect: fitz.Rect) -> list[Note]:
    """A scan's OCR text, one note per line. Only the sheet is known, not the spot."""
    return [Note(index, line.strip(), fitz.Rect(page_rect), placed=False) for line in text.splitlines() if len(line.strip()) > 3]


def sheet_id(page: fitz.Page) -> tuple[Optional[str], Optional[fitz.Rect]]:
    """The sheet's number: the largest text on it shaped like one."""
    best = None
    for block in page.get_text("dict")["blocks"]:
        for line in block.get("lines", []):
            for span in line["spans"]:
                token = span["text"].strip().upper()
                if _SHEET_ID.match(token) and (best is None or span["size"] > best[0]):
                    best = (span["size"], token.replace(" ", ""), fitz.Rect(span["bbox"]))
    return (best[1], best[2]) if best else (None, None)


def _sid(token: str) -> str:
    return re.sub(r"[-.\s]", "", token.upper())


# ── measures ─────────────────────────────────────────────────────────────────
_NUM = r"\d+(?:\.\d+)?(?:\s+\d+/\d+)?"


def _value(text: str) -> float:
    parts = text.split()
    whole = float(parts[0])
    if len(parts) > 1:
        a, b = parts[1].split("/")
        whole += float(a) / float(b)
    return whole


_HEIGHT = re.compile(
    rf"(?:(?P<pre>\bAT|@|HEIGHT(?:\s+OF)?|MIN(?:IMUM|\.)?)\s*)?"
    rf"(?:(?P<lo>{_NUM})\s*(?:-|TO|–)\s*(?P<hi>{_NUM})\s*\"|(?P<ft>\d+)\s*'\s*-?\s*(?:(?P<inch>{_NUM})\s*\")?|(?P<in>{_NUM})\s*\")"
    rf"(?P<post>\s*(?:MIN(?:IMUM|\.)?\s*)?(?:HIGH|HT\b|HEIGHT|ABOVE|A\.?F\.?F))?", re.I)


def heights(text: str) -> list[tuple[float, float]]:
    """Heights the note gives, in inches, as (low, high). Only a value said to be a height counts, so a 4" sphere doesn't."""
    out = []
    for m in _HEIGHT.finditer(text):
        if not (m.group("pre") or m.group("post")):
            continue
        if m.group("lo"):
            out.append((_value(m.group("lo")), _value(m.group("hi"))))
        elif m.group("ft"):
            v = float(m.group("ft")) * 12 + (_value(m.group("inch")) if m.group("inch") else 0.0)
            out.append((v, v))
        else:
            v = _value(m.group("in"))
            out.append((v, v))
    return out


def _say(v: tuple) -> str:
    def one(x):
        return f"{int(x // 12)}'-0\"" if x >= 24 and x % 12 == 0 else f'{x:g}"'
    return one(v[0]) if v[0] == v[1] else f"{one(v[0])} to {one(v[1])}"


ELEMENTS = {
    "guardrail": (re.compile(r"\bGUARD\s*RAIL", re.I), (36.0, 48.0), "about 42\""),
    "handrail": (re.compile(r"\bHAND\s*RAIL", re.I), (30.0, 42.0), "usually 34\" to 38\""),
    "pool fence": (re.compile(r"\bPOOL\b.*\bFENCE|\bFENCE\b.*\bPOOL\b", re.I), (48.0, 120.0), "at least 4'-0\", often 5'-0\""),
}

# ── findings ─────────────────────────────────────────────────────────────────


@dataclass
class Finding:
    page: int
    notes: list           # the note(s) it's about; the first is where it's marked
    issue: str
    basis: str            # "rule" or "vision, confirmed on a second look"
    element: Optional[str] = None
    records: list = field(default_factory=list)
    also: list = field(default_factory=list)  # other sources that raised the same thing

    @property
    def rect(self) -> fitz.Rect:
        return self.notes[0].rect

    @property
    def placed(self) -> bool:
        return self.notes[0].placed


_STAIR = re.compile(r"(?P<r>\d+)\s*RISERS?\b.*?(?P<t>\d+)\s*TREADS?\b(?:.*?\b(?P<l>\d+|ONE|TWO|THREE|FOUR|NO)\s+LANDINGS?\b)?", re.I)
_WORDS = {"NO": 0, "ONE": 1, "TWO": 2, "THREE": 3, "FOUR": 4}
_RISE = re.compile(rf"(?:RISERS?\s*(?:AT|@)\s*(?:\+/-|±)?\s*(?P<a>{_NUM})\s*\"|(?P<b>{_NUM})\s*\"\s*RISE\b)", re.I)
_TREAD = re.compile(rf"(?:TREADS?\s*(?:AT|@)\s*(?P<a>{_NUM})\s*\"|(?P<b>{_NUM})\s*\"\s*TREAD\b)", re.I)
_MAX_RISE = re.compile(rf"(?:NOT\s+(?:TO\s+)?EXCEED|MAX(?:IMUM|\.)?)\s*(?P<v>{_NUM})\s*\"\s*(?:RISE|RISER)", re.I)
_MIN_TREAD = re.compile(rf"(?P<v>{_NUM})\s*\"\s*MIN(?:IMUM|\.)?\s*TREAD|MIN(?:IMUM|\.)?\s*TREAD\s*(?:OF\s*)?(?P<w>{_NUM})\s*\"", re.I)
_SUPERSEDED = [
    (re.compile(r"\bU\.?\s?B\.?\s?C\b|UNIFORM BUILDING CODE", re.I),
     "It names the Uniform Building Code, which the International Building Code replaced in 2000 (and the CBC in "
     "California). Check that the citation is current."),
    (re.compile(r"\bI\s?\.\s?C\s?\.\s?B\s?\.\s?O\b|\bICBO\b", re.I),
     "It names ICBO, which merged into the International Code Council in 2003. Check that the evaluation report it "
     "points to is still current."),
]
_REFS = [re.compile(p, re.I) for p in (
    r"\b(?:SEE|ON|REFER TO)\s+SHEET\s+(?P<s>[A-Z]{1,3}[-.]?\d{1,3}(?:\.\d{1,2})?)\b",
    r"\bDETAIL\s*#?\s*\d+\s*(?:ON|/)\s*(?:SHEET\s+)?(?P<s>[A-Z]{1,3}[-.]?\d{1,3}(?:\.\d{1,2})?)\b",
    r"\b\d{1,2}\s*/\s*(?P<s>[A-Z]{1,2}-?\d{2,3}(?:\.\d{1,2})?)\b",
)]


def _stair(note: Note) -> Optional[str]:
    m = _STAIR.search(note.text)
    if not m:
        return None
    risers, treads = int(m.group("r")), int(m.group("t"))
    landings = _WORDS.get((m.group("l") or "NO").upper(), None)
    if landings is None:
        landings = int(m.group("l"))
    expected = risers - (landings + 1)
    if treads in (expected, expected + landings) or risers <= 1:
        return None
    flights = f"{landings + 1} flights" if landings else "one flight"
    return (f"The counts don't add up: {risers} risers in {flights} gives {expected} treads, and the note says {treads}.")


def _first(m) -> Optional[float]:
    if not m:
        return None
    v = next((g for g in m.groupdict().values() if g), None)
    return _value(v) if v else None


def rule_findings(pages: list[list[Note]], ids: dict, rects: Optional[dict] = None) -> tuple[list[Finding], list[str]]:
    """Every rule, over every sheet. Returns the findings and what couldn't be checked."""
    found: list[Finding] = []
    limits: list[str] = []
    for notes in pages:
        stair_notes = [n for n in notes if re.search(r"\bSTAIR", n.text, re.I)]
        caps = [(n, _first(_MAX_RISE.search(n.text)), _first(_MIN_TREAD.search(n.text))) for n in notes]
        caps = [c for c in caps if c[1] is not None or c[2] is not None]
        for note in notes:
            issues = []
            stair = _stair(note) if note in stair_notes else None
            if stair:
                issues.append(stair)
            rise, tread = (_first(_RISE.search(note.text)), _first(_TREAD.search(note.text))) if note in stair_notes else (None, None)
            second = None
            for cap, max_rise, min_tread in caps:
                if cap is note:
                    continue
                scope = re.search(r"\b(EXTERIOR|INTERIOR)\b", cap.text, re.I)
                if scope and not re.search(rf"\b{scope.group(1)[:3]}", note.text, re.I):
                    continue
                broken = []
                if rise is not None and max_rise is not None and rise > max_rise:
                    broken.append(f'a {rise:g}" rise, over the {max_rise:g}" limit')
                if tread is not None and min_tread is not None and tread < min_tread:
                    broken.append(f'a {tread:g}" tread, under the {min_tread:g}" minimum')
                if broken:
                    issues.append(f"It gives {' and '.join(broken)} that another note on this sheet sets.")
                    second = cap
                    break
            if rise is not None and not 4.0 <= rise <= 8.25 and not second:
                issues.append(f'A {rise:g}" riser is outside the usual range (about 4" to 7 3/4").')
            if tread is not None and not 9.0 <= tread <= 18.0 and not second:
                issues.append(f'A {tread:g}" tread is outside the usual range (about 10" to 14").')
            element = None
            for name, (pattern, (low, high), usual) in ELEMENTS.items():
                if pattern.search(note.text):
                    element = name
                    hs = heights(note.text)
                    if hs and (hs[0][0] < low or hs[0][1] > high):
                        issues.append(f"{_say(hs[0])} is outside the usual range for a {name} ({usual}).")
                    break
            for pattern, why in _SUPERSEDED:
                if pattern.search(note.text):
                    issues.append(why)
            if issues:
                found.append(Finding(note.page, [note] + ([second] if second else []), " ".join(issues), "rule", element))
    found += _conflicts(pages)
    more, missing = _references(pages, ids)
    found += more
    limits += missing
    found += _duplicate_sheets(ids, rects or {})
    return _merged(found), limits


def _merged(found: list[Finding]) -> list[Finding]:
    """Two rules about the same note are one finding, so it's boxed once."""
    out: dict = {}
    for f in found:
        key = (f.page, id(f.notes[0]))
        if key not in out:
            out[key] = f
            continue
        kept = out[key]
        kept.issue = f"{kept.issue} {f.issue}"
        kept.notes += [n for n in f.notes[1:] if n not in kept.notes]
        kept.element = kept.element or f.element
    return list(out.values())


def _conflicts(pages: list[list[Note]]) -> list[Finding]:
    """Notes anywhere in the set that give one element different heights."""
    out = []
    for name, (pattern, _, _) in ELEMENTS.items():
        said = [(n, heights(n.text)[0]) for notes in pages for n in notes if pattern.search(n.text) and heights(n.text)]
        groups: list[list] = []
        for note, v in said:
            g = next((g for g in groups if not (v[1] < g[0][1][0] or v[0] > g[0][1][1])), None)
            (g.append((note, v)) if g else groups.append([(note, v)]))
        if len(groups) < 2:
            continue
        groups.sort(key=len, reverse=True)
        main_note, main_v = groups[0][0]
        for g in groups[1:]:
            for note, v in g:
                out.append(Finding(note.page, [note, main_note],
                                   f"This gives the {name} as {_say(v)}, and another note gives {_say(main_v)}. Check which is right.",
                                   "rule", name))
    return out


def _references(pages: list[list[Note]], ids: dict) -> tuple[list[Finding], list[str]]:
    present = {_sid(s) for s in ids.values() if s}
    index = set()
    for i, notes in enumerate(pages):
        if any(re.search(r"\b(SHEET|DRAWING)\s+(INDEX|LIST)\b|\bINDEX OF (SHEETS|DRAWINGS)\b", n.text, re.I) for n in notes):
            for n in notes:
                for token in re.findall(r"\b[A-Z]{1,3}[-.]?\d{1,3}(?:\.\d{1,2})?\b", n.text.upper()):
                    if _SHEET_ID.match(token):
                        index.add(_sid(token))
    found, elsewhere = [], set()
    for notes in pages:
        for note in notes:
            for pattern in _REFS:
                for m in pattern.finditer(note.text):
                    ref = _sid(m.group("s"))
                    if ref in present:
                        continue
                    if index and ref not in index:
                        found.append(Finding(note.page, [note], f"It refers to sheet {m.group('s').upper()}, which isn't in this "
                                                                "set or in its sheet index.", "rule"))
                    else:
                        elsewhere.add(m.group("s").upper())
    limits = [f"Notes refer to sheets that aren't in this upload, so those references weren't checked: "
              f"{', '.join(sorted(elsewhere))}."] if elsewhere else []
    return found, limits


def _duplicate_sheets(ids: dict, rects: dict) -> list[Finding]:
    seen, out = {}, []
    for i in sorted(ids):
        sid, rect = ids[i], rects.get(i)
        if not sid:
            continue
        if _sid(sid) in seen and rect is not None:
            out.append(Finding(i, [Note(i, sid, rect)], f"Sheet number {sid} is also used on an earlier page.", "rule"))
        seen.setdefault(_sid(sid), i)
    return out


# ── the vision read ──────────────────────────────────────────────────────────
_ASK_SHEET = """You are checking one sheet of an architectural drawing set for possible errors a reviewer should look at. You assist; you never certify.
Report only a problem you can point at on this sheet: two notes or dimensions that contradict each other, a note that refers to something not shown, a label left blank, or an obvious typo in a dimension or note.
For each problem give the exact words from the sheet in "quote", copied character for character from the sheet's text below; if it conflicts with another note, put that note's exact words in "second_quote".
Do not report general advice, things that merely should be checked, or code requirements. Do not cite any code.
Return ONLY JSON: {"problems":[{"quote":"...","second_quote":null,"problem":"one sentence"}]}. If you find nothing, return {"problems":[]}. Finding nothing is a good answer.

The sheet's text:
"""
_ASK_CONFIRM = """These are notes cropped from one architectural drawing sheet. Someone claims there is a problem with them:
"{claim}"
Using only what these notes say, is the claim correct? If you're not sure, or it depends on things not shown, answer false.
Return ONLY JSON: {{"correct": true or false, "why": "one sentence"}}"""
_CODE_NAMED = re.compile(r"\b(?:IBC|CBC|CRC|IRC|UBC|ADA|NFPA|ASCE|TITLE\s*24|SECTION\s*\d|§)", re.I)


def _png(page: fitz.Page, long_edge: int, clip: Optional[fitz.Rect] = None) -> bytes:
    """A render of the sheet as it's shown. A crop is given in page coordinates, and rendering wants it as shown."""
    if clip is not None:
        clip = fitz.Rect(clip * page.rotation_matrix)
        clip.normalize()
    area = clip or page.rect
    zoom = min(6.0, long_edge / max(area.width, area.height, 1.0))
    return page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), clip=clip, alpha=False).tobytes("png")


def _image(png: bytes) -> dict:
    return {"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(png).decode()}}


def _json(text: str) -> dict:
    text = re.sub(r"^```(?:json)?|```$", "", (text or "").strip(), flags=re.M).strip()
    start, end = text.find("{"), text.rfind("}")
    return json.loads(text[start:end + 1]) if start >= 0 and end > start else {}


def locate(quote: str, notes: list[Note]) -> Optional[Note]:
    """The note a quote is from: it has to be on the sheet, nearly word for word."""
    q = _norm(quote or "").strip(" .\"")
    if len(q) < 8:
        return None
    words = set(re.findall(r"[A-Z0-9/\"'.-]+", q))
    best, score = None, 0.0
    for n in notes:
        t = _norm(n.text)
        if q in t or (len(t) >= 15 and t in q):
            return n
        have = set(re.findall(r"[A-Z0-9/\"'.-]+", t))
        s = len(words & have) / max(len(words), 1)
        if s > score:
            best, score = n, s
    return best if score >= 0.9 and len(words) >= 4 else None


def vision_findings(page: fitz.Page, notes: list[Note], ask: Callable[[list, int], str]) -> tuple[list[Finding], dict]:
    """What the vision model raises on a sheet, kept only when it's on the sheet and a second look agrees."""
    tally = {"raised": 0, "not_on_sheet": 0, "named_a_code": 0, "not_confirmed": 0}
    sheet_text = "\n".join(n.text for n in notes)[:14000]
    raised = _json(ask([{"type": "text", "text": _ASK_SHEET + sheet_text}, _image(_png(page, 2000))], 1500)).get("problems") or []
    kept = []
    for p in raised[:12]:
        if not isinstance(p, dict) or not str(p.get("problem") or "").strip():
            continue
        tally["raised"] += 1
        claim = str(p["problem"]).strip()
        first, second = locate(str(p.get("quote") or ""), notes), None
        if p.get("second_quote"):
            second = locate(str(p["second_quote"]), notes)
            if second is None:
                first = None
        if first is None:
            tally["not_on_sheet"] += 1
            continue
        quoted = first.text + " " + (second.text if second else "")
        if any(m.group(0).upper() not in quoted.upper() for m in _CODE_NAMED.finditer(claim)):
            tally["named_a_code"] += 1
            continue
        crops = [_image(_png(page, 1400, fitz.Rect(n.rect) + (-18, -18, 18, 18))) for n in ([first, second] if second and second is not first else [first])]
        verdict = _json(ask([{"type": "text", "text": _ASK_CONFIRM.format(claim=claim.replace('"', "'"))}] + crops, 300))
        if verdict.get("correct") is not True:
            tally["not_confirmed"] += 1
            continue
        kept.append(Finding(first.page, [first] + ([second] if second and second is not first else []), claim,
                            "vision, confirmed on a second look"))
    return kept, tally


# ── the firm's records, for comparison ───────────────────────────────────────
def records_for(finding: Finding, retriever, exclude: set) -> list[dict]:
    """A line from the firm's own documents about the same element, word for word, for comparison. Never a requirement."""
    if retriever is None or not finding.element:
        return []
    pattern = ELEMENTS[finding.element][0]
    try:
        passages = retriever.search(f"{finding.element} height", k=8)
    except Exception:  # noqa: BLE001 — a comparison is optional
        return []
    for p in passages:
        prov = p.value.provenance
        if (prov.source_scope or "curated") != "curated" or (prov.source_filename or "") in exclude:
            continue
        for line in re.split(r"(?<=[.;])\s+|\n", str(p.value.value)):
            if pattern.search(line) and heights(line):
                return [{"filename": prov.source_filename, "page": prov.source_page, "quote": line.strip()[:300]}]
    return []


# ── the review ───────────────────────────────────────────────────────────────
@dataclass
class Sheet:
    file: str
    path: Path
    page: int              # 0-based in its file
    ocr_text: str = ""     # from the upload's read, for a scan


def review(sheets: list[Sheet], *, ask: Optional[Callable[[list, int], str]] = None, retriever=None,
           progress: Callable[[str], None] = lambda note: None) -> dict:
    """Run every rule and the vision read over the sheets. Returns findings with their places, and the limits."""
    docs: dict = {}
    pages, ids, rects, kinds, limits = [], {}, {}, [], []
    tally = {"raised": 0, "not_on_sheet": 0, "named_a_code": 0, "not_confirmed": 0}
    for i, s in enumerate(sheets):
        doc = docs.setdefault(s.path, fitz.open(s.path))
        page = doc[s.page]
        words = len(page.get_text("words"))
        if words >= MIN_WORDS_FOR_TEXT or not s.ocr_text.strip():
            pages.append(page_notes(page, i))
            kinds.append("text")
            ids[i], rects[i] = sheet_id(page)
        else:
            pages.append(text_notes(s.ocr_text, i, page.rect))
            kinds.append("scan")
            found = re.search(r"\b([A-Z]{1,3}[-.]?\d{1,3}(?:\.\d{1,2})?)\s*$", s.ocr_text.strip())
            ids[i] = found.group(1) if found else None
    findings, missing = rule_findings(pages, ids, rects)
    limits += missing
    if ask is not None:
        for i, s in enumerate(sheets):
            progress(f"Reading sheet {i + 1} of {len(sheets)}")
            try:
                seen, t = vision_findings(docs[s.path][s.page], pages[i], ask)
            except Exception as e:  # noqa: BLE001 — the rules' findings stand without it
                limits.append(f"The vision read of {s.file} page {s.page + 1} failed ({type(e).__name__}), so only the rules ran there.")
                continue
            for k in tally:
                tally[k] += t[k]
            for f in seen:
                same = next((g for g in findings if g.page == f.page and g.rect.intersects(f.rect)), None)
                (same.also.append("the vision read raised it too") if same else findings.append(f))
    else:
        limits.append("The vision model wasn't available, so only the rules ran.")
    scans = [sheets[i] for i, k in enumerate(kinds) if k == "scan"]
    if scans:
        if ask is None:
            limits.append(f"{len(scans)} sheet(s) are scans. The rules ran on their OCR text, so findings there are marked on "
                          "the sheet but not at a spot, and the vision read didn't run on them.")
        else:
            limits.append(f"{len(scans)} sheet(s) are scans. Rules and vision ran on their OCR text and rendered sheet; "
                          "findings there are marked on the sheet but not at a precise spot.")
    exclude = {s.file for s in sheets}
    for f in findings:
        f.records = records_for(f, retriever, exclude)
    for d in docs.values():
        d.close()
    findings.sort(key=lambda f: (f.page, f.rect.y0, f.rect.x0))
    return {"findings": findings, "limits": limits, "ids": {i: ids.get(i) for i in range(len(sheets))}, "kinds": kinds,
            "vision": tally}


# ── the annotated plan ───────────────────────────────────────────────────────
RED = (0.82, 0.1, 0.1)
STAMP = "PLAN REVIEW DRAFT: possible issues for a person to check. Not a ruling."


def _shown_to_page(page: fitz.Page, rect: fitz.Rect) -> fitz.Rect:
    r = rect * page.derotation_matrix
    r.normalize()
    return r


def _label(page: fitz.Page, text: str, near: fitz.Rect, size: float, fill=None) -> None:
    """Text beside a box, as the sheet is shown: in the margin to its left, else above it. No fill, so it hides nothing."""
    shown = near * page.rotation_matrix
    shown.normalize()
    w, h = fitz.get_text_length(text, fontname="helv", fontsize=size) + size, size * 1.5
    bounds = page.rect  # already the sheet as shown
    box = fitz.Rect(shown.x0 - w - 3, shown.y0, shown.x0 - 3, shown.y0 + h)
    if box.x0 < bounds.x0:
        box = fitz.Rect(shown.x0, shown.y0 - h - 2, shown.x0 + w, shown.y0 - 2)
        if box.y0 < bounds.y0:
            box = fitz.Rect(shown.x0, shown.y1 + 2, shown.x0 + w, shown.y1 + h + 2)
    a = page.add_freetext_annot(_shown_to_page(page, box), text, fontsize=size, text_color=RED, fill_color=fill,
                                rotate=page.rotation, align=0)
    a.set_border(width=0)
    a.update()


def _write(doc: fitz.Document, lines: list[tuple[str, float, bool]], at: int) -> int:
    """Wrapped text on new letter pages, from page index `at`. Returns how many pages it took."""
    width, height, margin = 792, 612, 48
    made, page, y = 0, None, 0.0
    for text, size, bold in lines:
        font = "hebo" if bold else "helv"
        words, line, wrapped = text.split(" "), "", []
        for w in words:
            trial = (line + " " + w).strip()
            if fitz.get_text_length(trial, fontname=font, fontsize=size) > width - 2 * margin and line:
                wrapped.append(line)
                line = w
            else:
                line = trial
        wrapped.append(line)
        for piece in wrapped:
            if page is None or y + size * 1.4 > height - margin:
                page = doc.new_page(pno=at + made, width=width, height=height)
                made += 1
                y = margin
            page.insert_text((margin, y + size), piece, fontname=font, fontsize=size)
            y += size * 1.45
        y += size * 0.5
    return made


def annotate(sheets: list[Sheet], findings: list[dict], summary: list[tuple[str, float, bool]], out: Path) -> int:
    """One PDF: the written list first, then every reviewed sheet with each finding boxed and numbered where it is."""
    doc = fitz.open()
    sources: dict = {}
    for s in sheets:
        src = sources.setdefault(s.path, fitz.open(s.path))
        doc.insert_pdf(src, from_page=s.page, to_page=s.page)
    for src in sources.values():
        src.close()
    marked = set()
    for f in findings:
        page = doc[f["sheet_index"]]
        size = max(7.0, min(page.rect.width, page.rect.height) / 110)
        loc = f["location"]
        rect = fitz.Rect(loc["x"], loc["y"], loc["x"] + loc["width"], loc["y"] + loc["height"])
        if f["placed"]:
            box = page.add_rect_annot(rect + (-3, -3, 3, 3))
            box.set_colors(stroke=RED)
            box.set_border(width=max(1.5, size / 6))
            box.set_info(title="Plan review", content=f"{f['finding_id']}: {f['issue']}")
            box.update()
            _label(page, f["finding_id"], rect, size)
        else:
            shown = page.rect
            spot = fitz.Rect(shown.x0 + size * 30, shown.y0 + size * 5 + size * 2 * f["sheet_index"], shown.x0 + size * 31, shown.y0 + size * 6)
            _label(page, f"{f['finding_id']} (on this sheet, spot not known)", _shown_to_page(page, spot), size)
        if f["sheet_index"] not in marked:
            marked.add(f["sheet_index"])
            shown = page.rect
            corner = fitz.Rect(shown.x0 + size * 2, shown.y0 + size * 2.2, shown.x0 + size * 3, shown.y0 + size * 3)
            _label(page, STAMP, _shown_to_page(page, corner), size * 1.2, fill=(1, 1, 0.85))
    front = _write(doc, summary, 0)
    out.parent.mkdir(parents=True, exist_ok=True)
    doc.save(out, garbage=3, deflate=True)
    doc.close()
    return front
