// UI wiring for document upload. Run by build.sh with Node's own test runner: node --test tests/*.test.ts
import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { test } from 'node:test'
import {
  backoffMs, citationLabel, formatBytes, groupCitations, isAllowedUpload, isStoredUnreadUpload, mergeFresh, RESUMABLE_THRESHOLD, resumeKey,
  UPLOAD_STORED_UNREAD, UPLOAD_TYPES_LABEL,
  sendResumable, sendUpload, sha256Hex, sha256HexPortable, sheetCountLabel, stageLabel, transferLabel, unreadSheets,
  UploadError, uploadUrl, usesChunks, xhrResumableTransport, type ResumableInfo, type ResumableTransport, type ResumeStore,
  type XhrLike,
} from '../src/lib/uploads.ts'
import {
  CHECKLIST_MODE, PLAN_REVIEW_MODE, checklistBlocker, checklistInstruction, chosenChecklist, conversationHasDocuments, keepsConversation,
  readingDocuments, restoredModeId, loadDismissedExamples, saveDismissedExamples, visibleChecklists, onlyExamples,
} from '../src/lib/checklists.ts'

function fakeXhr(status: number, body: string, mode: 'load' | 'error' = 'load') {
  const calls: { headers: Record<string, string>; method?: string; url?: string; sent?: unknown } = { headers: {} }
  const xhr: XhrLike = {
    status, responseText: body,
    upload: { onprogress: null },
    onload: null, onerror: null, onabort: null,
    open(method, url) { calls.method = method; calls.url = url },
    setRequestHeader(k, v) { calls.headers[k] = v },
    send(b) {
      calls.sent = b
      xhr.upload.onprogress?.({ lengthComputable: true, loaded: 50, total: 100 })
      xhr.upload.onprogress?.({ lengthComputable: true, loaded: 100, total: 100 })
      queueMicrotask(() => (mode === 'load' ? xhr.onload?.() : xhr.onerror?.()))
    },
    abort() { xhr.onabort?.() },
  }
  return { xhr, calls }
}

test('only the allowed document types pass, in any case', () => {
  for (const n of ['a.pdf', 'A.PDF', 'b.dwg', 'c.DXF', 'd.png', 'e.jpg', 'f.jpeg', 'g.tif', 'h.tiff']) assert.ok(isAllowedUpload(n), n)
  for (const n of ['a.exe', 'a.pdf.exe', 'pdf', 'a.docx', '']) assert.ok(!isAllowedUpload(n), n)
  assert.equal(isStoredUnreadUpload('plan.dwg'), true)
  assert.equal(isStoredUnreadUpload('plan.pdf'), false)
  assert.match(UPLOAD_TYPES_LABEL, /PDF/)
  assert.doesNotMatch(UPLOAD_TYPES_LABEL, /DWG/)
  assert.match(UPLOAD_STORED_UNREAD, /stored, not read/)
})

test('the upload url encodes the name and carries the conversation', () => {
  assert.equal(uploadUrl('My File #2.pdf'), '/api/uploads?filename=My+File+%232.pdf')
  assert.equal(uploadUrl('a.pdf', 'conv-1'), '/api/uploads?filename=a.pdf&conversation_id=conv-1')
})

test('the file itself is the body, with the user token and transfer progress', async () => {
  const { xhr, calls } = fakeXhr(202, JSON.stringify({ job_id: 'doc-1', conversation_id: 'conv-1' }))
  const file = new Blob(['x'])
  const seen: number[] = []
  const { promise } = sendUpload<{ job_id: string }>({
    url: '/api/uploads?filename=a.pdf', file, token: 'user-token', onProgress: (f) => seen.push(f), makeXhr: () => xhr,
  })
  const ack = await promise
  assert.equal(ack.job_id, 'doc-1')
  assert.equal(calls.method, 'POST')
  assert.equal(calls.sent, file, 'the Blob goes through unread, not a FormData or a copy')
  assert.equal(calls.headers.Authorization, 'Bearer user-token')
  assert.deepEqual(seen, [0.5, 1])
})

test('a refusal surfaces the server message', async () => {
  const { xhr } = fakeXhr(415, JSON.stringify({ detail: 'Upload a PDF, DWG, DXF, PNG, JPEG, or TIFF.' }))
  const { promise } = sendUpload({ url: '/x', file: new Blob(['x']), token: null, onProgress: () => {}, makeXhr: () => xhr })
  await assert.rejects(promise, (e: Error & { status: number }) => e.status === 415 && e.message.startsWith('Upload a PDF'))
})

test('a dropped connection is reported, not swallowed', async () => {
  const { xhr } = fakeXhr(0, '', 'error')
  const { promise } = sendUpload({ url: '/x', file: new Blob(['x']), token: null, onProgress: () => {}, makeXhr: () => xhr })
  await assert.rejects(promise, /connection dropped/)
})

test('citations keep the upload and the organization records apart', () => {
  const g = groupCitations([
    { scope: 'session', filename: 'a.pdf', page: 2, sheet: 'A1.1', note: 'uploaded-document: a.pdf p.2 sheet A1.1' },
    { scope: 'curated', filename: 'old.pdf', relpath: 'Organization/old.pdf', note: 'retrieved-from-kb: Organization/old.pdf#chunk0' },
    { scope: 'session', filename: 'a.pdf', page: 5, sheet: 'A9.1', note: 'uploaded-document: a.pdf p.5 sheet A9.1 (OCR)' },
  ])
  assert.equal(g.session.length, 2)
  assert.equal(g.curated.length, 1)
  assert.equal(citationLabel(g.session[0]), 'a.pdf, sheet A1.1')
  assert.equal(citationLabel(g.session[1]), 'a.pdf, sheet A9.1 (read by OCR)')
  assert.equal(citationLabel(g.curated[0]), 'old.pdf')
  assert.deepEqual(groupCitations(null), { session: [], curated: [], unknown: [] })
  const mixed = JSON.parse('[{"scope":"session","filename":"a.pdf"},{"scope":"web","filename":"https://example"},{"scope":"curated","filename":"old.pdf"}]')
  const grouped = groupCitations(mixed)
  assert.deepEqual(grouped.session, [{ scope: 'session', filename: 'a.pdf' }])
  assert.deepEqual(grouped.curated, [{ scope: 'curated', filename: 'old.pdf' }])
  assert.equal(grouped.unknown.length, 1)
  assert.equal(citationLabel(grouped.unknown[0]), 'https://example')
  assert.doesNotMatch(citationLabel({ scope: 'other' }), /organization/i)
  assert.equal(citationLabel({ scope: 'other' }), 'Source not identified')
  assert.match(citationLabel({ scope: 'session', filename: 'gone.pdf', missing: true }), /source missing/)
  assert.match(citationLabel({ scope: 'curated', filename: 'old.pdf', status: 'expired' }), /source expired/)
  assert.match(citationLabel({ scope: 'session', filename: 'a.pdf', outside_session: true }), /outside this session/)
  assert.match(citationLabel({ scope: 'curated', filename: 'spec.pdf', unverified: true }), /unverified/)
  assert.match(citationLabel({ scope: 'session', filename: 'a.pdf', conflicting: true }), /conflicts with another source/)
})

test('progress labels say what is actually happening', () => {
  assert.equal(sheetCountLabel(3, 40), '3 of 40 sheets readable')
  assert.equal(sheetCountLabel(1, 1), '1 of 1 sheet readable')
  assert.equal(sheetCountLabel(0, null), 'Counting sheets')
  assert.match(stageLabel('waiting_for_gpu'), /heavy model/)
  assert.equal(stageLabel('nonsense'), 'Working')
  assert.equal(formatBytes(1536), '1.5 KB')
  assert.equal(formatBytes(5 * 1024 ** 3), '5.0 GB')
})

test('a saved thread keeps a send still in flight', () => {
  const saved = (id: string, content: string) => ({ id, role: 'user', content })
  const fresh = [saved('m1', 'Uploaded a.pdf'), saved('m2', 'What is the setback?')]
  const current = [
    saved('tmp-u-1', 'What is the setback?'),
    { id: 'tmp-a-1', role: 'assistant', content: '', pending: true },
    saved('m1', 'Uploaded a.pdf'),
  ]
  assert.deepEqual(mergeFresh(fresh, current).map((m) => m.id), ['m1', 'm2', 'tmp-a-1'])
})

test('unread sheets are picked out for the user', () => {
  const rows = [{ page: 1, state: 'indexed' }, { page: 2, state: 'unread', note: 'n' }, { page: 3, state: 'deferred', note: 'm' }]
  assert.deepEqual(unreadSheets(rows as never).map((r) => r.page), [2, 3])
})

// --- chunked, resumable upload, against a fake server ------------------------------------------

const CHUNK = 1000

function fakeFile(size: number, name = 'large.pdf') {
  const bytes = new Uint8Array(size).map((_, i) => i % 251)
  return Object.assign(new Blob([bytes]), { name, lastModified: 1234 })
}

function memoryStore(): ResumeStore & { map: Map<string, string> } {
  const map = new Map<string, string>()
  return { map, getItem: (k) => map.get(k) ?? null, setItem: (k, v) => { map.set(k, v) }, removeItem: (k) => { map.delete(k) } }
}

// Keeps what a real server would. `fail` may refuse or drop any call before it takes effect.
function fakeServer(total: number, fail: (op: string, offset?: number) => number | null = () => null) {
  const log: string[] = []
  const puts: { offset: number; size: number; sha256: string }[] = []
  const server = { received: 0, log, puts, discarded: [] as string[], exists: true, ackLost: false }
  const info = (): ResumableInfo => ({ upload_id: 'up-1', total, received: server.received, chunk_size: CHUNK })
  const gate = (op: string, offset?: number) => {
    log.push(op)
    const status = fail(op, offset)
    if (status !== null) throw new UploadError(status, `${op} failed with ${status}`)
  }
  const transport: ResumableTransport<{ job_id: string }> = {
    begin: async () => { gate('begin'); return info() },
    status: async () => {
      gate('status')
      if (!server.exists) throw new UploadError(404, 'no such upload')
      return info()
    },
    put: (_id, offset, chunk, sha256, onProgress) => ({
      abort: () => {},
      promise: (async () => {
        gate('put', offset)
        puts.push({ offset, size: chunk.size, sha256 })
        assert.equal(offset, server.received, 'always sends from where the server is')
        onProgress(chunk.size / 2)
        server.received += chunk.size
        if (server.ackLost) {
          server.ackLost = false
          throw new UploadError(0, 'the answer was lost')
        }
        return info()
      })(),
    }),
    complete: async () => { gate('complete'); return { job_id: 'doc-1' } },
    discard: async (id) => { log.push('discard'); server.discarded.push(id) },
  }
  return { server, transport }
}

test('only files above the threshold use the chunked path', () => {
  assert.equal(usesChunks(RESUMABLE_THRESHOLD), false)
  assert.equal(usesChunks(RESUMABLE_THRESHOLD + 1), true)
  assert.equal(RESUMABLE_THRESHOLD, 256 * 1024 ** 2)
})

test('a chunked upload sends one chunk at a time with its checksum, then completes and clears its record', async () => {
  const file = fakeFile(2500)
  const { server, transport } = fakeServer(2500)
  const store = memoryStore()
  const seen: number[] = []
  const ack = await sendResumable({ file, transport, store, onProgress: (f) => seen.push(f) }).promise
  assert.equal(ack.job_id, 'doc-1')
  assert.deepEqual(server.puts.map((p) => [p.offset, p.size]), [[0, 1000], [1000, 1000], [2000, 500]])
  const first = new Uint8Array(await file.slice(0, 1000).arrayBuffer())
  assert.equal(server.puts[0].sha256, createHash('sha256').update(first).digest('hex'))
  assert.deepEqual(server.log, ['begin', 'put', 'put', 'put', 'complete'])
  assert.equal(seen.at(-1), 1)
  assert.ok(seen.includes(0.2), 'progress moves inside a chunk')
  assert.equal(store.map.size, 0, 'nothing left to resume')
})

test('the upload id is kept while it runs, keyed by name, size, and date', async () => {
  const file = fakeFile(1500)
  const { transport } = fakeServer(1500)
  const store = memoryStore()
  let during: string | null = null
  await sendResumable({ file, transport, store, onProgress: () => { during ??= store.getItem(resumeKey(file)) } }).promise
  assert.equal(during, 'up-1')
  assert.equal(resumeKey(file), 'alis.upload.large.pdf|1500|1234')
})

test('a failed chunk is retried with backoff, showing reconnecting, after asking what arrived', async () => {
  let drops = 2
  const { server, transport } = fakeServer(2500, (op, offset) => (op === 'put' && offset === 1000 && drops-- > 0 ? 0 : null))
  const waits: number[] = []
  const states: boolean[] = []
  await sendResumable({
    file: fakeFile(2500), transport, store: memoryStore(), onProgress: () => {},
    onReconnecting: (r) => states.push(r), sleep: async (ms) => { waits.push(ms) },
  }).promise
  assert.deepEqual(waits, [1000, 2000])
  assert.deepEqual(states, [true, true, false])
  assert.deepEqual(server.log, ['begin', 'put', 'put', 'status', 'put', 'status', 'put', 'put', 'complete'])
  assert.equal(server.received, 2500)
})

test('backoff doubles up to a cap, and a label says reconnecting', () => {
  assert.deepEqual([1, 2, 3, 6, 20].map((n) => backoffMs(n)), [1000, 2000, 4000, 30000, 30000])
  assert.equal(transferLabel(0.5, true), 'Reconnecting · 50%')
  assert.equal(transferLabel(0.5), 'Sending to the compute node · 50%')
})

test('a chunk that arrived but whose answer was lost is not sent twice', async () => {
  const { server, transport } = fakeServer(2000)
  server.ackLost = true
  await sendResumable({ file: fakeFile(2000), transport, store: memoryStore(), onProgress: () => {}, sleep: async () => {} }).promise
  assert.deepEqual(server.puts.map((p) => p.offset), [0, 1000])
})

test('a refused offset (409) and a damaged chunk (422) are worked through by asking again', async () => {
  const faults = [409, 422]
  const { server, transport } = fakeServer(1000, (op) => (op === 'put' && faults.length ? faults.shift()! : null))
  await sendResumable({ file: fakeFile(1000), transport, store: memoryStore(), onProgress: () => {}, sleep: async () => {} }).promise
  assert.equal(server.received, 1000)
  assert.equal(server.log.filter((op) => op === 'status').length, 2)
})

test('giving up keeps the record, so selecting the file again continues', async () => {
  const file = fakeFile(3000)
  const store = memoryStore()
  const down = { now: false }
  const { server, transport } = fakeServer(3000, (op, offset) => {
    if (op === 'put' && offset === 1000) down.now = true
    return down.now ? 0 : null
  })
  const quick = { store, onProgress: () => {}, sleep: async () => {}, maxAttempts: 3 }
  await assert.rejects(sendResumable({ file, transport, ...quick }).promise, /Select the same file again/)
  assert.equal(store.getItem(resumeKey(file)), 'up-1')
  assert.equal(server.received, 1000)

  // the page reloads, and the same file is selected
  down.now = false
  const fresh = fakeServer(3000)
  fresh.server.received = 1000
  const seen: number[] = []
  await sendResumable({ file, transport: fresh.transport, ...quick, onProgress: (f) => seen.push(f) }).promise
  assert.equal(fresh.server.log[0], 'status', 'asks the server before sending anything')
  assert.ok(!fresh.server.log.includes('begin'), 'continues rather than restarts')
  assert.deepEqual(fresh.server.puts.map((p) => p.offset), [1000, 2000])
  assert.equal(seen[0], 1000 / 3000)
  assert.equal(store.getItem(resumeKey(file)), null)
})

test('a resume whose upload is gone from the server starts over', async () => {
  const file = fakeFile(1000)
  const store = memoryStore()
  store.setItem(resumeKey(file), 'up-swept')
  const { server, transport } = fakeServer(1000)
  server.exists = false
  await sendResumable({ file, transport, store, onProgress: () => {} }).promise
  assert.deepEqual(server.log, ['status', 'begin', 'put', 'complete'])
})

test('all bytes received but the answer to complete was lost: selecting the file again just completes', async () => {
  const file = fakeFile(1000)
  const store = memoryStore()
  store.setItem(resumeKey(file), 'up-1')
  const { server, transport } = fakeServer(1000)
  server.received = 1000
  await sendResumable({ file, transport, store, onProgress: () => {} }).promise
  assert.deepEqual(server.log, ['status', 'complete'])
})

test('a refusal is final: no retry, and the record goes when the server has dropped it', async () => {
  const file = fakeFile(1000)
  for (const [status, kept] of [[415, false], [413, false], [401, true], [507, true]] as const) {
    const store = memoryStore()
    const { server, transport } = fakeServer(1000, (op) => (op === 'put' ? status : null))
    await assert.rejects(sendResumable({ file, transport, store, onProgress: () => {} }).promise, (e: UploadError) => e.status === status)
    assert.equal(server.puts.length, 0)
    assert.equal(server.log.filter((op) => op === 'put').length, 1, `${status} is not retried`)
    assert.equal(store.getItem(resumeKey(file)) !== null, kept, `record after ${status}`)
  }
})

test('complete is retried after a dropped connection, but a whole-file mismatch is final', async () => {
  let drops = 1
  const dropped = fakeServer(1000, (op) => (op === 'complete' && drops-- > 0 ? 502 : null))
  await sendResumable({ file: fakeFile(1000), transport: dropped.transport, store: memoryStore(), onProgress: () => {}, sleep: async () => {} }).promise
  assert.equal(dropped.server.log.filter((op) => op === 'complete').length, 2)

  const store = memoryStore()
  const bad = fakeServer(1000, (op) => (op === 'complete' ? 422 : null))
  await assert.rejects(sendResumable({ file: fakeFile(1000), transport: bad.transport, store, onProgress: () => {} }).promise)
  assert.equal(bad.server.log.filter((op) => op === 'complete').length, 1)
  assert.equal(store.map.size, 0)
})

test('abort stops at once, tells the server, and forgets the upload', async () => {
  const file = fakeFile(3000)
  const store = memoryStore()
  const { server, transport } = fakeServer(3000)
  let aborted = false
  transport.put = (_id, offset, _chunk, _sha, _progress) => {
    server.log.push(`put ${offset}`)
    let rejectPut: (e: Error) => void = () => {}
    return {
      promise: new Promise<ResumableInfo>((_resolve, reject) => { rejectPut = reject }),
      abort: () => { aborted = true; rejectPut(new UploadError(0, 'Upload cancelled.')) },
    }
  }
  const sending = sendResumable({ file, transport, store, onProgress: () => {} })
  while (!server.log.includes('put 0')) await new Promise((r) => setTimeout(r, 1))
  sending.abort()
  await assert.rejects(sending.promise, /cancelled/)
  assert.equal(aborted, true)
  assert.deepEqual(server.discarded, ['up-1'])
  assert.equal(store.map.size, 0)
  assert.equal(server.log.filter((op) => op.startsWith('put')).length, 1)
})

test('abort during a backoff wait wakes it rather than waiting it out', async () => {
  const { server, transport } = fakeServer(1000, (op) => (op === 'put' ? 503 : null))
  const sending = sendResumable({ file: fakeFile(1000), transport, store: memoryStore(), onProgress: () => {}, sleep: () => new Promise(() => {}) })
  while (!server.log.includes('put')) await new Promise((r) => setTimeout(r, 1))
  await new Promise((r) => setTimeout(r, 1))
  sending.abort()
  await assert.rejects(sending.promise, /cancelled/)
  assert.deepEqual(server.discarded, ['up-1'])
})

test('storage that throws costs resumability, not the upload', async () => {
  const broken: ResumeStore = {
    getItem: () => { throw new Error('denied') },
    setItem: () => { throw new Error('denied') },
    removeItem: () => { throw new Error('denied') },
  }
  const { transport } = fakeServer(1000)
  const ack = await sendResumable({ file: fakeFile(1000), transport, store: broken, onProgress: () => {} }).promise
  assert.equal(ack.job_id, 'doc-1')
})

test('the same file selected twice at once is refused the second time', async () => {
  const file = fakeFile(1000)
  const { transport } = fakeServer(1000)
  const a = sendResumable({ file, transport, store: memoryStore(), onProgress: () => {} })
  const b = sendResumable({ file, transport, store: memoryStore(), onProgress: () => {} })
  await assert.rejects(b.promise, /already uploading/)
  await a.promise
})

test('the checksum works without crypto.subtle, which plain http does not have', async () => {
  const sizes = [0, 1, 55, 56, 63, 64, 65, 119, 120, 1000, 5 * 1024 ** 2 + 3]
  for (const size of sizes) {
    const data = new Uint8Array(size).map((_, i) => (i * 31) % 256)
    const want = createHash('sha256').update(data).digest('hex')
    assert.equal(await sha256HexPortable(data.buffer), want, `portable, ${size} bytes`)
    assert.equal(await sha256Hex(data.buffer), want, `subtle, ${size} bytes`)
  }
})

function recordingXhr(status: number, body: string) {
  const calls: { method?: string; url?: string; headers: Record<string, string>; sent?: unknown } = { headers: {} }
  const xhr: XhrLike = {
    status, responseText: body,
    upload: { onprogress: null },
    onload: null, onerror: null, onabort: null,
    open(method, url) { calls.method = method; calls.url = url },
    setRequestHeader(k, v) { calls.headers[k] = v },
    send(b) {
      calls.sent = b
      xhr.upload.onprogress?.({ lengthComputable: true, loaded: 7, total: 10 })
      queueMicrotask(() => xhr.onload?.())
    },
    abort() { xhr.onabort?.() },
  }
  return { xhr, calls }
}

test('the real transport sends the raw slice, the offset, the checksum, and the user token', async () => {
  const { xhr, calls } = recordingXhr(200, JSON.stringify({ upload_id: 'up-1', total: 10, received: 10, chunk_size: 10 }))
  const transport = xhrResumableTransport<unknown>({ token: 'user-token', makeXhr: () => xhr })
  const chunk = new Blob(['0123456789'])
  const loaded: number[] = []
  const info = await transport.put('up-1', 2000, chunk, 'abc', (n) => loaded.push(n)).promise
  assert.equal(info.received, 10)
  assert.equal(calls.method, 'PUT')
  assert.equal(calls.url, '/api/uploads/resumable/up-1?offset=2000')
  assert.equal(calls.sent, chunk, 'the Blob goes through unread')
  assert.equal(calls.headers['X-Chunk-SHA256'], 'abc')
  assert.equal(calls.headers.Authorization, 'Bearer user-token')
  assert.deepEqual(loaded, [7])
})

test('the real transport opens with the conversation, and completes on its own route', async () => {
  const opened = recordingXhr(201, JSON.stringify({ upload_id: 'up-1', total: 10, received: 0, chunk_size: 10 }))
  await xhrResumableTransport<unknown>({ token: null, conversationId: 'conv-1', makeXhr: () => opened.xhr }).begin('a.pdf', 10)
  assert.equal(opened.calls.url, '/api/uploads/resumable')
  assert.deepEqual(JSON.parse(String(opened.calls.sent)), { filename: 'a.pdf', total: 10, conversation_id: 'conv-1' })
  const done = recordingXhr(202, JSON.stringify({ job_id: 'doc-1' }))
  await xhrResumableTransport<unknown>({ token: null, makeXhr: () => done.xhr }).complete('up-1')
  assert.equal(done.calls.url, '/api/uploads/resumable/up-1/complete')
})

test('a connection that stops moving bytes is given up on, as a failure that can be retried', async () => {
  const { xhr } = recordingXhr(200, '{}')
  xhr.send = () => {} // bytes stop, and the socket never says so
  const transport = xhrResumableTransport<unknown>({ token: null, makeXhr: () => xhr, stallMs: 5 })
  await assert.rejects(transport.put('up-1', 0, new Blob(['x']), 'abc', () => {}).promise,
    (e: UploadError) => e.status === 0 && /stalled/.test(e.message))
})

// ---- the checklist flow -------------------------------------------------------------------------
const uploadMessage = { role: 'user' as const, meta: { mode: 'document_read', upload_id: 'up-1' } }
const question = { role: 'user' as const, meta: { mode: 'knowledge_qa' } }
const example = { checklist_id: 'example', title: 'Example review', example: true, requirements: 3, source: 'shipped' }
const own = { checklist_id: 'own', title: 'Own review', example: false, requirements: 5, source: 'deployment' }

test('only an upload message means a conversation has documents', () => {
  assert.equal(conversationHasDocuments([]), false)
  assert.equal(conversationHasDocuments([question]), false)
  assert.equal(conversationHasDocuments([{ role: 'assistant', meta: { upload_id: 'up-1' } }]), false)
  assert.equal(conversationHasDocuments([question, uploadMessage]), true)
})

test('an upload still going counts as reading for its own conversation only, and a failed one never does', () => {
  const base = { key: 'k', filename: 'a.pdf', size: 1, fraction: 1 }
  assert.equal(readingDocuments([], 'c1'), false)
  assert.equal(readingDocuments([{ ...base, phase: 'processing', conversationId: 'c1' }], 'c1'), true)
  assert.equal(readingDocuments([{ ...base, phase: 'processing', conversationId: 'c2' }], 'c1'), false)
  assert.equal(readingDocuments([{ ...base, phase: 'failed', conversationId: 'c1' }], 'c1'), false)
  assert.equal(readingDocuments([{ ...base, phase: 'done', conversationId: 'c1' }], 'c1'), false)
  assert.equal(readingDocuments([{ ...base, phase: 'sending' }], null), true, 'still sending, so it has no conversation yet')
})

test('a conversation that ran a checklist reopens there, and others keep their own mode', () => {
  assert.equal(restoredModeId('document_read', [{ meta: { mode: CHECKLIST_MODE } }]), CHECKLIST_MODE)
  assert.equal(restoredModeId('document_read', [{ meta: { mode: 'knowledge_qa' } }]), 'document_read')
  assert.equal(restoredModeId('research', []), 'research')
})

test('choosing the checklist capability keeps a conversation only if it has documents', () => {
  assert.equal(keepsConversation(CHECKLIST_MODE, [uploadMessage]), true)
  assert.equal(keepsConversation(CHECKLIST_MODE, [question]), false)
  assert.equal(keepsConversation('research', [uploadMessage]), false)
})

test('a sole REAL checklist is already chosen; a lone example is never forced; several wait for a choice', () => {
  assert.equal(chosenChecklist([], null), null)
  // A lone EXAMPLE is NOT force-selected — the user can start without it (no undismissable example).
  assert.equal(chosenChecklist([example], null), null)
  // A lone REAL org checklist is still auto-chosen (convenience preserved).
  assert.equal(chosenChecklist([own], null), own)
  assert.equal(chosenChecklist([own, example], null), null)
  // Explicitly selecting the example by id still works — it's a choice, not a default.
  assert.equal(chosenChecklist([own, example], 'example'), example)
  // A lone example explicitly selected by id is honored (explicit, not forced).
  assert.equal(chosenChecklist([example], 'example'), example)
  assert.equal(chosenChecklist([own, example], 'removed'), null)
})

test('example dismissal is user-specific, persistent, role-isolated, and never hides a real checklist', () => {
  // in-memory localStorage shim for the node test env
  const store: Record<string, string> = {}
  ;(globalThis as unknown as { localStorage: Storage }).localStorage = {
    getItem: (k: string) => (k in store ? store[k] : null),
    setItem: (k: string, v: string) => { store[k] = v },
    removeItem: (k: string) => { delete store[k] },
    clear: () => { for (const k of Object.keys(store)) delete store[k] },
    key: () => null, length: 0,
  } as unknown as Storage

  // start with nothing dismissed
  assert.deepEqual(loadDismissedExamples('alice'), [])
  // dismiss the example for alice; it persists for alice only
  saveDismissedExamples('alice', ['example'])
  assert.deepEqual(loadDismissedExamples('alice'), ['example'])
  assert.deepEqual(loadDismissedExamples('bob'), [], 'role isolation: bob is unaffected by alice’s dismissal')
  // a null/absent user never reads or writes a dismissal
  assert.deepEqual(loadDismissedExamples(null), [])

  // visibleChecklists hides a dismissed EXAMPLE but never a real checklist
  assert.deepEqual(visibleChecklists([own, example], ['example']).map((c) => c.checklist_id), ['own'])
  assert.deepEqual(visibleChecklists([own, example], []).map((c) => c.checklist_id), ['own', 'example'])
  assert.deepEqual(visibleChecklists([own], ['own']).map((c) => c.checklist_id), ['own'],
    'a real checklist is never hidden even if its id is in the dismissed set')

  // after dismissing the only example, the start-without-example state holds: no checklist is chosen
  const visible = visibleChecklists([example], ['example'])
  assert.equal(chosenChecklist(visible, null), null)
  // onlyExamples drives the explicit "start without an example" affordance
  assert.equal(onlyExamples([example]), true)
  assert.equal(onlyExamples([own, example]), false)
  assert.equal(onlyExamples([]), false)
})

test('run stays blocked until there is a checklist and fully read documents', () => {
  assert.equal(checklistBlocker({ checklist: null, hasDocuments: true, reading: false }), 'Choose a checklist.')
  assert.match(checklistBlocker({ checklist: example, hasDocuments: false, reading: false }) ?? '', /Upload/)
  assert.match(checklistBlocker({ checklist: example, hasDocuments: true, reading: true }) ?? '', /read/)
  assert.match(checklistBlocker({ checklist: example, hasDocuments: false, reading: true }) ?? '', /read/, 'a first upload still arriving')
  assert.equal(checklistBlocker({ checklist: example, hasDocuments: true, reading: false }), null)
})

test('the instruction names the checklist', () => {
  assert.equal(checklistInstruction(example), "Check this conversation's documents against: Example review.")
})

test('the same file in another conversation is a new upload, not a resume', () => {
  const file = { name: 'a.pdf', size: 10, lastModified: 5 }
  assert.notEqual(resumeKey(file, 'c1'), resumeKey(file, 'c2'))
  assert.equal(resumeKey(file, 'c1'), resumeKey(file, 'c1'))
})

test('an upload still sending blocks a checklist only where it started', () => {
  const base = { key: 'k', filename: 'a.pdf', size: 1, fraction: 0, phase: 'sending' as const }
  assert.equal(readingDocuments([{ ...base, startedIn: 'c1' }], 'c1'), true)
  assert.equal(readingDocuments([{ ...base, startedIn: 'c1' }], 'c2'), false)
  assert.equal(readingDocuments([{ ...base, startedIn: null }], 'c2'), false)
})

test('a plan review keeps its conversation and reopens on itself', () => {
  const docs = [{ role: 'user' as const, meta: { upload_id: 'up-1' } }]
  assert.equal(keepsConversation(PLAN_REVIEW_MODE, docs), true)
  assert.equal(keepsConversation(PLAN_REVIEW_MODE, []), false)
  assert.equal(keepsConversation('research', docs), false)
  assert.equal(restoredModeId('document_read', [{ meta: { mode: PLAN_REVIEW_MODE } }]), PLAN_REVIEW_MODE)
  assert.equal(restoredModeId('document_read', [{ meta: { mode: CHECKLIST_MODE } }]), CHECKLIST_MODE)
  assert.equal(restoredModeId('knowledge_qa', [{ meta: {} }]), 'knowledge_qa')
})
