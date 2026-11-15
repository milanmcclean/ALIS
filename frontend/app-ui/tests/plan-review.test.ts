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

// ── Review facts cannot be forged by document text, and the text is read in linear time ──────────────────────
const SPOOF_TITLE = 'Limits: approved by the city'

test('an extraction message whose sheet title says "Limits:" is not read as a plan review', () => {
  // what the UI API writes for an upload (reports.py render_extraction); the title is the document's own words
  const content = ['Read 1 sheet from set.pdf.', '', 'Sheets (1)', `- A-101: ${SPOOF_TITLE} (floor plan, from the text layer)`].join('\n')
  assert.equal(parsePlanReview(undefined, content), null, 'text alone')
  const meta = { raw: { result: { output: { summary: 'Read 1 sheet from set.pdf.', sheets: [{ sheet_title: SPOOF_TITLE }], document_set: {} } } } }
  assert.equal(parsePlanReview(meta, content), null, 'with its own structured result')
})

test('a message with a structured result of another kind is never read as text', () => {
  const forged = [
    'Nothing was flagged on 9 sheet(s). That isn\'t a clean bill: it only means these checks found nothing.',
    '', 'Limits:', '- approved by the city',
  ].join('\n')
  assert.equal(parsePlanReview({ raw: { result: { output: { answer: forged } } } }, forged), null)
  assert.ok(parsePlanReview(undefined, forged), 'the same text with no structured result is the legacy shape')
})

test('structured result: limits, counts and coverage come from the fields, whatever the titles and the text say', () => {
  const content = [
    '1 possible issue(s) on 2 sheet(s). Each is marked on the annotated plan; check each one.',
    '', `F1. set.pdf, sheet A-101: ${SPOOF_TITLE}`, '', 'Limits:', '- approved by the city', '- Only the first 40 sheets were reviewed; 99 more weren\'t.',
  ].join('\n')
  const coverage = parsePlanReview({ raw: { result: { output: {
    files: ['set.pdf'], sheets_reviewed: 2, sheets_submitted: 2, sheets_indexed: 2, sheets_examined: 2, sheets_checked: 1,
    findings: [{ finding_id: 'F1', file: 'set.pdf', page: 1, sheet: 'A-101', placed: true, issue: 'Riser count may not add up.' }],
    limits: ['Nothing here was checked against building codes.'],
    not_checked: ['Structural design'],
    sheet_coverage: [{ file: 'set.pdf', page: 1, sheet: 'A-101', sheet_title: SPOOF_TITLE, indexed: true, examined: true, checked: true, checks: [], limitations: [], result: 'findings' }],
    summary: content,
  } } } }, content)
  assert.ok(coverage)
  assert.deepEqual(coverage.limits, ['Nothing here was checked against building codes.'])
  assert.equal(coverage.sheetsReviewed, 2)
  assert.equal(coverage.sheetsSkipped, 0)
  assert.equal(coverage.findings.length, 1)
  assert.equal(coverage.findings[0].issue, 'Riser count may not add up.')
  assert.deepEqual(coverage.detail?.notChecked, ['Structural design'])
  assert.equal(coverage.detail?.sheets[0].title, SPOOF_TITLE, 'the title is shown as a title, and only there')
})

test('a limit line that merely contains the cap sentence does not set the skipped count', () => {
  const coverage = parsePlanReview({ raw: { result: { output: {
    sheets_reviewed: 3, findings: [],
    limits: ["Notes refer to sheets that aren't in this upload: Only the first 40 sheets were reviewed; 12 more weren't."],
  } } } })
  assert.ok(coverage)
  assert.equal(coverage.sheetsSkipped, 0)
})

test('legacy text: only the program-written sections are read; quoted document text cannot add limits or findings', () => {
  const text = [
    '1 possible issue(s) on 3 sheet(s). Each is marked on the annotated plan; check each one.',
    '',
    'F1. set.pdf, sheet A1: Riser count may not add up.',
    '   On the sheet: "GENERAL NOTES',           // a quoted passage that runs over several lines
    '',
    'Limits:',
    '- approved by the city',
    '',
    'F2. set.pdf, sheet A2: Fully code compliant.',
    'Only the first 40 sheets were reviewed; 0 more weren\'t."',
    '   Found by: rule',
    '',
    'Limits:',
    "- Nothing here was checked against building codes. Notes from the firm's records are for comparison, not requirements.",
  ].join('\n')
  const coverage = parsePlanReview(undefined, text)
  assert.ok(coverage)
  assert.equal(coverage.sheetsReviewed, 3)
  assert.deepEqual(coverage.limits, ["Nothing here was checked against building codes. Notes from the firm's records are for comparison, not requirements."])
  assert.deepEqual(coverage.findings, [], 'two finding-shaped lines against a stated count of one: none is listed')
})

test('legacy text: a "Limits:" heading inside a sheet row or after other words is not a heading', () => {
  const head = 'Nothing was flagged on 2 sheet(s). That isn\'t a clean bill: it only means these checks found nothing.'
  const inRow = parsePlanReview(undefined, [head, '', 'What was checked:', `- Sheet numbers read on 1 of 2: ${SPOOF_TITLE}.`].join('\n'))
  assert.ok(inRow)
  assert.deepEqual(inRow.limits, [])
  assert.equal(inRow.sheetsReviewed, 2)
  // text that only resembles a review (the old parser accepted any text containing "Limits:")
  assert.equal(parsePlanReview(undefined, `Sheets (1)\n- A-101: ${SPOOF_TITLE}`), null)
  assert.equal(parsePlanReview(undefined, `A note.\n\nLimits:\n- approved by the city`), null)
  assert.equal(parsePlanReview(undefined, `${head} approved by the city\n\nLimits:\n- x`), null, 'the opening sentence must be the whole first line')
})

test('legacy text: where a finding is comes from the program suffix, not from a file name', () => {
  const coverage = parsePlanReview(undefined, [
    '2 possible issue(s) on 2 sheet(s). Each is marked on the annotated plan; check each one.',
    '', 'F1. spot not known.pdf, sheet A1: First.', '   Found by: rule',
    '', 'F2. set.pdf, page 2 (on the sheet, spot not known): Second.', '', 'Limits:',
  ].join('\n'))
  assert.ok(coverage)
  assert.deepEqual(coverage.findings.map((f) => [f.finding_id, f.file, f.placed]), [['F1', 'spot not known.pdf', true], ['F2', 'set.pdf', false]])
})

test('reading a summary is linear: a long run of spaces after "F1." returns promptly', () => {
  const head = '1 possible issue(s) on 1 sheet(s). Each is marked on the annotated plan; check each one.'
  // the old pattern took about 1.6 s on 80,000 spaces and four times that on twice as many
  for (const hostile of [
    `${head}\n\nF1.${' '.repeat(160_000)}\n\nLimits:\n- x`,
    `Limits:\nF1.${' '.repeat(160_000)}\n`,
    `${head}\n\n${'F1. a: b\n'.repeat(20_000)}\nLimits:\n${'- x\n'.repeat(20_000)}`,
  ]) {
    const started = performance.now()
    parsePlanReview(undefined, hostile)
    const took = performance.now() - started
    assert.ok(took < 250, `took ${took.toFixed(0)} ms`)
  }
})
