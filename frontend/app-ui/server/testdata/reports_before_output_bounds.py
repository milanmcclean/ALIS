"""A ComplianceReport, an extraction, or a refined image, as text a person can read in the conversation. Stdlib only.

The worst news comes first, each item with its evidence or the reason there isn't any. The review flag
itself comes from the message's metadata, which the UI shows beside this text.
"""
from __future__ import annotations

_MAX_EVIDENCE = 6  # per item: a large set can match hundreds of sheets, and the raw result keeps them all
_SECTIONS = (("missing", "Missing"), ("needs_review", "Needs review"), ("satisfied", "Satisfied"),
             ("not_applicable", "Not applicable"))
_READ_BY_IMAGE = ("vision", "ocr")


def is_compliance_report(output: object) -> bool:
    return isinstance(output, dict) and isinstance(output.get("items"), list) and "authority_id" in output \
        and "generated_at" in output


def _evidence_line(evidence: dict) -> str:
    method = (evidence.get("provenance") or {}).get("method")
    return f"{evidence.get('value')}{' (read by OCR)' if method in _READ_BY_IMAGE else ''}"


def _item_lines(item: dict) -> list[str]:
    lines = [f"- {item.get('description') or item.get('requirement_id')} [{item.get('requirement_id')}]"]
    evidence = item.get("satisfied_by") or []
    for e in evidence[:_MAX_EVIDENCE]:
        lines.append(f"    Evidence: {_evidence_line(e)}")
    if len(evidence) > _MAX_EVIDENCE:
        lines.append(f"    and {len(evidence) - _MAX_EVIDENCE} more")
    if item.get("reviewer_note"):
        lines.append(f"    Note: {item['reviewer_note']}")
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
        lines += [f"- {note}" for note in report["notes"]]
    narrative = report.get("narrative")
    if narrative:
        lines += ["", "Drafted note (unverified: written by a model, and not part of the check)",
                  str(narrative.get("value"))]
    return "\n".join(lines)


_MAX_ROWS = 40  # per section of an extraction: a large set has hundreds of sheets, and the raw result keeps them all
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


def _capped(rows: list[str]) -> list[str]:
    return rows[:_MAX_ROWS] + ([f"- and {len(rows) - _MAX_ROWS} more"] if len(rows) > _MAX_ROWS else [])


def render_extraction(output: dict) -> str:
    """What was read from an upload, sheet by sheet, so the conversation holds the fields themselves."""
    lines = [str(output.get("summary") or "Read the document.")]
    sheets = ((output.get("document_set") or {}).get("sheets")) or []
    project = []
    for key, label in _PROJECT_FIELDS:
        values = list(dict.fromkeys(v for v in (_field((s.get("title_block") or {}).get(key)) for s in sheets) if v))
        if values:
            project.append(f"- {label}: {'; '.join(values[:3])}")
    if project:
        lines += ["", "Project", *project]
    rows = []
    for row in output["sheets"]:
        how = "read by OCR" if row.get("method") == "ocr" else "from the text layer"
        if row.get("state") != "indexed":
            rows.append(f"- Page {row.get('page')}: not read. {row.get('note') or ''}".rstrip())
            continue
        if row.get("page_kind") == "text" and not row.get("sheet_title") and not row.get("identified"):
            # A page of writing has no sheet number or title to report, so it isn't listed as an untitled sheet.
            rows.append(f"- Page {row.get('page')}: text page ({how})")
            continue
        kind = str(row.get("sheet_type") or "").replace("_", " ")
        rows.append(f"- {row.get('sheet_number')}: {row.get('sheet_title') or 'untitled'} ({kind}, {how})")
    if rows:
        lines += ["", f"Sheets ({len(rows)})", *_capped(rows)]
    spaces, callouts = [], []
    for sheet in sheets:
        for space in sheet.get("spaces") or []:
            area = _field(space.get("area_sqft"))
            spaces.append(f"- {sheet.get('sheet_number')}: {_field(space.get('name'))}{f', {area} sq ft' if area else ''}")
        for callout in sheet.get("callouts") or []:
            kind = str(callout.get("kind") or "").replace("_", " ")
            label = callout.get("label")
            times = callout.get("occurrences")
            repeated = f" ({times} places on this sheet)" if isinstance(times, int) and times > 1 else ""
            named = f"{label} {_field(callout.get('value'))}" if isinstance(label, str) and label.strip() else \
                f"{kind}: {_field(callout.get('value'))}"
            callouts.append(f"- {sheet.get('sheet_number')}: {named}{repeated}")
    if spaces:
        lines += ["", f"Spaces ({len(spaces)})", *_capped(spaces)]
    if callouts:
        lines += ["", f"Callouts ({len(callouts)})", *_capped(callouts)]
    lines += _flagged_lines(output)
    return "\n".join(lines)


def _flagged_lines(output: dict) -> list[str]:
    """Why sheets count as flagged: what the word means, then each sheet's own reason. Nothing is added for a
    result that carries neither, so one made before these fields existed reads as it always did."""
    flagged = output.get("flagged") if isinstance(output.get("flagged"), dict) else {}
    reasons = []
    for row in output.get("sheets") or []:
        for flag in row.get("flags") or []:
            if isinstance(flag, dict) and flag.get("message"):
                number = row.get("sheet_number")
                where = f"Page {row.get('page')}" + (f" ({number})" if row.get("identified") and number else "")
                reasons.append(f"- {where}: {flag['message']}")
    meaning = flagged.get("meaning")
    if not reasons and not meaning:
        return []
    count = flagged.get("count")
    lines = ["", f"Flagged ({count if isinstance(count, int) else len(reasons)})"]
    if meaning:
        lines.append(str(meaning))
    return lines + _capped(reasons)


def is_render_job(output: object) -> bool:
    return isinstance(output, dict) and "source_image_ref" in output and "refinement_type" in output


def render_refinement(output: dict) -> str:
    if output.get("output_image_ref"):
        return (f"Here's the refined image ({str(output.get('refinement_type')).replace('_', ' ')}). It's generated, "
                "so a person needs to review it before anyone relies on it.")
    return f"No image was made. {(output.get('provenance') or {}).get('note') or ''}".rstrip()
