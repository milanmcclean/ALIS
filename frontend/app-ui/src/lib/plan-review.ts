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
}

const SKIPPED = /Only the first (\d+) sheets were reviewed;\s*(\d+) more weren't/i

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

export function parsePlanReview(meta: unknown, content?: string): PlanReviewCoverage | null {
  const payload = payloadFromMeta(meta)
  if (payload) return fromPayload(payload)
  return content ? coverageFromSummaryText(content) : null
}

export function coverageFromSummaryText(text: string): PlanReviewCoverage | null {
  if (!text) return null
  const skippedMatch = SKIPPED.exec(text)
  const reviewedMatch = /\bon (\d+) sheet/i.exec(text)
  if (!skippedMatch && !/Limits:/i.test(text) && !/possible issue/i.test(text) && !/Nothing was flagged/i.test(text)) return null
  const limitsBlock = text.split(/Limits:\s*/i)[1]
  const limits = limitsBlock
    ? limitsBlock.split('\n').map((l) => l.replace(/^\s*-\s*/, '').trim()).filter(Boolean)
    : []
  const findings: PlanReviewFindingView[] = []
  const findingLine = /^(F\d+)\.\s+(.+?):\s+(.+)$/gm
  let m: RegExpExecArray | null
  while ((m = findingLine.exec(text))) {
    findings.push({
      finding_id: m[1],
      file: m[2].split(',')[0].trim(),
      page: 0,
      placed: !/spot not known/i.test(m[2]),
      issue: m[3].trim(),
    })
  }
  return {
    sheetsReviewed: reviewedMatch ? Number(reviewedMatch[1]) : PLAN_REVIEW_MAX_SHEETS,
    sheetsSkipped: skippedMatch ? Number(skippedMatch[2]) : skippedFromLimits(limits),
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
