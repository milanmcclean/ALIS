// Headless check of personal connectors. Needs the UI on :5174 and a signed-in account.
// Two-user isolation of the same routes is proven in server/test_isolation.py (BFF, not this file).
import { chromium } from 'playwright'

const URL = process.env.ALIS_UI_URL || 'http://localhost:5174'
const USER = process.env.ALIS_VERIFY_USER || 'admin'
const PASS = process.env.ALIS_VERIFY_PASS || 'admin'
const out = {}

const browser = await chromium.launch()
const page = await browser.newPage({ viewport: { width: 1280, height: 900 } })
page.on('console', (m) => { if (m.type() === 'error') console.log('PAGE ERR:', m.text()) })

await page.goto(URL, { waitUntil: 'networkidle' })
await page.fill('input[autocomplete="username"]', USER)
await page.fill('input[type="password"]', PASS)
await page.click('button:has-text("Sign in")')
await page.waitForTimeout(1800)

out.sidebarHasConnectors = await page.locator('[data-testid=nav-connectors]').count() > 0
await page.locator('[data-testid=nav-connectors]').click()
await page.waitForSelector('[data-testid=connectors-modal]')
out.modalOpens = true

const panel = await page.locator('[data-testid=connectors-panel]').innerText()
out.claimsLiveSession = /connected|online|live session from here/i.test(panel) && !/does not open a live session/i.test(panel)

const formCount = await page.locator('[data-testid=connector-form]').count()
out.noTypesOffered = await page.locator('[data-testid=connectors-none-offered]').count() > 0
out.passwordFields = await page.locator('[data-testid=connectors-panel] input[type=password]').count()
out.secretLabeledFields = await page.locator('[data-testid=connectors-panel] label').evaluateAll((labels) =>
  labels.filter((el) => /password|api key|token|secret/i.test(el.textContent || '')).map((el) => el.textContent.trim()))

if (formCount) {
  await page.fill('[data-testid=connector-name]', 'Desk Revit')
  await page.fill('[data-testid=connector-url]', 'javascript:alert(1)')
  await page.click('[data-testid=connector-save]')
  await page.waitForTimeout(200)
  out.rejectsJavascriptUrl = /http or https/i.test(await page.locator('[role=alert]').innerText().catch(() => ''))
  await page.fill('[data-testid=connector-url]', 'http://desk:9000')
  await page.fill('[data-testid=connector-workstation]', 'Desk')
  await page.fill('[data-testid=connector-scopes]', 'read, markup')
  await page.click('[data-testid=connector-save]')
  await page.waitForTimeout(800)
  out.savedRow = await page.locator('[data-testid=connector-list]').innerText().catch(() => '')
  out.savedLooksRecorded = /Recorded/.test(out.savedRow)
  out.savedShowsWorkstation = /Desk/.test(out.savedRow)
}

await page.keyboard.press('Escape')
await page.waitForTimeout(200)
out.closesOnEscape = await page.locator('[data-testid=connectors-modal]').count() === 0

console.log(JSON.stringify(out, null, 2))
if (out.passwordFields > 0 || (out.secretLabeledFields || []).length) throw new Error('connectors UI asked for a secret')
if (out.claimsLiveSession) throw new Error('connectors UI claimed a live session')
await browser.close()
