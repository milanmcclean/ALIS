// Workspace identity, starter lifecycle, upload placement and evidence shaping. Run with: node --test tests/workspace.test.ts
import assert from 'node:assert/strict'
import { test } from 'node:test'
import {
  cleanedSearch, isConversationId, isKnownCapability, KNOWN_CAPABILITIES, conversationCapability, conversationChecklistId, forgetWorkspace, HOME_SURFACE, loadWorkspaceRecords, parseRoute, placeUploads,
  rememberWorkspace, routeSearch, sameRoute, STARTERS, startersShown, staysInConversation, visibleStarters, workspaceRecord,
} from '../src/lib/workspace.ts'
import { answerEvidence, attachmentStatus, evidenceSummary, parseAttachment, sheetRowLabel } from '../src/lib/evidence.ts'
import { coverageLine, exportLabel, parsePlanReview } from '../src/lib/plan-review.ts'
import { CHECKLIST_MODE, PLAN_REVIEW_MODE } from '../src/lib/checklists.ts'
import { uploadUrl, xhrResumableTransport, type XhrLike } from '../src/lib/uploads.ts'

function memoryStore(initial: Record<string, string> = {}) {
  const data = { ...initial }
  return { data, getItem: (k: string) => (k in data ? data[k] : null), setItem: (k: string, v: string) => { data[k] = v } }
}

test('the address names one workspace, and round-trips', () => {
  assert.deepEqual(parseRoute(''), { kind: 'home' })
  assert.deepEqual(parseRoute('?c=conv-12ab'), { kind: 'conversation', id: 'conv-12ab' })
  assert.deepEqual(parseRoute('?capability=plan_review'), { kind: 'capability', id: 'plan_review' })
  assert.deepEqual(parseRoute('?c=conv-1&capability=research'), { kind: 'conversation', id: 'conv-1' }, 'a conversation wins: it has its own capability')
  for (const route of [{ kind: 'home' }, { kind: 'capability', id: 'research' }, { kind: 'conversation', id: 'conv-9' }] as const) {
    assert.deepEqual(parseRoute(routeSearch(route)), route)
  }
  assert.equal(routeSearch({ kind: 'home' }, '?c=conv-1'), '', 'going home clears the conversation from the address')
  assert.equal(routeSearch({ kind: 'capability', id: 'research' }, '?c=conv-1&debug=1'), '?debug=1&capability=research', 'other parameters are kept')
})

test('an address that is not a plain id is ignored, not trusted', () => {
  assert.deepEqual(parseRoute('?c=../../etc/passwd'), { kind: 'home' })
  assert.deepEqual(parseRoute('?c=%3Cscript%3E'), { kind: 'home' })
  assert.deepEqual(parseRoute(`?capability=${'x'.repeat(81)}`), { kind: 'home' })
})

test('a conversation address must have the shape the server mints; dots and other ids name nothing', () => {
  assert.deepEqual(parseRoute('?c=conv-0123456789abcdef'), { kind: 'conversation', id: 'conv-0123456789abcdef' }, 'store.py _uid("conv")')
  for (const bad of ['.', '..', '...', 'conv-', 'conv-..', 'conv-1.2', 'conv-1/2', 'conv-1:2', 'conv-1_2', 'CONV-1', 'msg-0123456789abcdef',
    'job-1', 'conversations', ' conv-1', 'conv-1 ', `conv-${'a'.repeat(33)}`, 'conv-é', '']) {
    assert.deepEqual(parseRoute(`?c=${encodeURIComponent(bad)}`), { kind: 'home' }, JSON.stringify(bad))
    assert.equal(isConversationId(bad), false, JSON.stringify(bad))
  }
  assert.deepEqual(parseRoute('?c=..&capability=research'), { kind: 'capability', id: 'research' }, 'a malformed id does not hide a real capability')
})

test('a capability address must name a capability this build knows', () => {
  for (const id of KNOWN_CAPABILITIES) assert.deepEqual(parseRoute(`?capability=${id}`), { kind: 'capability', id })
  for (const bad of ['.', '..', 'zzz', 'Plan_Review', 'plan_review ', 'plan-review', 'admin', '__proto__', 'constructor', 'toString']) {
    assert.deepEqual(parseRoute(`?capability=${encodeURIComponent(bad)}`), { kind: 'home' }, JSON.stringify(bad))
    assert.equal(isKnownCapability(bad), false, JSON.stringify(bad))
  }
})

test('what names no workspace is dropped from the address; a clean address is left alone', () => {
  assert.equal(cleanedSearch(''), null)
  assert.equal(cleanedSearch('?c=conv-12ab'), null)
  assert.equal(cleanedSearch('?capability=plan_review&debug=1'), null)
  assert.equal(cleanedSearch('?debug=1'), null)
  assert.equal(cleanedSearch('?c=.'), '')
  assert.equal(cleanedSearch('?c=..'), '')
  assert.equal(cleanedSearch('?capability=zzz'), '')
  assert.equal(cleanedSearch('?c=..&debug=1'), '?debug=1', 'other parameters are kept')
  assert.equal(cleanedSearch('?c=..&capability=research'), '?capability=research')
  assert.equal(cleanedSearch('?c=conv-1&capability=zzz'), '?c=conv-1')
  assert.equal(cleanedSearch('?c=conv-1&capability=research'), '?c=conv-1', 'a conversation has its own capability')
  assert.equal(cleanedSearch('?c=..&c=conv-1'), '', 'the first value is the one read; a repeated parameter is dropped')
  for (const dirty of ['?c=.', '?capability=zzz', '?c=..&capability=research', '?c=conv-1&capability=zzz']) {
    assert.equal(cleanedSearch(cleanedSearch(dirty) as string), null, `${dirty} is clean after one pass`)
  }
})

test('routes compare by kind and id', () => {
  assert.equal(sameRoute({ kind: 'home' }, { kind: 'home' }), true)
  assert.equal(sameRoute({ kind: 'conversation', id: 'a' }, { kind: 'conversation', id: 'a' }), true)
  assert.equal(sameRoute({ kind: 'conversation', id: 'a' }, { kind: 'conversation', id: 'b' }), false)
  assert.equal(sameRoute({ kind: 'conversation', id: 'a' }, { kind: 'capability', id: 'a' }), false)
})

test('choosing a capability keeps the open conversation only when it is that capability’s own', () => {
  assert.equal(staysInConversation('conv-1', CHECKLIST_MODE, CHECKLIST_MODE), true)
  // a Checklist Drafting conversation is open and Plan Review is chosen
  assert.equal(staysInConversation('conv-1', CHECKLIST_MODE, PLAN_REVIEW_MODE), false)
  assert.equal(staysInConversation('conv-1', 'document_read', CHECKLIST_MODE), false, 'documents uploaded elsewhere are not carried in')
  assert.equal(staysInConversation('conv-1', null, 'research'), false)
  assert.equal(staysInConversation(null, 'research', 'research'), false, 'no conversation is open')
})

test('a conversation’s capability: the server’s record, a run in its messages, then this browser for an upload-created one', () => {
  assert.equal(conversationCapability('knowledge_qa', []), 'knowledge_qa')
  assert.equal(conversationCapability('document_read', [{ meta: { mode: CHECKLIST_MODE } }]), CHECKLIST_MODE, 'a run wins')
  assert.equal(conversationCapability('document_read', [{ meta: { mode: 'document_read' } }], CHECKLIST_MODE), CHECKLIST_MODE,
    'an upload made from Checklist Drafting is stored as document_read by the server; the remembered capability restores it')
  assert.equal(conversationCapability('document_read', [{ meta: { mode: PLAN_REVIEW_MODE } }], CHECKLIST_MODE), PLAN_REVIEW_MODE,
    'the server’s evidence beats what the browser remembered')
  assert.equal(conversationCapability('research', [], CHECKLIST_MODE), 'research', 'the remembered capability never overrides a specific server mode')
  assert.equal(conversationCapability('document_read', [], '<img onerror=x>'), 'document_read', 'a malformed remembered value is ignored')
  assert.equal(conversationCapability('document_read', [], null), 'document_read')
})

test('a conversation reopens with the checklist it last ran', () => {
  assert.equal(conversationChecklistId([]), null)
  assert.equal(conversationChecklistId([
    { role: 'user', meta: { mode: CHECKLIST_MODE, checklist_id: 'first' } },
    { role: 'assistant', meta: {} },
    { role: 'user', meta: { mode: CHECKLIST_MODE, checklist_id: 'second' } },
    { role: 'user', meta: { mode: CHECKLIST_MODE } },
  ]), 'second')
})

test('what the browser remembers is per account, bounded, and forgettable', () => {
  const store = memoryStore()
  rememberWorkspace('ann', 'conv-1', { capability: CHECKLIST_MODE }, store)
  rememberWorkspace('ann', 'conv-1', { checklistId: 'lv' }, store)
  assert.deepEqual(workspaceRecord('ann', 'conv-1', store), { capability: CHECKLIST_MODE, checklistId: 'lv' })
  assert.equal(workspaceRecord('ben', 'conv-1', store), null, 'another account sees nothing')
  assert.equal(workspaceRecord(null, 'conv-1', store), null)
  for (let i = 0; i < 320; i++) rememberWorkspace('ann', `conv-x${i}`, { capability: 'research' }, store)
  const all = loadWorkspaceRecords('ann', store)
  assert.equal(Object.keys(all).length, 300)
  assert.equal('conv-1' in all, false, 'the oldest fall off')
  assert.equal('conv-x319' in all, true)
  forgetWorkspace('ann', 'conv-x319', store)
  assert.equal(workspaceRecord('ann', 'conv-x319', store), null)
  forgetWorkspace('ann', '*', store)
  assert.deepEqual(loadWorkspaceRecords('ann', store), {})
  rememberWorkspace('ann', '../bad id', { capability: 'research' }, store)
  assert.deepEqual(loadWorkspaceRecords('ann', store), {})
})

test('damaged or missing storage reads as nothing remembered', () => {
  assert.deepEqual(loadWorkspaceRecords('ann', memoryStore({ 'alis.workspaces.ann': '{not json' })), {})
  assert.deepEqual(loadWorkspaceRecords('ann', memoryStore({ 'alis.workspaces.ann': '[1,2]' })), {})
  assert.deepEqual(loadWorkspaceRecords('ann', null), {})
  rememberWorkspace('ann', 'conv-1', { capability: 'research' }, null) // must not throw
})

test('starters show only in an empty workspace, and go the moment real work begins', () => {
  const empty = { ready: true, conversationId: null, messages: 0, uploads: 0, draft: '' }
  assert.equal(startersShown(empty), true)
  assert.equal(startersShown({ ...empty, draft: '   ' }), true, 'whitespace is not work')
  assert.equal(startersShown({ ...empty, draft: 'W' }), false, 'typing')
  assert.equal(startersShown({ ...empty, uploads: 1 }), false, 'an upload has started')
  assert.equal(startersShown({ ...empty, messages: 2 }), false, 'a message is on screen')
  assert.equal(startersShown({ ...empty, conversationId: 'conv-1' }), false, 'a conversation exists')
  assert.equal(startersShown({ ...empty, ready: false }), false, 'saved dismissals not known yet, so nothing flashes')
})

test('each starter can be dismissed on its own, per surface, and the ids fit the server’s setting', () => {
  assert.equal(visibleStarters('knowledge_qa', []).length, 3)
  assert.equal(visibleStarters('research', []).length, 3)
  assert.equal(visibleStarters(HOME_SURFACE, []).length, 4)
  for (const none of [CHECKLIST_MODE, PLAN_REVIEW_MODE, 'document_read']) assert.deepEqual(visibleStarters(none, []), [])
  const first = STARTERS.knowledge_qa[0].id
  assert.deepEqual(visibleStarters('knowledge_qa', [first]).map((s) => s.id), STARTERS.knowledge_qa.slice(1).map((s) => s.id))
  assert.equal(visibleStarters('research', [first]).length, 3, 'a dismissal in one capability leaves the others alone')
  const ids = Object.values(STARTERS).flat().map((s) => s.id)
  assert.equal(new Set(ids).size, ids.length, 'ids are unique across surfaces')
  for (const id of ids) assert.ok(id.length > 0 && id.length <= 80 && /\.v\d+$/.test(id), `${id} is versioned and within the 80-character setting limit`)
  // the home ids that users have already dismissed in production must not change
  assert.deepEqual(STARTERS[HOME_SURFACE].map((s) => s.id), ['checklist.v1', 'extract.v1', 'knowledge.v1', 'plan.v1'])
})

test('an upload’s card sits with its upload, and gives way to the result', () => {
  const messages = [
    { id: 'm1', role: 'user' as const, meta: { upload_id: 'up-1' } },
    { id: 'm2', role: 'assistant' as const, meta: { job_id: 'job-1' } },
    { id: 'm3', role: 'user' as const, meta: { upload_id: 'up-2' } },
    { id: 'm4', role: 'user' as const, meta: {} },
    { id: 'm5', role: 'assistant' as const, meta: { job_id: 'job-9' } },
  ]
  const done = { key: 'a', phase: 'done' as const, jobId: 'job-1', uploadId: 'up-1' }
  const reading = { key: 'b', phase: 'processing' as const, jobId: 'job-2', uploadId: 'up-2' }
  const sending = { key: 'c', phase: 'sending' as const }
  const failedEarly = { key: 'd', phase: 'failed' as const }
  const failedLate = { key: 'e', phase: 'failed' as const, jobId: 'job-1', uploadId: 'up-1' }
  const placed = placeUploads(messages, [done, reading, sending, failedEarly, failedLate])
  assert.deepEqual(placed.byMessage.get('m3'), [reading], 'progress shows under its own "Uploaded" message, above later turns')
  assert.deepEqual(placed.byMessage.get('m1'), [failedLate], 'a failure stays with its upload')
  assert.equal([...placed.byMessage.values()].flat().includes(done), false, 'a finished upload is not re-rendered: its result message stands for it')
  assert.deepEqual(placed.loose, [sending, failedEarly], 'no message yet: it is the newest thing')
  assert.equal(placed.byMessage.has('m5'), false, 'nothing is attached to the newest answer')
  // a finished upload whose result has not reached the conversation yet keeps its card
  assert.deepEqual(placeUploads(messages.slice(2), [{ key: 'f', phase: 'done' as const, jobId: 'job-2', uploadId: 'up-2' }]).byMessage.get('m3')?.length, 1)
})

const note = (n: number) => `uploaded-document: set.pdf p.${n} sheet A${n}`
const cite = (n: number, scope = 'session') => ({ scope, filename: 'set.pdf', page: n, sheet: `A${n}`, note: note(n) })

test('evidence: passages the answer quotes are cited, the rest were retrieved', () => {
  const e = answerEvidence(`Riser is 25 ft [src: ${note(1)}]. Rack room [src: ${note(2)}]`, [cite(1), cite(2), cite(3), { scope: 'curated', filename: 'std.pdf', note: 'retrieved-from-kb: std.pdf#chunk4' }])
  assert.equal(e.attributable, true)
  assert.deepEqual(e.cited.map((c) => c.sheet), ['A1', 'A2'])
  assert.deepEqual(e.retrieved.map((c) => c.filename), ['set.pdf', 'std.pdf'])
  assert.equal(evidenceSummary(e), '2 cited · 2 retrieved, not cited')
})

test('evidence: when the answer quotes none, nothing is claimed about which were used', () => {
  const e = answerEvidence('Riser is 25 ft.', [cite(1), cite(2)])
  assert.equal(e.attributable, false)
  assert.equal(e.cited.length, 0)
  assert.equal(e.retrieved.length, 2)
  assert.equal(evidenceSummary(e), '2 passages retrieved')
  assert.equal(evidenceSummary(answerEvidence('x', [cite(1)])), '1 passage retrieved')
})

test('evidence: a short or missing note never counts as quoted', () => {
  const e = answerEvidence('a note', [{ scope: 'session', note: 'a' }, { scope: 'session', note: null }, { scope: 'session' }])
  assert.equal(e.attributable, false)
  assert.equal(e.retrieved.length, 3)
})

test('evidence: a not-found answer reports what was searched', () => {
  const raw = { result: { output: { answer: 'nothing', citations: [], searched: [note(1), note(2), '', 7] } } }
  const e = answerEvidence('nothing', [], raw)
  assert.deepEqual(e.searched, [note(1), note(2)])
  assert.equal(evidenceSummary(e), '2 passages searched, none answered this')
  assert.deepEqual(answerEvidence('x', null, { result: null }).searched, [])
  assert.deepEqual(answerEvidence('x', undefined, 'not an object').searched, [])
  assert.equal(evidenceSummary(answerEvidence('x', null)), '')
})

test('an upload’s extraction becomes a compact attachment; any other result does not', () => {
  const sheet = (page: number, state = 'indexed', method = 'text') => ({ page, sheet_number: `A-${page}`, sheet_title: `Level ${page}`, state, method })
  const raw = { result: { output: {
    summary: 'Read 3 of 4 sheets from set.pdf.', filename: 'set.pdf',
    sheets: [sheet(1), sheet(2, 'indexed', 'ocr'), sheet(3), sheet(4, 'unread')],
    document_set: { sheets: [{ spaces: [{}, {}], callouts: [{}] }, { spaces: [], callouts: [{}, {}] }, {}] },
  } } }
  const a = parseAttachment(raw)
  assert.ok(a)
  assert.deepEqual([a.filename, a.total, a.indexed, a.unread, a.byOcr, a.spaces, a.callouts], ['set.pdf', 4, 3, 1, 1, 2, 3])
  assert.equal(attachmentStatus(a), '3 of 4 sheets indexed · 1 not read · 1 read by OCR')
  assert.equal(attachmentStatus({ ...a, total: 1, indexed: 1, unread: 0, byOcr: 0 }), '1 of 1 sheet indexed')
  assert.equal(attachmentStatus({ ...a, total: 0, indexed: 0, unread: 0, byOcr: 0 }), 'No sheets were read')
  assert.equal(parseAttachment({ result: { output: { answer: 'text', citations: [] } } }), null, 'an answer')
  assert.equal(parseAttachment({ result: { output: { sheets: [] } } }), null, 'sheets without a document set is not an extraction')
  assert.equal(parseAttachment({ result: { output: 'Heard: Uploaded set.pdf' } }), null)
  assert.equal(parseAttachment(null), null)
  assert.equal(parseAttachment({ result: { output: { sheets: [], document_set: null, summary: '  ' } } })?.summary, null)
})

test('a capability the server recorded is the authority; without one the older rules stand', () => {
  assert.equal(conversationCapability(CHECKLIST_MODE, [], null, CHECKLIST_MODE), CHECKLIST_MODE)
  assert.equal(conversationCapability('document_read', [{ meta: { mode: PLAN_REVIEW_MODE } }], 'research', CHECKLIST_MODE), CHECKLIST_MODE)
  assert.equal(conversationCapability('document_read', [], CHECKLIST_MODE, null), CHECKLIST_MODE, 'null: an older conversation')
  assert.equal(conversationCapability('document_read', [], CHECKLIST_MODE, undefined), CHECKLIST_MODE, 'absent: an older server')
  assert.equal(conversationCapability('research', [], null, '<bad value>'), 'research')
})

test('an upload declares its capability only when it creates the conversation', () => {
  assert.equal(uploadUrl('a.pdf', null, CHECKLIST_MODE), '/api/uploads?filename=a.pdf&capability=checklist_draft')
  assert.equal(uploadUrl('a.pdf', 'conv-1', CHECKLIST_MODE), '/api/uploads?filename=a.pdf&conversation_id=conv-1')
  assert.equal(uploadUrl('a.pdf', null, null), '/api/uploads?filename=a.pdf', 'the neutral home declares none')
  const begin = (opts: { conversationId?: string | null; capability?: string | null }) => {
    let sent = ''
    const xhr: XhrLike = {
      status: 201, responseText: '{}', upload: { onprogress: null }, onload: null, onerror: null, onabort: null, ontimeout: null,
      open() {}, setRequestHeader() {}, abort() {},
      send(body: unknown) { sent = String(body); queueMicrotask(() => xhr.onload?.()) },
    } as unknown as XhrLike
    return xhrResumableTransport<unknown>({ token: 't', makeXhr: () => xhr, ...opts }).begin('big.pdf', 10).then(() => JSON.parse(sent))
  }
  return Promise.all([
    begin({ capability: PLAN_REVIEW_MODE }).then((b) => assert.deepEqual(b, { filename: 'big.pdf', total: 10, conversation_id: null, capability: PLAN_REVIEW_MODE })),
    begin({ conversationId: 'conv-1', capability: PLAN_REVIEW_MODE }).then((b) => assert.deepEqual(b, { filename: 'big.pdf', total: 10, conversation_id: 'conv-1' })),
    begin({}).then((b) => assert.deepEqual(b, { filename: 'big.pdf', total: 10, conversation_id: null })),
  ])
})

test('upload rows: a flagged count is explained when the compute node explains it, and absent otherwise', () => {
  const row = (page: number, extra: object = {}) => ({ page, sheet_number: `p${page}`, sheet_title: null, sheet_type: 'other', state: 'indexed', method: 'text', ...extra })
  const flag = { code: 'no_fields_text_page', message: 'Text was read, with nothing to list.' }
  const newer = parseAttachment({ result: { output: {
    summary: 's', sheets: [row(1, { page_kind: 'text', identified: false, flags: [flag] }), row(2, { page_kind: 'text', identified: false, flags: [flag] })],
    document_set: { sheets: [] }, flagged: { count: 2, meaning: 'Flagged counts sheets where the read was limited.', by_reason: {}, sheets: [] },
  } } })
  assert.ok(newer?.flagged)
  assert.equal(newer.flagged.count, 2)
  assert.match(newer.flagged.meaning ?? '', /read was limited/)
  assert.deepEqual(newer.flagged.reasons, [{ where: 'Page 1', message: flag.message }, { where: 'Page 2', message: flag.message }])
  assert.equal(attachmentStatus(newer), '2 of 2 sheets indexed · 2 flagged')
  const older = parseAttachment({ result: { output: { summary: 's', sheets: [row(1)], document_set: { sheets: [] } } } })
  assert.equal(older?.flagged, null)
  assert.equal(attachmentStatus(older!), '1 of 1 sheet indexed', 'an older result shows no flagged figure')
  assert.equal(parseAttachment({ result: { output: { sheets: [row(1)], document_set: {}, flagged: { count: 0 } } } })?.flagged?.count, 0)
})

test('a prose page is a text page; an older row reads as it always did', () => {
  assert.deepEqual(sheetRowLabel({ page: 3, sheet_number: 'p3', sheet_title: null, sheet_type: 'other', state: 'indexed', page_kind: 'text', identified: false }), { number: 'Page 3', title: 'text page' })
  assert.deepEqual(sheetRowLabel({ page: 3, sheet_number: 'p3', sheet_title: null, sheet_type: 'other', state: 'indexed' }), { number: 'p3', title: 'other' })
  assert.deepEqual(sheetRowLabel({ page: 1, sheet_number: 'A100', sheet_title: 'Site plan', state: 'indexed', page_kind: 'drawing', identified: true }), { number: 'A100', title: 'Site plan' })
})

const reviewMeta = (extra: object) => ({ raw: { result: { output: { sheets_reviewed: 3, findings: [], limits: [], ...extra } } } })

test('plan review: an older result has no coverage detail and keeps its download label', () => {
  const c = parsePlanReview(reviewMeta({}))
  assert.ok(c)
  assert.equal(c.detail, undefined)
  assert.equal(coverageLine(c), null)
  assert.equal(exportLabel(c.detail), 'Download the annotated plan (PDF)')
})

test('plan review: coverage counts, per-sheet records, what was not checked, and only a count of discarded suggestions', () => {
  const c = parsePlanReview(reviewMeta({
    sheets_indexed: 13, sheets_examined: 13, sheets_checked: 0, export_kind: 'report_only', annotations_added: 0,
    not_checked: ['Building codes are not checked.', ''], rejected_candidates_count: 3,
    rejected_candidates: [{ claim: 'never shown' }],
    sheet_coverage: [
      { sheet_index: 0, file: 'a.pdf', page: 1, sheet: 'A100', sheet_title: 'Site', category: 'unknown', extraction_method: 'text_layer', indexed: true, examined: true, checked: false, result: 'partly_checked', limitations: ['x'],
        checks: [{ check: 'vision_read', label: 'Visual read', status: 'failed', reason: 'no model' }, 'junk'] },
      { sheet_index: 1, file: 'a.pdf', page: 2, indexed: null }, 'junk',
    ],
  }))
  assert.ok(c?.detail)
  assert.equal(coverageLine(c), '13 indexed · 13 examined · 0 fully checked · 0 findings')
  assert.equal(c.detail.sheets.length, 2)
  assert.deepEqual(c.detail.sheets[0].checks, [{ label: 'Visual read', status: 'failed', examined: 0, findings: 0, reason: 'no model' }])
  assert.equal(c.detail.sheets[0].category, undefined, '"unknown" is not shown as a category')
  assert.equal(c.detail.sheets[1].indexed, null)
  assert.equal(c.detail.sheets[1].result, 'not_reviewed')
  assert.deepEqual(c.detail.notChecked, ['Building codes are not checked.'])
  assert.equal(c.detail.discarded, 3)
  assert.equal(JSON.stringify(c).includes('never shown'), false, 'rejected candidates themselves are never carried to the screen')
})

test('plan review: the download is called an annotated plan only when marks were added', () => {
  const label = (extra: object) => exportLabel(parsePlanReview(reviewMeta(extra))?.detail)
  assert.equal(label({ export_kind: 'report_only', annotations_added: 0 }), 'Download review report (PDF)')
  assert.equal(label({ export_kind: 'annotated_plan', annotations_added: 2 }), 'Download annotated plan (PDF)')
  assert.equal(label({ export_kind: 'annotated_plan', annotations_added: 0 }), 'Download review report (PDF)')
  assert.equal(label({ export_kind: 'report_with_clean_copy', annotations_added: 0 }), 'Download review report with unmarked sheets (PDF)')
  assert.equal(label({ export_kind: 'something_new' }), 'Download review report (PDF)', 'an unknown kind never claims annotation')
})
