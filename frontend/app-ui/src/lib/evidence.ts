// What stands behind a result, shaped for a compact summary with detail on demand. No React here
// (tests/workspace.test.ts).
import type { Citation, UploadSheet } from '../types'

function asRecord(value: unknown): Record<string, unknown> | null {
  return value && typeof value === 'object' && !Array.isArray(value) ? value as Record<string, unknown> : null
}

function resultOutput(raw: unknown): Record<string, unknown> | null {
  return asRecord(asRecord(asRecord(raw)?.result)?.output)
}

// ── Evidence behind an answer ────────────────────────────────────────────────
// The compute node returns every passage it retrieved for an answer. An answer names the ones it relied on
// by quoting their source note in the text. So a passage whose note appears in the answer was cited, and the
// rest were retrieved but not cited. When the answer quotes none of them, which were used is not known, and
// the screen says "retrieved" for all of them and claims nothing more.
export interface AnswerEvidence {
  attributable: boolean
  cited: Citation[]
  retrieved: Citation[]
  searched: string[] // looked at, and nothing answered the question
}

const MIN_NOTE = 8

export function answerEvidence(content: string, citations: Citation[] | null | undefined, raw?: unknown): AnswerEvidence {
  const all = Array.isArray(citations) ? citations : []
  const quoted = (c: Citation) => typeof c.note === 'string' && c.note.length >= MIN_NOTE && content.includes(c.note)
  const cited = all.filter(quoted)
  const searchedRaw = resultOutput(raw)?.searched
  const searched = Array.isArray(searchedRaw) ? searchedRaw.filter((s): s is string => typeof s === 'string' && s.trim() !== '') : []
  return {
    attributable: cited.length > 0,
    cited,
    retrieved: all.filter((c) => !quoted(c)),
    searched,
  }
}

export function evidenceSummary(e: AnswerEvidence): string {
  const n = (count: number, one: string, many = `${one}s`) => `${count} ${count === 1 ? one : many}`
  const bits: string[] = []
  if (e.attributable) {
    bits.push(`${e.cited.length} cited`)
    if (e.retrieved.length) bits.push(`${e.retrieved.length} retrieved, not cited`)
  } else if (e.retrieved.length) {
    bits.push(`${n(e.retrieved.length, 'passage')} retrieved`)
  }
  if (e.searched.length) bits.push(`${n(e.searched.length, 'passage')} searched, none answered this`)
  return bits.join(' · ')
}

// ── What an upload was read into ─────────────────────────────────────────────
export interface AttachmentView {
  filename: string | null
  summary: string | null
  total: number
  indexed: number
  unread: number
  byOcr: number
  sheets: UploadSheet[]
  spaces: number
  callouts: number
  // Newer compute nodes explain the flagged count: what it means, and each sheet's reason. Absent on older
  // results, which show no flagged figure at all (as before).
  flagged: { count: number; meaning: string | null; reasons: { where: string; message: string }[] } | null
}

// How a sheet row is named. A prose page (page_kind "text") with no sheet number of its own is a text page, not
// an "untitled" drawing; an older row without page_kind reads as it always did.
export function sheetRowLabel(s: UploadSheet): { number: string; title: string } {
  const textPage = s.page_kind === 'text' && s.identified === false
  return {
    number: textPage ? `Page ${s.page}` : (s.sheet_number ?? `p.${s.page}`),
    title: s.sheet_title ?? (s.page_kind === 'text' ? 'text page' : (s.sheet_type ?? '')),
  }
}

function parseFlagged(out: Record<string, unknown>, sheets: UploadSheet[]): AttachmentView['flagged'] {
  const roll = asRecord(out.flagged)
  const fromRows = sheets.flatMap((s) => (Array.isArray(s.flags) ? s.flags : [])
    .filter((f) => typeof f?.message === 'string' && f.message.trim())
    .map((f) => ({ where: sheetRowLabel(s).number, message: (f.message as string).trim() })))
  const count = typeof roll?.count === 'number' && Number.isFinite(roll.count) ? roll.count : null
  if (count === null && fromRows.length === 0) return null
  return {
    count: count ?? new Set(fromRows.map((r) => r.where)).size,
    meaning: typeof roll?.meaning === 'string' && roll.meaning.trim() ? roll.meaning.trim() : null,
    reasons: fromRows,
  }
}

// The extraction a document upload returns (its `sheets` rows and `document_set`), or null for any other result.
export function parseAttachment(raw: unknown): AttachmentView | null {
  const out = resultOutput(raw)
  if (!out || !Array.isArray(out.sheets) || !('document_set' in out)) return null
  const sheets = out.sheets.filter((s): s is UploadSheet => Boolean(asRecord(s)))
  const set = asRecord(out.document_set)
  const setSheets = Array.isArray(set?.sheets) ? set.sheets.map(asRecord) : []
  const count = (key: string) => setSheets.reduce((n, s) => n + (Array.isArray(s?.[key]) ? (s[key] as unknown[]).length : 0), 0)
  const indexed = sheets.filter((s) => s.state === 'indexed').length
  const name = typeof out.filename === 'string' && out.filename ? out.filename
    : typeof set?.filename === 'string' && set.filename ? set.filename : null
  return {
    filename: name,
    summary: typeof out.summary === 'string' && out.summary.trim() ? out.summary.trim() : null,
    total: sheets.length,
    indexed,
    unread: sheets.length - indexed,
    byOcr: sheets.filter((s) => s.state === 'indexed' && s.method === 'ocr').length,
    sheets,
    spaces: count('spaces'),
    callouts: count('callouts'),
    flagged: parseFlagged(out, sheets),
  }
}

export function attachmentStatus(a: AttachmentView): string {
  if (a.total === 0) return 'No sheets were read'
  const bits = [`${a.indexed} of ${a.total} sheet${a.total === 1 ? '' : 's'} indexed`]
  if (a.unread) bits.push(`${a.unread} not read`)
  if (a.byOcr) bits.push(`${a.byOcr} read by OCR`)
  if (a.flagged && a.flagged.count > 0) bits.push(`${a.flagged.count} flagged`)
  return bits.join(' · ')
}
