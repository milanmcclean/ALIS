// Drive a large upload and the checklist flow in a real browser against a running stack. Sample documents
// only, because the screenshots are saved. LARGE must be above the 256 MiB threshold, so it sends in chunks.
// Removing crypto.subtle matches a plain-http deployment, where the page hashes chunks in script.
//   UI_URL=http://localhost:5174 UI_USER=... UI_PASS=... LARGE=/path/large.pdf SHOTS=/tmp/shots node verify-flows.mjs
import { chromium } from 'playwright'
import assert from 'node:assert/strict'

const URL = process.env.UI_URL || 'http://localhost:5174'
const SHOTS = process.env.SHOTS || '/tmp'
const b = await chromium.launch(process.env.CHROME_CHANNEL ? { channel: process.env.CHROME_CHANNEL } : {})
const ctx = await b.newContext({ viewport: { width: 1300, height: 900 } })
await ctx.addInitScript(() => Object.defineProperty(globalThis.crypto, 'subtle', { value: undefined }))
const p = await ctx.newPage()
const errors = []
p.on('console', (m) => { if (m.type() === 'error') errors.push(m.text()) })
p.on('pageerror', (e) => errors.push(String(e)))

const begins = []
const puts = []
const donePuts = []
p.on('request', (r) => {
  if (r.method() === 'POST' && /\/api\/uploads\/resumable$/.test(r.url())) begins.push(r.url())
  if (r.method() === 'PUT' && r.url().includes('/api/uploads/resumable/')) puts.push(Number(new globalThis.URL(r.url()).searchParams.get('offset')))
})
p.on('response', (r) => {
  if (r.request().method() === 'PUT' && r.url().includes('/api/uploads/resumable/') && r.status() === 200) donePuts.push(r.url())
})
async function until(check, what, ms = 300000) {
  const t = Date.now()
  while (!check()) {
    assert.ok(Date.now() - t < ms, `timed out waiting for ${what}`)
    await p.waitForTimeout(100)
  }
}

await p.goto(URL, { waitUntil: 'networkidle' })
await p.locator('input[autocomplete="username"]').fill(process.env.UI_USER)
await p.locator('input[type="password"]').fill(process.env.UI_PASS)
await p.click('button:has-text("Sign in")')
await p.waitForSelector('[data-testid=composer-attach]')

console.log('== a large file goes in chunks ==')
const t0 = Date.now()
await p.locator('input[type=file]').first().setInputFiles(process.env.LARGE)
await p.click('main button:has-text("Send")')
await until(() => donePuts.length >= 2, 'two chunks')
console.log(`   ${donePuts.length} chunks after ${Date.now() - t0} ms`)
assert.equal(begins.length, 1, 'one upload begun')

console.log('== the connection drops, and it continues on its own ==')
await ctx.setOffline(true)
await p.waitForTimeout(5000)
const sentBeforeDrop = donePuts.length
await ctx.setOffline(false)
await until(() => donePuts.length >= sentBeforeDrop + 2, 'chunks after the drop')
assert.equal(begins.length, 1, 'the drop did not start a new upload')
console.log(`   ${donePuts.length} chunks; no new upload begun`)

console.log('== a reload, and the same file picked again, continues ==')
const lastOffset = Math.max(...puts)
puts.length = 0
await p.reload({ waitUntil: 'domcontentloaded' })
await p.waitForSelector('[data-testid=composer-attach]')
await p.locator('input[type=file]').first().setInputFiles(process.env.LARGE)
await p.click('main button:has-text("Send")')
await until(() => puts.length > 0, 'a chunk after the reload')
console.log(`   resumed at ${puts[0]} (last sent ${lastOffset}); uploads begun: ${begins.length}`)
assert.ok(puts[0] > 0, 'the reload should resume, not restart')
assert.equal(begins.length, 1, 'the reload did not start a new upload')

console.log('== it is read ==')
await p.waitForSelector('[data-testid=upload-sheets] li', { timeout: 300000 })
await p.waitForFunction(() => document.querySelector('main')?.innerText.includes('Read 5 of 5 sheets'), null, { timeout: 300000 })
console.log(`   read after ${Date.now() - t0} ms`)
await p.screenshot({ path: `${SHOTS}/large-read.png` })

console.log('== the checklist runs on what was uploaded ==')
await p.click('aside button[aria-label="Checklist Drafting"], button:has-text("Checklist Drafting")')
await p.waitForSelector('[data-testid=checklist-entry]')
await p.screenshot({ path: `${SHOTS}/checklist-entry.png` })
await p.click('button:has-text("Run checklist")')
const t1 = Date.now()
await p.waitForFunction(() => /EX-1/.test(document.querySelector('main')?.innerText ?? ''), null, { timeout: 420000 })
console.log(`   result after ${Date.now() - t1} ms`)
await p.waitForTimeout(500)
await p.screenshot({ path: `${SHOTS}/checklist-result.png`, fullPage: true })
console.log((await p.locator('main').innerText()).split('\n').filter((l) => /EX-\d|review|missing|found/i.test(l)).slice(0, 14).join('\n'))

assert.deepEqual(errors.filter((e) => !/ERR_INTERNET_DISCONNECTED|Failed to load resource|favicon/.test(e)), [], 'no console errors')
await b.close()
console.log('FLOWS UI: PASS')
