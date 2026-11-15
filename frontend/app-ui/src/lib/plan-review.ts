// Plan-review coverage the UI can show honestly. The orchestrator caps a review at
// 40 sheets and may know only the sheet for a scanned finding, not a precise spot.

export const PLAN_REVIEW_MAX_SHEETS = 40

export interface FindingLocation {
  x?: number
  y?: number
  width?: number
  height?: number
  page?: number
}

export interface FindingRecord {
  filename: string
  page?: number
  quote?: string
}

export interface PlanReviewFindingView {
  finding_id: string
  file: string
  sheet?: string | null
  page: number
  sheet_index?: number
  placed: boolean
  issue: string
  basis?: string
  quotes?: string[]
  records?: FindingRecord[]
  location?: FindingLocation | null
}

export interface PlanReviewCoverage {
  sheetsReviewed: number
  sheetsSkipped: number
  sheetsTotal?: number
  completionState?: string
  preciseLocationFindings?: number
  sheetLevelFindings?: number
  files: string[]
  findings: PlanReviewFindingView[]
  limits: string[]
  // What the review did, sheet by sheet. Sent by newer compute nodes only; without it the result renders as before.
  detail?: PlanReviewDetail
}

export interface SheetCheckView {
  label: string
  status: string
  examined: number
  findings: number
  reason?: string
}

export interface SheetCoverageView {
  key: string
  page: number
  file: string
  sheet?: string
  title?: string
  category?: string
  method?: string
  indexed: boolean | null   // null: not known
  examined: boolean
  checked: boolean
  checks: SheetCheckView[]
  limitations: string[]
  result: string
}

export interface PlanReviewDetail {
  sheetsIndexed?: number
  sheetsExamined?: number
  sheetsChecked?: number
  sheets: SheetCoverageView[]
  notChecked: string[]
  exportKind?: string
  annotationsAdded?: number
  discarded?: number   // suggestions from the visual read that were dropped after verification (a count only)
}

// The program's own limit line, whole (review cap). Anchored: a longer line that merely contains the words is not it.
const SKIPPED = /^Only the first (\d{1,6}) sheets were reviewed; (\d{1,6}) more weren't\.?$/

function asRecord(value: unknown): Record<string, unknown> | null {
  return value && typeof value === 'object' && !Array.isArray(value) ? value as Record<string, unknown> : null
}

function asString(value: unknown): string {
  return typeof value === 'string' ? value.trim() : ''
}

function asNumber(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) ? value : null
}

function skippedFromLimits(limits: string[]): number {
  for (const line of limits) {
    const m = SKIPPED.exec(line)
    if (m) return Number(m[2])
  }
  return 0
}

function findingView(raw: unknown, index: number): PlanReviewFindingView | null {
  const f = asRecord(raw)
  if (!f) return null
  const issue = asString(f.issue)
  if (!issue) return null
  const loc = asRecord(f.location)
  const quotes = Array.isArray(f.quotes) ? f.quotes.map(asString).filter(Boolean) : []
  const records: FindingRecord[] = []
  if (Array.isArray(f.records)) {
    for (const row of f.records) {
      const rec = asRecord(row)
      const filename = rec ? asString(rec.filename) : ''
      if (!filename) continue
      const page = rec ? asNumber(rec.page) : null
      const quote = rec ? asString(rec.quote) : ''
      records.push({
        filename,
        ...(page !== null ? { page } : {}),
        ...(quote ? { quote } : {}),
      })
    }
  }
  const placed = f.placed !== false
  return {
    finding_id: asString(f.finding_id) || `F${index + 1}`,
    file: asString(f.file),
    sheet: asString(f.sheet) || null,
    page: asNumber(f.page) ?? 0,
    ...(asNumber(f.sheet_index) !== null ? { sheet_index: asNumber(f.sheet_index) as number } : {}),
    placed,
    issue,
    basis: asString(f.basis) || undefined,
    ...(quotes.length ? { quotes } : {}),
    ...(records.length ? { records } : {}),
    ...(loc && placed ? { location: {
      ...(asNumber(loc.x) !== null ? { x: asNumber(loc.x) as number } : {}),
      ...(asNumber(loc.y) !== null ? { y: asNumber(loc.y) as number } : {}),
      ...(asNumber(loc.width) !== null ? { width: asNumber(loc.width) as number } : {}),
      ...(asNumber(loc.height) !== null ? { height: asNumber(loc.height) as number } : {}),
      ...(asNumber(loc.page) !== null ? { page: asNumber(loc.page) as number } : {}),
    } } : {}),
  }
}

function sheetCoverageView(raw: unknown, index: number): SheetCoverageView | null {
  const row = asRecord(raw)
  if (!row) return null
  const checks = Array.isArray(row.checks) ? row.checks.map(asRecord).filter((c): c is Record<string, unknown> => !!c).map((c) => ({
    label: asString(c.label) || asString(c.check) || 'check',
    status: asString(c.status) || 'unknown',
    examined: asNumber(c.examined) ?? 0,
    findings: asNumber(c.findings) ?? 0,
    ...(asString(c.reason) ? { reason: asString(c.reason) } : {}),
  })) : []
  const page = asNumber(row.page) ?? 0
  return {
    key: `${asString(row.file)}-${asNumber(row.sheet_index) ?? index}-${page}`,
    page,
    file: asString(row.file),
    ...(asString(row.sheet) ? { sheet: asString(row.sheet) } : {}),
    ...(asString(row.sheet_title) ? { title: asString(row.sheet_title) } : {}),
    ...(asString(row.category) && asString(row.category) !== 'unknown' ? { category: asString(row.category) } : {}),
    ...(asString(row.extraction_method) ? { method: asString(row.extraction_method) } : {}),
    indexed: typeof row.indexed === 'boolean' ? row.indexed : null,
    examined: row.examined === true,
    checked: row.checked === true,
    checks,
    limitations: Array.isArray(row.limitations) ? row.limitations.map(asString).filter(Boolean) : [],
    result: asString(row.result) || 'not_reviewed',
  }
}

// The newer, additive account of a review. Undefined when the result carries none of it (an older result, or
// the deployed compute node), so the screen falls back to exactly what it showed before.
function detailFromPayload(payload: Record<string, unknown>): PlanReviewDetail | undefined {
  const sheets = Array.isArray(payload.sheet_coverage)
    ? payload.sheet_coverage.map(sheetCoverageView).filter((s): s is SheetCoverageView => !!s)
    : []
  const notChecked = Array.isArray(payload.not_checked) ? payload.not_checked.map(asString).filter(Boolean) : []
  const indexed = asNumber(payload.sheets_indexed)
  const examined = asNumber(payload.sheets_examined)
  const checked = asNumber(payload.sheets_checked)
  const exportKind = asString(payload.export_kind)
  const discarded = asNumber(payload.rejected_candidates_count)
  if (!sheets.length && !notChecked.length && indexed === null && examined === null && checked === null && !exportKind && discarded === null) return undefined
  const annotations = asNumber(payload.annotations_added)
  return {
    ...(indexed !== null ? { sheetsIndexed: indexed } : {}),
    ...(examined !== null ? { sheetsExamined: examined } : {}),
    ...(checked !== null ? { sheetsChecked: checked } : {}),
    sheets,
    notChecked,
    ...(exportKind ? { exportKind } : {}),
    ...(annotations !== null ? { annotationsAdded: annotations } : {}),
    ...(discarded !== null && discarded > 0 ? { discarded } : {}),
  }
}

// One line: indexed, examined and checked are three different things, and the findings count closes it.
export function coverageLine(coverage: PlanReviewCoverage): string | null {
  const d = coverage.detail
  if (!d || (d.sheetsIndexed === undefined && d.sheetsExamined === undefined && d.sheetsChecked === undefined)) return null
  const bits: string[] = []
  if (d.sheetsIndexed !== undefined) bits.push(`${d.sheetsIndexed} indexed`)
  if (d.sheetsExamined !== undefined) bits.push(`${d.sheetsExamined} examined`)
  if (d.sheetsChecked !== undefined) bits.push(`${d.sheetsChecked} fully checked`)
  bits.push(`${coverage.findings.length} finding${coverage.findings.length === 1 ? '' : 's'}`)
  return bits.join(' · ')
}

// What the exported file is, said truthfully. "Annotated plan" only when marks were actually added to sheets.
// A result that does not say what its export is (older results) keeps the label it has always had.
export function exportLabel(detail: PlanReviewDetail | undefined): string {
  const kind = detail?.exportKind
  if (!kind) return 'Download the annotated plan (PDF)'
  if (kind === 'annotated_plan' && detail?.annotationsAdded !== 0) return 'Download annotated plan (PDF)'
  if (kind === 'report_with_clean_copy') return 'Download review report with unmarked sheets (PDF)'
  return 'Download review report (PDF)'
}

export function exportFilePrefix(detail: PlanReviewDetail | undefined): string {
  return exportLabel(detail).includes('annotated') ? 'plan-review' : 'plan-review-report'
}

const SHEET_RESULTS: Record<string, string> = {
  findings: 'findings', no_findings: 'no findings', partly_checked: 'partly checked',
  not_examined: 'not examined', not_reviewed: 'not reviewed',
}
const CHECK_STATUS: Record<string, string> = {
  completed: 'completed', nothing_to_check: 'nothing to check', skipped: 'skipped', failed: 'failed',
}
export const sheetResultLabel = (result: string) => SHEET_RESULTS[result] ?? result.replace(/_/g, ' ')
export const checkStatusLabel = (status: string) => CHECK_STATUS[status] ?? status.replace(/_/g, ' ')
export const extractionMethodLabel = (method?: string) =>
  method === 'text_layer' ? 'text layer' : method === 'ocr_text' ? 'OCR' : method === 'none' ? 'no text' : (method ?? '').replace(/_/g, ' ')

function fromPayload(payload: Record<string, unknown>): PlanReviewCoverage | null {
  const reviewed = asNumber(payload.sheets_reviewed)
  const findingsRaw = payload.findings
  const limitsRaw = payload.limits
  if (reviewed === null && !Array.isArray(findingsRaw) && !Array.isArray(limitsRaw)) return null
  const limits = Array.isArray(limitsRaw) ? limitsRaw.map(asString).filter(Boolean) : []
  const findings = Array.isArray(findingsRaw)
    ? findingsRaw.map(findingView).filter((f): f is PlanReviewFindingView => !!f)
    : []
  const files = Array.isArray(payload.files) ? payload.files.map(asString).filter(Boolean) : []
  const skippedField = asNumber(payload.sheets_skipped)
  const submitted = asNumber(payload.sheets_submitted)
  const extraLimits = Array.isArray(payload.coverage_limitations) ? payload.coverage_limitations.map(asString).filter(Boolean) : []
  const allLimits = [...limits]
  for (const line of extraLimits) if (!allLimits.includes(line)) allLimits.push(line)
  const reviewedCount = reviewed ?? 0
  const skipped = skippedField ?? (submitted !== null ? Math.max(0, submitted - reviewedCount) : skippedFromLimits(allLimits))
  const total = submitted ?? (skipped > 0 ? reviewedCount + skipped : undefined)
  const completionState = asString(payload.completion_state) || (skipped > 0 ? 'partial' : '')
  const precise = asNumber(payload.precise_location_findings)
  const sheetLevel = asNumber(payload.sheet_level_findings)
  return {
    sheetsReviewed: reviewedCount,
    sheetsSkipped: skipped,
    ...(total !== undefined ? { sheetsTotal: total } : {}),
    ...(completionState ? { completionState } : {}),
    ...(precise !== null ? { preciseLocationFindings: precise } : {}),
    ...(sheetLevel !== null ? { sheetLevelFindings: sheetLevel } : {}),
    files,
    findings,
    limits: allLimits,
    ...(detailFromPayload(payload) ? { detail: detailFromPayload(payload) } : {}),
  }
}

function payloadFromMeta(meta: unknown): Record<string, unknown> | null {
  const root = asRecord(meta)
  if (!root) return null
  const raw = asRecord(root.raw) ?? root
  const result = asRecord(raw.result)
  const inner = asRecord(result?.output) ?? asRecord(raw.output) ?? asRecord(result)
  if (inner && (inner.sheets_reviewed !== undefined || Array.isArray(inner.findings) || Array.isArray(inner.limits))) {
    return inner
  }
  return null
}

// True when the message carries a structured job result of ANY kind (an extraction, an answer, a plan review
// this parser does not recognise). Such a message is never read as text: what it is has already been said.
function hasStructuredOutput(meta: unknown): boolean {
  const root = asRecord(meta)
  if (!root) return false
  const raw = asRecord(root.raw) ?? root
  const result = asRecord(raw.result)
  return Boolean(asRecord(result?.output) ?? asRecord(raw.output))
}

// The review box is built from the result's structured fields whenever the message has them. The message TEXT is
// read only for a message with no structured result at all (a record older than the stored result), and then only
// the lines the review program itself writes (coverageFromSummaryText).
export function parsePlanReview(meta: unknown, content?: string): PlanReviewCoverage | null {
  const payload = payloadFromMeta(meta)
  if (payload) return fromPayload(payload)
  if (hasStructuredOutput(meta)) return null
  return content ? coverageFromSummaryText(content) : null
}

// The first line of a review summary, as the compute node writes it (agents/tasks/plan_review.py `_summary`).
// Whole-line, fixed sentences: a sheet title, a note or a quoted passage cannot be the first line of the message.
const HEAD_FINDINGS = /^(\d{1,6}) possible issue\(s\) on (\d{1,6}) sheet\(s\)\. Each is marked on the annotated plan; check each one\.$/
const HEAD_NOTHING = /^Nothing was flagged on (\d{1,6}) sheet\(s\)\. That isn't a clean bill: it only means these checks found nothing\.$/
const LIMITS_HEADING = 'Limits:'
const SPOT_NOT_KNOWN = ' (on the sheet, spot not known)'
const MAX_SUMMARY_CHARS = 400_000
const MAX_SUMMARY_LINE_CHARS = 2_000

// "F12. <where>: <issue>" read with index arithmetic only (no pattern that can rescan a long run of spaces).
function findingFromLine(line: string): { id: string; where: string; issue: string } | null {
  if (line.length > MAX_SUMMARY_LINE_CHARS || line.charCodeAt(0) !== 70 /* F */) return null
  let i = 1
  while (i < line.length && i <= 6 && line.charCodeAt(i) >= 48 && line.charCodeAt(i) <= 57) i++
  if (i === 1 || line.charCodeAt(i) !== 46 /* . */ || line.charCodeAt(i + 1) !== 32) return null
  const rest = line.slice(i + 2)
  const colon = rest.indexOf(': ')
  if (colon <= 0) return null
  const where = rest.slice(0, colon).trim()
  const issue = rest.slice(colon + 2).trim()
  return where && issue ? { id: line.slice(0, i), where, issue } : null
}

// A review summary with no structured result beside it. Document words reach this text (sheet numbers, quoted
// notes, model-written issues), so nothing is taken from wherever a familiar word happens to appear:
//  - the first line must be one of the program's two fixed opening sentences, whole; it gives the sheet count;
//  - limits are the "- " lines after the LAST line that is exactly "Limits:" (the program always writes that
//    section last, so a "Limits:" inside a sheet row or a quoted passage is never the one that is read);
//  - findings are the "F<n>. where: issue" lines before that section, and they are accepted only when they are
//    exactly F1..Fn, in order, for the n the opening sentence states. A quoted passage that adds a line of that
//    shape breaks the count, and then none are listed (the message text above the box still shows everything).
export function coverageFromSummaryText(text: string): PlanReviewCoverage | null {
  if (!text || text.length > MAX_SUMMARY_CHARS) return null
  const lines = text.split('\n')
  const head = lines[0].length <= 200 ? lines[0] : ''
  const withFindings = HEAD_FINDINGS.exec(head)
  const nothing = withFindings ? null : HEAD_NOTHING.exec(head)
  if (!withFindings && !nothing) return null
  const stated = withFindings ? Number(withFindings[1]) : 0
  const sheets = Number(withFindings ? withFindings[2] : (nothing as RegExpExecArray)[1])

  let limitsAt = -1
  for (let i = lines.length - 1; i > 0; i--) {
    if (lines[i] === LIMITS_HEADING && lines[i - 1] === '') { limitsAt = i; break }
  }
  const limits: string[] = []
  if (limitsAt > 0) {
    for (let i = limitsAt + 1; i < lines.length; i++) {
      const line = lines[i]
      if (!line.startsWith('- ') || line.length > MAX_SUMMARY_LINE_CHARS) break
      const limit = line.slice(2).trim()
      if (limit) limits.push(limit)
    }
  }

  let findings: PlanReviewFindingView[] = []
  const end = limitsAt > 0 ? limitsAt : lines.length
  for (let i = 1; i < end && findings.length <= stated; i++) {
    const f = findingFromLine(lines[i])
    if (!f) continue
    const placed = !f.where.endsWith(SPOT_NOT_KNOWN.trim())
    findings.push({ finding_id: f.id, file: f.where.split(',')[0].trim(), page: 0, placed, issue: f.issue })
  }
  if (findings.length !== stated || findings.some((f, i) => f.finding_id !== `F${i + 1}`)) findings = []

  return {
    sheetsReviewed: sheets,
    sheetsSkipped: skippedFromLimits(limits),
    files: [],
    findings,
    limits,
  }
}

export function locationLabel(finding: Pick<PlanReviewFindingView, 'placed' | 'sheet' | 'page' | 'file'>): string {
  const where = finding.sheet ? `sheet ${finding.sheet}` : finding.page ? `page ${finding.page}` : finding.file
  if (finding.placed) return `${where} · marked at a precise spot`
  return `${where} · on this sheet, not at a precise spot`
}

export function sheetGroupKey(finding: Pick<PlanReviewFindingView, 'file' | 'sheet' | 'page'>): string {
  return `${finding.file || 'document'}::${finding.sheet || (finding.page ? `p${finding.page}` : 'unknown')}`
}

export function groupFindingsBySheet(findings: PlanReviewFindingView[]): { key: string; label: string; findings: PlanReviewFindingView[] }[] {
  const order: string[] = []
  const map = new Map<string, PlanReviewFindingView[]>()
  for (const finding of findings) {
    const key = sheetGroupKey(finding)
    if (!map.has(key)) {
      map.set(key, [])
      order.push(key)
    }
    map.get(key)!.push(finding)
  }
  return order.map((key) => {
    const items = map.get(key) ?? []
    const first = items[0]
    const label = first?.sheet
      ? `${first.file || 'Document'} · sheet ${first.sheet}`
      : first?.page
        ? `${first.file || 'Document'} · page ${first.page}`
        : (first?.file || 'Document')
    return { key, label, findings: items }
  })
}

export function filterFindings(findings: PlanReviewFindingView[], query: string): PlanReviewFindingView[] {
  const needle = query.trim().toLowerCase()
  if (!needle) return findings
  return findings.filter((finding) => (
    finding.finding_id.toLowerCase().includes(needle)
    || finding.issue.toLowerCase().includes(needle)
    || (finding.sheet || '').toLowerCase().includes(needle)
    || (finding.file || '').toLowerCase().includes(needle)
  ))
}

export function coverageHeadline(coverage: PlanReviewCoverage): string {
  const total = coverage.sheetsTotal ?? (coverage.sheetsSkipped > 0 ? coverage.sheetsReviewed + coverage.sheetsSkipped : coverage.sheetsReviewed)
  const incomplete = coverage.completionState === 'partial' || coverage.sheetsSkipped > 0
  if (incomplete) {
    return `Reviewed ${coverage.sheetsReviewed} of ${total} sheets. The rest were not reviewed. This is not a complete review of the uploaded set.`
  }
  return `Reviewed ${coverage.sheetsReviewed} sheet${coverage.sheetsReviewed === 1 ? '' : 's'}. These checks are a list to verify, not a complete or code-certified review.`
}
