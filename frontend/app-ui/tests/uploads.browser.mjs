// MOCKED Playwright coverage of upload cards: in-progress sheets, a refused send,
// cancel, and recovery after reload via the conversation's active upload.
// Does not start the BFF. Labeled MOCKED: this is not production verification.
import { chromium } from 'playwright'
import assert from 'node:assert/strict'

const URL = process.env.ALIS_UI_URL || 'http://127.0.0.1:4174'
const NOW = Math.floor(Date.now() / 1000)

function json(route, status, body) {
  return route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) })
}

function user() {
  return { id: 'ann-id', username: 'ann', display_name: 'ann', role: 'member' }
}

async function mockBase(page, extra) {
  let polls = 0
  await page.route('**/api/**', async (route) => {
    const req = route.request()
    const path = req.url().replace(/^https?:\/\/[^/]+/, '').split('?')[0]
    const method = req.method()
    const auth = req.headers().authorization || ''
    const signedIn = auth === 'Bearer ann-token'

    if (path === '/api/auth/me') return signedIn ? json(route, 200, { user: user() }) : json(route, 401, { detail: 'expired' })
    if (path === '/api/auth/logout') return json(route, 200, { ok: true })
    if (!signedIn) return json(route, 401, { detail: 'Not Found' })
    if (path === '/api/modes') return json(route, 200, { modes: [] })
    if (path === '/api/conversations') {
      return json(route, 200, { conversations: extra.conversations ?? [] })
    }
    if (path === '/api/conversations/conv-up') {
      return json(route, 200, extra.conversationPayload)
    }
    if (path === '/api/me/settings' || path.startsWith('/api/me/settings/')) return json(route, 200, { settings: {} })
    if (path === '/api/engines') return json(route, 200, { engines: [], selected: null, available: false })
    if (path === '/api/status') return json(route, 200, { orchestrator: 'ok', queue: { queued: 0, running: 0 } })
    if (path === '/api/me/connectors') return json(route, 200, { connectors: [], types: [] })
    if (path.startsWith('/api/uploads') && method === 'POST') {
      if (extra.hangUpload) {
        await new Promise(() => {})
        return
      }
      if (extra.failUpload) return json(route, 500, { detail: 'The compute node stopped the upload.' })
      return json(route, 202, { job_id: 'job-new', upload_id: 'up-new', conversation_id: 'conv-up', filename: 'set.pdf', size: 12, sha256: 'abc' })
    }
    if (path === '/api/jobs/job-up/status') {
      if (extra.failProcessing) {
        return json(route, 200, {
          job_id: 'job-up', status: 'failed', requires_human_review: false,
          progress: { stage: 'extracting', sheets_total: 3, sheets_done: 1, sheets_indexed: 1, sheets: [] },
        })
      }
      polls += 1
      const indexed = polls >= 2 ? 2 : 1
      const status = polls >= 3 ? 'completed' : 'running'
      return json(route, 200, {
        job_id: 'job-up', status, requires_human_review: false,
        progress: {
          stage: 'extracting', sheets_total: 3, sheets_done: indexed, sheets_indexed: indexed,
          sheets: [
            { page: 1, sheet_number: 'A1', sheet_title: 'Cover', state: 'indexed', method: 'text' },
            { page: 2, sheet_number: 'A2', sheet_title: 'Plan', state: indexed >= 2 ? 'indexed' : 'unread', method: 'ocr' },
          ],
        },
      })
    }
    if (path === '/api/jobs/job-up/result') {
      if (extra.failProcessing) {
        return json(route, 200, {
          job_id: 'job-up', status: 'failed', requires_human_review: false, provenance_summary: null,
          result: { output: null, detail: null, log: ['running', "error: AdmissionTimeout('shared model capacity is busy')"] },
        })
      }
      return json(route, 200, { job_id: 'job-up', status: 'completed', requires_human_review: false, result: { output: { summary: 'read' } } })
    }
    return json(route, 404, { detail: 'Not Found' })
  })
}

const browser = await chromium.launch()
const out = {}

try {
  const conv = { id: 'conv-up', user_id: 'ann-id', title: 'Upload set', mode: 'document_read', created_at: NOW, updated_at: NOW }
  const processingPage = await browser.newPage({ viewport: { width: 1280, height: 900 } })
  await processingPage.addInitScript(() => localStorage.setItem('alis.token', 'ann-token'))
  await mockBase(processingPage, {
    conversations: [conv],
    conversationPayload: {
      conversation: conv,
      messages: [],
      active_uploads: [{ upload_id: 'up-1', job_id: 'job-up', filename: 'set.pdf', size: 12000 }],
    },
  })
  await processingPage.goto(URL, { waitUntil: 'networkidle' })
  await processingPage.getByRole('listitem', { name: 'Upload set' }).click()
  await processingPage.waitForSelector('[data-testid=upload-card]')
  out.progressCard = /set\.pdf/.test(await processingPage.locator('[data-testid=upload-card]').innerText())
  await processingPage.waitForSelector('[data-testid=upload-sheets]')
  out.sheetsAppear = /A1/.test(await processingPage.locator('[data-testid=upload-sheets]').innerText())
  out.ocrDisclosed = /read by OCR/.test(await processingPage.locator('[data-testid=upload-sheets]').innerText())
  await processingPage.waitForSelector('[data-testid=upload-processed]', { timeout: 8000 })
  out.cardStaysWhenProcessed = /indexed|finished/i.test(await processingPage.locator('[data-testid=upload-processed]').innerText())
  out.cardClearsWhenDone = false
  await processingPage.close()

  const failPage = await browser.newPage({ viewport: { width: 1280, height: 900 } })
  await failPage.addInitScript(() => localStorage.setItem('alis.token', 'ann-token'))
  await mockBase(failPage, { conversations: [], failUpload: true, conversationPayload: { conversation: conv, messages: [] } })
  await failPage.goto(URL, { waitUntil: 'networkidle' })
  await failPage.locator('[data-testid=composer-file]').setInputFiles({
    name: 'set.pdf', mimeType: 'application/pdf', buffer: Buffer.from('%PDF-1.4'),
  })
  await failPage.getByText('set.pdf').waitFor()
  await failPage.getByRole('button', { name: 'Send' }).click()
  await failPage.waitForSelector('[data-testid=upload-dismiss]')
  out.failedCard = await failPage.locator('[data-testid=upload-card]').innerText()
  out.failedShowsServerMessage = /stopped the upload|upload failed|try again/i.test(out.failedCard)
  await failPage.locator('[data-testid=upload-dismiss]').click()
  out.failedDismisses = await failPage.locator('[data-testid=upload-card]').count() === 0
  await failPage.close()

  const cancelPage = await browser.newPage({ viewport: { width: 1280, height: 900 } })
  await cancelPage.addInitScript(() => localStorage.setItem('alis.token', 'ann-token'))
  await mockBase(cancelPage, { conversations: [], hangUpload: true, conversationPayload: { conversation: conv, messages: [] } })
  await cancelPage.goto(URL, { waitUntil: 'networkidle' })
  await cancelPage.locator('[data-testid=composer-file]').setInputFiles({
    name: 'big.pdf', mimeType: 'application/pdf', buffer: Buffer.from('%PDF-1.4 hanging'),
  })
  await cancelPage.getByText('big.pdf').waitFor()
  await cancelPage.getByRole('button', { name: 'Send' }).click()
  await cancelPage.waitForSelector('[data-testid=upload-cancel]')
  out.cancelShownWhileSending = true
  await cancelPage.locator('[data-testid=upload-cancel]').click()
  await cancelPage.waitForSelector('[data-testid=upload-card]', { state: 'detached', timeout: 8000 })
  out.cancelRemovesCard = await cancelPage.locator('[data-testid=upload-card]').count() === 0
  await cancelPage.close()

  const processFail = await browser.newPage({ viewport: { width: 1280, height: 900 } })
  await processFail.addInitScript(() => localStorage.setItem('alis.token', 'ann-token'))
  await mockBase(processFail, {
    conversations: [conv],
    failProcessing: true,
    conversationPayload: {
      conversation: conv,
      messages: [],
      active_uploads: [{ upload_id: 'up-1', job_id: 'job-up', filename: 'set.pdf', size: 12000 }],
    },
  })
  await processFail.goto(URL, { waitUntil: 'networkidle' })
  await processFail.getByRole('listitem', { name: 'Upload set' }).click()
  await processFail.waitForSelector('[data-testid=upload-card]')
  await processFail.waitForSelector('[data-testid=upload-dismiss]', { timeout: 8000 })
  const processFailText = await processFail.locator('[data-testid=upload-card]').innerText()
  out.processingFailureKeepsCard = /could not be processed|shared model capacity is busy/i.test(processFailText)
  out.processingFailureNotComplete = !/Done/.test(processFailText)
  await processFail.close()

  const typePage = await browser.newPage({ viewport: { width: 1280, height: 900 } })
  await typePage.addInitScript(() => localStorage.setItem('alis.token', 'ann-token'))
  await mockBase(typePage, { conversations: [], conversationPayload: { conversation: conv, messages: [] } })
  await typePage.goto(URL, { waitUntil: 'networkidle' })
  await typePage.locator('[data-testid=composer-file]').setInputFiles({
    name: 'notes.exe', mimeType: 'application/octet-stream', buffer: Buffer.from('MZ'),
  })
  await typePage.getByText(/Only .* files can be read/).waitFor({ timeout: 5000 })
  out.invalidTypeRefused = await typePage.getByText('notes.exe').count() === 0
  await typePage.close()
} finally {
  await browser.close()
}

console.log(JSON.stringify(out, null, 2))
assert.equal(out.progressCard, true)
assert.equal(out.sheetsAppear, true)
assert.equal(out.ocrDisclosed, true)
assert.equal(out.cardStaysWhenProcessed, true)
assert.equal(out.failedShowsServerMessage, true)
assert.equal(out.failedDismisses, true)
assert.equal(out.cancelShownWhileSending, true)
assert.equal(out.cancelRemovesCard, true)
assert.equal(out.processingFailureKeepsCard, true)
assert.equal(out.processingFailureNotComplete, true)
assert.equal(out.invalidTypeRefused, true)
console.log('MOCKED uploads browser path: ok')
