import assert from 'node:assert/strict'
import { test } from 'node:test'
import {
  PLAN_REVIEW_MAX_SHEETS, coverageHeadline, filterFindings, groupFindingsBySheet, locationLabel, parsePlanReview,
} from '../src/lib/plan-review.ts'

const review = {
  files: ['set.pdf'],
  sheets_reviewed: 40,
  findings: [
    { finding_id: 'F1', file: 'set.pdf', page: 1, sheet: 'A1', placed: true, issue: 'Riser count may not add up.', basis: 'rule' },
    { finding_id: 'F2', file: 'set.pdf', page: 3, sheet: 'A3', placed: false, issue: 'Scanned stair note should be checked.', basis: 'vision' },
  ],
  limits: [
    "Only the first 40 sheets were reviewed; 12 more weren't.",
    '2 sheet(s) are scans. Rules and vision ran on their OCR text and rendered sheet; findings there are marked on the sheet but not at a precise spot.',
    "Nothing here was checked against building codes. Notes from the firm's records are for comparison, not requirements.",
  ],
  summary: '40 possible issue(s) on 40 sheet(s).',
}

test('the sheet cap is the orchestrator maximum', () => {
  assert.equal(PLAN_REVIEW_MAX_SHEETS, 40)
})

test('structured job meta yields reviewed vs skipped sheets and precise vs sheet-only findings', () => {
  const coverage = parsePlanReview({
    review_job: 'job-1',
    raw: { result: { output: review } },
  })
  assert.ok(coverage)
  assert.equal(coverage.sheetsReviewed, 40)
  assert.equal(coverage.sheetsSkipped, 12)
  assert.equal(coverage.findings.filter((f) => f.placed).length, 1)
  assert.equal(coverage.findings.filter((f) => !f.placed).length, 1)
  assert.match(coverageHeadline(coverage), /not a complete review/)
  assert.match(locationLabel(coverage.findings[0]), /precise spot/)
  assert.match(locationLabel(coverage.findings[1]), /not at a precise spot/)
  assert.ok(coverage.limits.some((l) => /building codes/i.test(l)))
})

test('sheets_submitted and completion_state drive the 45-sheet case', () => {
  const coverage = parsePlanReview({
    raw: { result: { output: {
      files: ['set.pdf'],
      sheets_submitted: 45,
      sheets_reviewed: 40,
      sheets_skipped: 5,
      completion_state: 'partial',
      coverage_limitations: ["Only the first 40 sheets were reviewed; 5 more weren't."],
      findings: [],
      limits: ["Only the first 40 sheets were reviewed; 5 more weren't."],
    } } },
  })
  assert.ok(coverage)
  assert.equal(coverage.sheetsTotal, 45)
  assert.equal(coverage.sheetsReviewed, 40)
  assert.equal(coverage.sheetsSkipped, 5)
  assert.equal(coverage.completionState, 'partial')
  const line = coverageHeadline(coverage)
  assert.match(line, /Reviewed 40 of 45 sheets/)
  assert.doesNotMatch(line, /45 sheets were reviewed|all 45/)
})

test('sheets_submitted and coverage counts win over limit-text parsing', () => {
  const coverage = parsePlanReview({
    raw: { result: { output: {
      files: ['set.pdf'],
      sheets_reviewed: 12,
      sheets_submitted: 52,
      sheets_skipped: 40,
      precise_location_findings: 1,
      sheet_level_findings: 2,
      findings: [],
      limits: ["Only the first 40 sheets were reviewed; 99 more weren't."],
    } } },
  })
  assert.ok(coverage)
  assert.equal(coverage.sheetsReviewed, 12)
  assert.equal(coverage.sheetsSkipped, 40)
  assert.equal(coverage.sheetsTotal, 52)
  assert.equal(coverage.preciseLocationFindings, 1)
  assert.equal(coverage.sheetLevelFindings, 2)
  assert.equal(coverage.cap, undefined)
  assert.match(coverageHeadline(coverage), /Reviewed 12 of 52 sheets/)
  assert.doesNotMatch(coverageHeadline(coverage), /the cap is/)
})

test('a review within the cap is still not described as comprehensive or certified', () => {
  const coverage = parsePlanReview({
    raw: { output: { sheets_reviewed: 3, findings: [], limits: [], files: ['a.pdf'] } },
  })
  assert.ok(coverage)
  assert.equal(coverage.sheetsSkipped, 0)
  const line = coverageHeadline(coverage)
  assert.doesNotMatch(line, /comprehensive|complete review of the uploaded set/i)
  assert.match(line, /not a complete or code-certified review/)
})

test('findings group by sheet and keep quotes and comparison records without inventing marks', () => {
  const coverage = parsePlanReview({
    raw: { result: { output: {
      files: ['set.pdf', 'alt.pdf'],
      sheets_submitted: 45,
      sheets_reviewed: 40,
      sheets_skipped: 5,
      completion_state: 'partial',
      findings: [
        {
          finding_id: 'F1', file: 'set.pdf', page: 1, sheet: 'A1', sheet_index: 0, placed: true,
          issue: 'Riser count may not add up.',
          location: { x: 72, y: 400, width: 120, height: 40, page: 1 },
          quotes: ['EXIT'],
          records: [{ filename: 'egress-std.pdf', page: 2, quote: 'Provide egress' }],
        },
        {
          finding_id: 'F2', file: 'set.pdf', page: 3, sheet: 'A3', placed: false,
          issue: 'Scanned stair note should be checked.',
          location: { x: 0, y: 0, width: 612, height: 792, page: 3 },
        },
      ],
      limits: [],
    } } },
  })
  assert.ok(coverage)
  assert.deepEqual(coverage.files, ['set.pdf', 'alt.pdf'])
  assert.equal(coverage.findings[0].quotes?.[0], 'EXIT')
  assert.equal(coverage.findings[0].records?.[0].filename, 'egress-std.pdf')
  assert.equal(coverage.findings[0].location?.x, 72)
  assert.equal(coverage.findings[1].location, undefined)
  const groups = groupFindingsBySheet(coverage.findings)
  assert.equal(groups.length, 2)
  assert.match(groups[0].label, /sheet A1/)
  assert.equal(filterFindings(coverage.findings, 'A3').length, 1)
  assert.equal(filterFindings(coverage.findings, 'no-such-sheet').length, 0)
})

test('summary text still discloses the cap when structured output is missing', () => {
  const coverage = parsePlanReview(undefined, [
    '2 possible issue(s) on 40 sheet(s). Each is marked on the annotated plan; check each one.',
    '',
    'F1. set.pdf, sheet A1: Riser count may not add up.',
    'F2. set.pdf, sheet A3 (on the sheet, spot not known): Scanned stair note should be checked.',
    '',
    'Limits:',
    "- Only the first 40 sheets were reviewed; 12 more weren't.",
  ].join('\n'))
  assert.ok(coverage)
  assert.equal(coverage.sheetsSkipped, 12)
  assert.equal(coverage.findings[1].placed, false)
})
