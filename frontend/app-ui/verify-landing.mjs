// Headless verification of the clean chat-style landing (runs in WSL).
import { chromium } from 'playwright'
const URL = 'http://localhost:5174'
const out = {}
const b = await chromium.launch()
const p = await b.newPage({ viewport: { width: 1280, height: 900 } })
p.on('console', (m) => { if (m.type() === 'error') console.log('PAGE ERR:', m.text()) })

await p.goto(URL, { waitUntil: 'networkidle' })
await p.fill('input[autocomplete="username"]', 'admin')
await p.fill('input[type="password"]', 'admin')
await p.click('button:has-text("Sign in")')
await p.waitForTimeout(1800)
await p.screenshot({ path: '/tmp/landing-clean.png' })

out.landing = await p.evaluate(() => {
  const main = document.querySelector('main')
  const cards = [...document.querySelectorAll('[data-testid=suggestion-card]')]
  // big MD logo: the largest img on the landing behind content
  const logos = [...document.querySelectorAll('main img[alt="ALIS"]')]
    .map((i) => ({ src: i.currentSrc.split('/').pop(), w: Math.round(i.getBoundingClientRect().width), opacity: getComputedStyle(i).opacity }))
  return {
    findYourWorkOnLanding: !!main?.querySelector('[data-testid=find-your-work]'),
    searchModalOpenOnLanding: !!document.querySelector('[data-testid=search-modal]'),
    greeting: [...document.querySelectorAll('h1')].map((h) => h.textContent.trim()).find((t) => /^Good /.test(t)) ?? null,
    suggestionCards: cards.map((c) => c.querySelector('div')?.textContent.trim()),
    suggestionRemoveButtons: document.querySelectorAll('[data-testid=suggestion-remove]').length,
    composerAttachPlus: !!document.querySelector('[data-testid=composer-attach]'),
    bigLogo: logos.sort((a, b) => b.w - a.w)[0] ?? null,
  }
})

// suggestion card prefills composer
await p.locator('[data-testid=suggestion-card]').first().click()
await p.waitForTimeout(300)
out.cardPrefillsComposer = await p.evaluate(() => document.querySelector('main textarea')?.value || '')

// × removes a suggestion card
const before = await p.$$eval('[data-testid=suggestion-card]', (e) => e.length)
await p.locator('[data-testid=suggestion-remove]').first().click()
await p.waitForTimeout(300)
const after = await p.$$eval('[data-testid=suggestion-card]', (e) => e.length)
out.removeCard = { before, after }

// search is reachable via ⌘K (opens modal off the landing)
await p.keyboard.press('Control+k')
await p.waitForTimeout(400)
out.searchModalOpensOnCmdK = await p.evaluate(() => {
  const m = document.querySelector('[data-testid=search-modal]')
  const fyw = m?.querySelector('[data-testid=find-your-work]')
  return { modalPresent: !!m, hasFindYourWork: !!fyw, hasScopeTabs: document.querySelectorAll('[data-testid=scope-tab]').length }
})
await p.screenshot({ path: '/tmp/landing-search-modal.png' })

console.log(JSON.stringify(out, null, 2))
await b.close()
