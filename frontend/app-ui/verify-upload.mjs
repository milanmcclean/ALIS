// Drive document upload in a real browser against a running stack. Sample documents only: never point this
// at real project files, because the screenshots are saved.
//   UI_URL=http://localhost:5174 UI_USER=... UI_PASS=... DOCUMENT=/path/sample.pdf SHOTS=/tmp/shots node verify-upload.mjs
import { chromium } from 'playwright'
import assert from 'node:assert/strict'

const URL = process.env.UI_URL || 'http://localhost:5174'
const SHOTS = process.env.SHOTS || '/tmp'
const b = await chromium.launch(process.env.CHROME_CHANNEL ? { channel: process.env.CHROME_CHANNEL } : {})
const p = await (await b.newContext({ viewport: { width: 1300, height: 900 } })).newPage()
const errors = []
p.on('console', (m) => { if (m.type() === 'error') errors.push(m.text()) })
p.on('pageerror', (e) => errors.push(String(e)))

await p.goto(URL, { waitUntil: 'networkidle' })
await p.locator('input[autocomplete="username"]').fill(process.env.UI_USER)
await p.locator('input[type="password"]').fill(process.env.UI_PASS)
await p.click('button:has-text("Sign in")')
await p.waitForSelector('[data-testid=composer-attach]')
await p.screenshot({ path: `${SHOTS}/landing.png` })

console.log('== a refused type stays on the page ==')
await p.locator('input[type=file]').first().setInputFiles({ name: 'tool.exe', mimeType: 'application/octet-stream', buffer: Buffer.from('MZ') })
await p.click('main button:has-text("Send")')
await p.waitForSelector('[role=alert]')
console.log('  ', await p.locator('[role=alert]').first().innerText())
await p.locator('button[title^="Remove"]').click()

console.log('== attach a document with a question, and send ==')
const t0 = Date.now()
await p.locator('input[type=file]').first().setInputFiles(process.env.DOCUMENT)
await p.fill('main textarea', 'What is the total area in the area schedule?')
await p.click('main button:has-text("Send")')
await p.waitForSelector('[data-testid=upload-card]', { timeout: 20000 })
console.log(`   upload card after ${Date.now() - t0} ms`)
await p.waitForSelector('[data-testid=upload-sheets] li', { timeout: 60000 })
console.log(`   first sheet on screen after ${Date.now() - t0} ms`)
await p.locator('[data-testid=upload-card]').screenshot({ path: `${SHOTS}/upload-card.png` })
await p.screenshot({ path: `${SHOTS}/upload-progress.png` })

console.log('== the answer arrives, with its citations separated ==')
await p.waitForSelector('[data-testid=citations-session]', { timeout: 420000 })
console.log(`   answer after ${Date.now() - t0} ms`)
const answer = await p.locator('main').innerText()
assert.match(answer, /1,?450/, 'the answer should state the total area')
console.log('  ', (await p.locator('[data-testid=citations-session]').first().innerText()).replace(/\n/g, ' '))
const curated = await p.locator('[data-testid=citations-curated]').count()
console.log(`   organization-record citation rows: ${curated}`)

console.log('== the upload finishes and its summary is saved ==')
await p.waitForFunction(() => document.querySelector('main')?.innerText.includes('Read 5 of 5 sheets'), null, { timeout: 180000 })
await p.reload({ waitUntil: 'networkidle' })
await p.waitForSelector('[data-testid=composer-attach]')
console.log('   reloaded; conversation listed:', (await p.locator('body').innerText()).includes('sample.pdf') || (await p.locator('body').innerText()).includes('What is the front setback'))

assert.deepEqual(errors.filter((e) => !/415|favicon/.test(e)), [], 'no console errors')
await b.close()
console.log('UPLOAD UI: PASS')
