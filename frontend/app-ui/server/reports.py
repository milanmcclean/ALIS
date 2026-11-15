"""A ComplianceReport, an extraction, or a refined image, as text a person can read in the conversation. Stdlib only.

The worst news comes first, each item with its evidence or the reason there isn't any. The review flag
itself comes from the message's metadata, which the UI shows beside this text.
"""
from __future__ import annotations

_MAX_EVIDENCE = 6  # per item: a large set can match hundreds of sheets, and the raw result keeps them all
_SECTIONS = (("missing", "Missing"), ("needs_review", "Needs review"), ("satisfied", "Satisfied"),
             ("not_applicable", "Not applicable"))
_READ_BY_IMAGE = ("vision", "ocr")

# Ceilings. A result comes from documents nobody here wrote, so nothing it carries sets the size of what is
# written into a conversation: every list is capped with a count of the rest, every line is cut at a fixed
# length, and the whole text has a ceiling. The raw result is stored whole beside it. Results of ordinary size
# are far below all of these and render exactly as they did before the ceilings existed.
_MAX_ROWS = 40              # per section: a large set has hundreds of sheets
_MAX_LINE_CHARS = 400       # one row: a sheet title, a callout, a reason, a piece of evidence
_MAX_SUMMARY_CHARS = 2000   # a heading sentence written by the compute node (summary, what "flagged" means)
MAX_MESSAGE_CHARS = 200_000  # the text saved as one conversation message


def _line(text: object, limit: int = _MAX_LINE_CHARS) -> str:
    """One line of output, cut at `limit` and marked when it was longer."""
    text = str(text)
    return text if len(text) <= limit else text[:limit] + "…"


def bounded_text(text: str) -> str:
    """The text of one conversation message, cut at the ceiling with a note saying so."""
    if len(text) <= MAX_MESSAGE_CHARS:
        return text
    return (text[:MAX_MESSAGE_CHARS] + f"\n\n[The rest of this result is not shown here: it is {len(text):,} characters long. "
            "The full result is kept with this message.]")


class _Rows:
    """A section's rows: counts every one, builds only the first _MAX_ROWS, and says how many are not shown."""

    def __init__(self) -> None:
        self.lines: list[str] = []
        self.total = 0

    def add(self, make) -> None:
        self.total += 1
        if len(self.lines) < _MAX_ROWS:
            self.lines.append(_line(make()))

    def out(self) -> list[str]:
        return self.lines + ([f"- and {self.total - _MAX_ROWS} more"] if self.total > _MAX_ROWS else [])


def is_compliance_report(output: object) -> bool:
    return isinstance(output, dict) and isinstance(output.get("items"), list) and "authority_id" in output \
        and "generated_at" in output


def _evidence_line(evidence: dict) -> str:
    method = (evidence.get("provenance") or {}).get("method")
    return f"{evidence.get('value')}{' (read by OCR)' if method in _READ_BY_IMAGE else ''}"


def _item_lines(item: dict) -> list[str]:
    lines = [_line(f"- {item.get('description') or item.get('requirement_id')} [{item.get('requirement_id')}]")]
    evidence = item.get("satisfied_by") or []
    for e in evidence[:_MAX_EVIDENCE]:
        lines.append(_line(f"    Evidence: {_evidence_line(e)}"))
    if len(evidence) > _MAX_EVIDENCE:
        lines.append(f"    and {len(evidence) - _MAX_EVIDENCE} more")
    if item.get("reviewer_note"):
        lines.append(_line(f"    Note: {item['reviewer_note']}"))
    return lines


def render_compliance_report(report: dict) -> str:
    title = report.get("checklist_title") or report.get("authority_id")
    kind = " (an example checklist)" if report.get("example") else ""
    checked = report.get("sheets_checked")
    lines = [f"{title}{kind}"]
    if checked is not None:
        lines.append(f"Checked against {checked} readable sheet{'s' if checked != 1 else ''}. "
                     "This assists a review, and doesn't certify anything.")
    for status, heading in _SECTIONS:
        items = [i for i in report["items"] if i.get("status") == status]
        if items:
            lines += ["", f"{heading} ({len(items)})"]
            for item in items:
                lines += _item_lines(item)
    if report.get("notes"):
        lines += ["", "Limits of this report"]
        lines += _capped([_line(f"- {note}") for note in report["notes"][:_MAX_ROWS + 1]], len(report["notes"]))
    narrative = report.get("narrative")
    if narrative:
        lines += ["", "Drafted note (unverified: written by a model, and not part of the check)",
                  str(narrative.get("value"))]
    return "\n".join(lines)


_PROJECT_FIELDS = (("project_name", "Name"), ("project_address", "Address"), ("parcel_apn", "Parcel"),
                   ("document_date", "Date"), ("revision_id", "Revision"), ("designer_org", "Designer"))


def is_extraction(output: object) -> bool:
    return isinstance(output, dict) and isinstance(output.get("sheets"), list) and "document_set" in output


def _field(field: dict | None) -> str | None:
    """A provenanced value, marked if the parser couldn't verify it."""
    if not field or field.get("value") in (None, ""):
        return None
    flagged = (field.get("provenance") or {}).get("verification") == "flagged"
    return f"{field['value']}{' (unverified)' if flagged else ''}"


def _capped(rows: list[str], total: int | None = None) -> list[str]:
    total = len(rows) if total is None else total
    return rows[:_MAX_ROWS] + ([f"- and {total - _MAX_ROWS} more"] if total > _MAX_ROWS else [])


def render_extraction(output: dict) -> str:
    """What was read from an upload, sheet by sheet, so the conversation holds the fields themselves."""
    lines = [_line(output.get("summary") or "Read the document.", _MAX_SUMMARY_CHARS)]
    sheets = ((output.get("document_set") or {}).get("sheets")) or []
    project = []
    for key, label in _PROJECT_FIELDS:
        values = list(dict.fromkeys(v for v in (_field((s.get("title_block") or {}).get(key)) for s in sheets) if v))
        if values:
            project.append(_line(f"- {label}: {'; '.join(_line(v) for v in values[:3])}"))
    if project:
        lines += ["", "Project", *project]
    rows = _Rows()
    for row in output["sheets"]:
        rows.add(lambda row=row: _sheet_line(row))
    if rows.total:
        lines += ["", f"Sheets ({rows.total})", *rows.out()]
    spaces, callouts = _Rows(), _Rows()
    for sheet in sheets:
        for space in sheet.get("spaces") or []:
            spaces.add(lambda sheet=sheet, space=space: _space_line(sheet, space))
        for callout in sheet.get("callouts") or []:
            callouts.add(lambda sheet=sheet, callout=callout: _callout_line(sheet, callout))
    if spaces.total:
        lines += ["", f"Spaces ({spaces.total})", *spaces.out()]
    if callouts.total:
        lines += ["", f"Callouts ({callouts.total})", *callouts.out()]
    lines += _flagged_lines(output)
    return "\n".join(lines)


def _sheet_line(row: dict) -> str:
    how = "read by OCR" if row.get("method") == "ocr" else "from the text layer"
    if row.get("state") != "indexed":
        return f"- Page {row.get('page')}: not read. {row.get('note') or ''}".rstrip()
    if row.get("page_kind") == "text" and not row.get("sheet_title") and not row.get("identified"):
        # A page of writing has no sheet number or title to report, so it isn't listed as an untitled sheet.
        return f"- Page {row.get('page')}: text page ({how})"
    kind = str(row.get("sheet_type") or "").replace("_", " ")
    return f"- {row.get('sheet_number')}: {row.get('sheet_title') or 'untitled'} ({kind}, {how})"


def _space_line(sheet: dict, space: dict) -> str:
    area = _field(space.get("area_sqft"))
    return f"- {sheet.get('sheet_number')}: {_field(space.get('name'))}{f', {area} sq ft' if area else ''}"


def _callout_line(sheet: dict, callout: dict) -> str:
    kind = str(callout.get("kind") or "").replace("_", " ")
    label = callout.get("label")
    times = callout.get("occurrences")
    repeated = f" ({times} places on this sheet)" if isinstance(times, int) and times > 1 else ""
    named = f"{label} {_field(callout.get('value'))}" if isinstance(label, str) and label.strip() else \
        f"{kind}: {_field(callout.get('value'))}"
    return f"- {sheet.get('sheet_number')}: {named}{repeated}"


def _flagged_lines(output: dict) -> list[str]:
    """Why sheets count as flagged: what the word means, then each sheet's own reason. Nothing is added for a
    result that carries neither, so one made before these fields existed reads as it always did."""
    flagged = output.get("flagged") if isinstance(output.get("flagged"), dict) else {}
    reasons = _Rows()
    for row in output.get("sheets") or []:
        for flag in row.get("flags") or []:
            if isinstance(flag, dict) and flag.get("message"):
                reasons.add(lambda row=row, flag=flag: _reason_line(row, flag))
    meaning = flagged.get("meaning")
    if not reasons.total and not meaning:
        return []
    count = flagged.get("count")
    lines = ["", f"Flagged ({count if isinstance(count, int) else reasons.total})"]
    if meaning:
        lines.append(_line(meaning, _MAX_SUMMARY_CHARS))
    return lines + reasons.out()


def _reason_line(row: dict, flag: dict) -> str:
    number = row.get("sheet_number")
    where = f"Page {row.get('page')}" + (f" ({number})" if row.get("identified") and number else "")
    return f"- {where}: {flag['message']}"


def is_render_job(output: object) -> bool:
    return isinstance(output, dict) and "source_image_ref" in output and "refinement_type" in output


def render_refinement(output: dict) -> str:
    if output.get("output_image_ref"):
        return (f"Here's the refined image ({str(output.get('refinement_type')).replace('_', ' ')}). It's generated, "
                "so a person needs to review it before anyone relies on it.")
    return f"No image was made. {(output.get('provenance') or {}).get('note') or ''}".rstrip()
