// Headless verification of the search modal (runs entirely in WSL).
import { chromium } from 'playwright'

const URL = 'http://localhost:5174'
const out = {}

const browser = await chromium.launch()
const page = await browser.newPage({ viewport: { width: 1280, height: 900 } })
page.on('console', (m) => { if (m.type() === 'error') console.log('PAGE ERROR:', m.text()) })

await page.goto(URL, { waitUntil: 'networkidle' })

// ── login ──
await page.fill('input[autocomplete="username"]', 'admin')
await page.fill('input[type="password"]', 'admin')
await page.click('button:has-text("Sign in")')
await page.waitForTimeout(1800)
out.loggedIn = await page.locator('text=Good').first().isVisible().catch(() => false)

// ── open search ──
await page.keyboard.press('Control+k')
await page.waitForSelector('[data-testid=search-panel]', { timeout: 5000 })
await page.waitForTimeout(700)
await page.screenshot({ path: '/tmp/search-open.png' })

// ── BUG 1: watermark visibility (computed) ──
out.watermark = await page.evaluate(() => {
  const d = document.querySelector('[data-testid=search-watermark]')
  if (!d) return 'MISSING'
  const cs = getComputedStyle(d)
  const r = d.getBoundingClientRect()
  const panel = document.querySelector('[data-testid=search-panel]').getBoundingClientRect()
  const img = d.querySelector('img')
  const ir = img ? img.getBoundingClientRect() : null
  // how much of the watermark overlaps the visible panel
  const ox = Math.max(0, Math.min(r.right, panel.right) - Math.max(r.left, panel.left))
  const oy = Math.max(0, Math.min(r.bottom, panel.bottom) - Math.max(r.top, panel.top))
  return {
    opacity: cs.opacity, zIndex: cs.zIndex,
    imgSize: ir ? { w: Math.round(ir.width), h: Math.round(ir.height) } : null,
    visibleOverlapPx: { w: Math.round(ox), h: Math.round(oy) },
  }
})

// ── scope tabs present, capabilities gone ──
out.scopeTabs = await page.$$eval('[data-testid=scope-tab]', (els) => els.map((e) => e.textContent.replace(/[×✕]/g, '').trim()))
out.allButtonVisible = await page.locator('[data-testid=search-panel] button', { hasText: /^All$/ }).first().isVisible()
const modalText = await page.locator('[data-testid=search-panel]').innerText()
out.capabilityWordsPresent = ['Document Extraction', 'Checklist Drafting', 'Image Refinement', 'Grounded Q&A', 'General help']
  .filter((w) => modalText.includes(w))

// ── BUG 3: tabs spaced down from input ──
out.inputToTabsGapPx = await page.evaluate(() => {
  const input = document.querySelector('[data-testid=search-panel] input')
  const tab = document.querySelector('[data-testid=scope-tab]')
  if (!input || !tab) return null
  return Math.round(tab.getBoundingClientRect().top - input.getBoundingClientRect().bottom)
})

// ── BUG 2: the × actually removes a tab ──
const before = await page.$$eval('[data-testid=scope-tab]', (e) => e.length)
const firstLabel = (await page.$$eval('[data-testid=scope-tab]', (els) => els.map((e) => e.textContent.replace(/[×✕]/g, '').trim())))[0]
await page.locator('[data-testid=scope-remove]').first().click()
await page.waitForTimeout(350)
const after = await page.$$eval('[data-testid=scope-tab]', (e) => e.length)
const labelsAfter = await page.$$eval('[data-testid=scope-tab]', (els) => els.map((e) => e.textContent.replace(/[×✕]/g, '').trim()))
out.removeX = { removedLabel: firstLabel, tabsBefore: before, tabsAfter: after, stillPresent: labelsAfter.includes(firstLabel) }

// ── real search results ──
await page.fill('[data-testid=search-panel] input', 'light')
await page.waitForTimeout(800)
await page.screenshot({ path: '/tmp/search-query.png' })
out.searchResults = await page.evaluate(() => {
  const rows = [...document.querySelectorAll('[data-testid=search-panel] button')]
  return rows.map((r) => r.innerText.split('\n')[0].trim()).filter((t) => t && t.toLowerCase().includes('light')).slice(0, 5)
})

console.log(JSON.stringify(out, null, 2))
await browser.close()
