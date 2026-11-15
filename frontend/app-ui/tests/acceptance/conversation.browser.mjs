// Conversation acceptance for a built ALIS frontend: the conversation as the reading surface, capability
// isolation, and the starter-suggestion lifecycle. Real Chromium against the BFF code on a disposable SQLite
// database with a stubbed orchestrator transport (tests/integration/harness_ui.py), exactly like
// acceptance.browser.mjs, and likewise build-agnostic: the same script judges the deployed bundle and a
// candidate (ALIS_UI_DIR), so each corrected behaviour can be shown failing on one and passing on the other.
// Every check is independent: a missing feature fails its own check and the run continues.
//
//   ALIS_UI_DIR=<app-ui dir with dist/> ALIS_BFF_ROOT=<worktree root> ALIS_OUT=<dir> ALIS_LABEL=<name> \
//     node tests/acceptance/conversation.browser.mjs
//
// Layout is judged from measured geometry in the rendered page (where the newest answer is relative to the
// visible scroll region, what follows it, where the composer is), at 1366x800 and 390x760, and screenshots are
// written to <ALIS_OUT>/shots for a person to look at. All fixture content is fictional.
import { chromium } from 'playwright'
import path from 'node:path'
import { readdirSync, writeFileSync } from 'node:fs'
import { freePort, start, waitFor, reap, signIn, recorder, must, PW } from './lib.mjs'

const UI = process.env.ALIS_UI_DIR
const BFF_ROOT = process.env.ALIS_BFF_ROOT
const LABEL = process.env.ALIS_LABEL || 'conversation'
const OUT = process.env.ALIS_OUT
must(UI && BFF_ROOT && OUT, 'ALIS_UI_DIR, ALIS_BFF_ROOT and ALIS_OUT are required')

const bundle = readdirSync(path.join(UI, 'dist', 'assets')).filter((f) => /^index-.*\.js$/.test(f))[0]
const BFF = await freePort()
const UIP = await freePort()
const URL = `http://127.0.0.1:${UIP}`
const bff = start('uv', ['run', '--project', 'frontend', 'python', 'frontend/app-ui/tests/integration/harness_ui.py'],
  { PYTHONPATH: path.join(BFF_ROOT, 'frontend'), ALIS_ORCH_TOKEN: 'test-only-token', ALIS_HARNESS_PORT: String(BFF) }, BFF_ROOT)
const ui = start('npx', ['vite', 'preview', '--host', '127.0.0.1', '--port', String(UIP), '--strictPort'],
  { ALIS_UI_API: `http://127.0.0.1:${BFF}`, NO_COLOR: '1' }, UI)

const rec = recorder(OUT, LABEL)
const DESKTOP = { width: 1366, height: 800 }
const NARROW = { width: 390, height: 760 }
const CAPABILITIES = ['Grounded Q&A', 'Research', 'Checklist Drafting', 'Plan Review', 'Document Extraction']
const QA_STARTERS = ['What does the corpus say about revision control?', 'Summarize how past projects handled this requirement.', 'Which documents mention the retention schedule?']
const RESEARCH_STARTERS = ['Compare the approaches taken across the corpus on a single topic.', 'Trace how a requirement changed across document revisions.', 'List open questions the corpus does not answer.']
const REAL_CHECKLIST = /Low-Voltage Coordination/
const pdf = (name) => ({ name, mimeType: 'application/pdf', buffer: Buffer.from('%PDF-1.4\n1 0 obj\n<<>>\nendobj\n%%EOF\n') })
let browser

async function api(pathname, token, init = {}) {
  const r = await fetch(`http://127.0.0.1:${BFF}${pathname}`, {
    ...init, headers: { 'Content-Type': 'application/json', ...(token ? { Authorization: `Bearer ${token}` } : {}) },
  })
  return { status: r.status, body: await r.json().catch(() => null) }
}
const login = async (username) => (await api('/api/auth/login', null, { method: 'POST', body: JSON.stringify({ username, password: PW }) })).body.token

// ── driving the page ─────────────────────────────────────────────────────────────────────────────────
const isNarrow = (page) => page.viewportSize().width <= 820
async function settled(page) {
  // wait until nothing is scrolling or arriving: two equal readings 250 ms apart
  let last = ''
  for (let i = 0; i < 16; i++) {
    const now = await page.evaluate(() => [...document.querySelectorAll('main *')].filter((e) => e.scrollHeight > e.clientHeight + 4 && /(auto|scroll)/.test(getComputedStyle(e).overflowY)).map((e) => `${e.scrollTop}/${e.scrollHeight}`).join('|'))
    if (now === last && i > 1) return
    last = now
    await page.waitForTimeout(250)
  }
}
// A build with no history handling leaves the application on Back. Later checks must still be judged on their
// own, so every navigation helper first makes sure the application is on screen.
async function ensureApp(page) {
  if (await page.getByTestId('sidebar').count() > 0) return
  await page.goto(URL, { waitUntil: 'load' })
  await page.getByTestId('sidebar').waitFor({ state: 'visible', timeout: 20000 })
}
async function send(page, text, answer) {
  await page.locator('textarea').fill(text)
  await page.getByRole('button', { name: 'Send' }).click()
  if (answer) await page.getByText(answer).first().waitFor({ timeout: 20000 })
  await settled(page)
}
async function pick(page, label) {
  await ensureApp(page)
  // the sidebar's capability button (full row when expanded, icon with the same accessible name on the rail)
  await page.getByTestId('sidebar').getByRole('button', { name: label, exact: true }).click()
  await page.waitForTimeout(250)
}
async function goHome(page) {
  await ensureApp(page)
  const nav = page.getByTestId('nav-new-conversation')
  if (await nav.isVisible().catch(() => false)) await nav.click()
  else await page.getByTitle('New conversation').first().click()
  await page.waitForTimeout(200)
}
async function openRecent(page, name) {
  await ensureApp(page)
  if (isNarrow(page) && await page.getByTestId('sidebar-scrim').count() === 0) {
    await page.getByTitle('Expand sidebar').first().click()
    await page.getByTestId('sidebar-scrim').waitFor({ timeout: 5000 })
  }
  await page.getByRole('listitem', { name }).first().click()
  await page.waitForTimeout(400)
  await settled(page)
}
const headerText = async (page) => (await page.locator('main header').innerText()).replace(/\s+/g, ' ').trim()
async function mustBeIn(page, label) {
  const h = await headerText(page)
  must(new RegExp(label.replace(/[&]/g, '\\$&'), 'i').test(h), `header reads "${h.slice(0, 60)}", expected ${label}`)
}
// The upload's result is in the conversation: the candidate's compact attachment, or the deployed build's text.
async function uploadRead(page, name, indexed, total) {
  await page.locator(`[data-testid=attachment]:has-text("${name}"), :text("Read ${indexed} of ${total} sheets from ${name}")`).first().waitFor({ timeout: 30000 })
  await settled(page)
}
async function openSetup(page, testid) {
  const toggle = page.getByTestId(`${testid}-toggle`)
  must(await toggle.count() === 1, `no ${testid} control`)
  if (await toggle.getAttribute('aria-expanded') !== 'true') await toggle.click()
  return toggle
}
const visibleCount = (page, texts) => page.evaluate((list) => {
  const shown = (e) => { const r = e.getBoundingClientRect(); const cs = getComputedStyle(e); return r.width > 0 && r.height > 0 && cs.visibility !== 'hidden' && cs.display !== 'none' }
  return list.filter((t) => [...document.querySelectorAll('main button')].some((b) => b.textContent.trim() === t && shown(b))).length
}, texts)

// ── measuring the page ───────────────────────────────────────────────────────────────────────────────
// Where the element holding `text` (the newest answer) sits relative to the conversation's scroll region,
// what is rendered after its turn, where the composer is, and whether anything overflows sideways.
async function measure(page, text) {
  return page.evaluate((t) => {
    const main = document.querySelector('main')
    const shown = (e) => { const r = e.getBoundingClientRect(); const cs = getComputedStyle(e); return r.width > 0 && r.height > 0 && cs.visibility !== 'hidden' }
    const leaves = [...main.querySelectorAll('*')].filter((e) => e.children.length === 0 && e.textContent.includes(t) && e.getClientRects().length)
    const el = leaves[leaves.length - 1]
    if (!el) return null
    let scroller = main.querySelector('[data-testid=conversation-scroll]')
    if (!scroller) for (let p = el.parentElement; p && p !== main; p = p.parentElement) if (/(auto|scroll)/.test(getComputedStyle(p).overflowY)) scroller = p
    if (!scroller) return { noScroller: true }
    const turn = el.closest('[data-testid=turn]') || el.closest('.animate-fade-up') || el
    const trailing = []
    for (let n = turn.nextElementSibling; n; n = n.nextElementSibling) {
      const r = n.getBoundingClientRect()
      if (r.height < 1) continue
      trailing.push({ what: n.getAttribute('data-testid') || n.tagName.toLowerCase(), height: Math.round(r.height),
        controls: [...n.querySelectorAll('button, input, select, textarea, a[href]')].filter(shown).length,
        text: n.innerText.replace(/\s+/g, ' ').slice(0, 60) })
    }
    const sr = scroller.getBoundingClientRect(), ar = el.getBoundingClientRect(), tr = turn.getBoundingClientRect()
    const composer = document.querySelector('textarea')?.getBoundingClientRect()
    return {
      region: { top: Math.round(sr.top), bottom: Math.round(sr.bottom), height: Math.round(sr.height), sideways: scroller.scrollWidth - scroller.clientWidth },
      answer: { top: Math.round(ar.top), bottom: Math.round(ar.bottom), height: Math.round(ar.height) },
      turn: { top: Math.round(tr.top), bottom: Math.round(tr.bottom), height: Math.round(tr.height) },
      trailing, trailingHeight: trailing.reduce((n, x) => n + x.height, 0), trailingControls: trailing.reduce((n, x) => n + x.controls, 0),
      composer: composer ? { top: Math.round(composer.top), bottom: Math.round(composer.bottom) } : null,
      vh: innerHeight, pageSideways: document.scrollingElement.scrollWidth - innerWidth,
      setupInRegion: [...scroller.querySelectorAll('[data-testid$=-setup], [data-testid=checklist-entry], [data-testid=plan-review-entry]')].filter(shown).length,
    }
  }, text)
}
// The reading standard: the newest answer is in view where reading starts, nothing trails beneath it, the
// composer stays anchored under the conversation, and nothing scrolls sideways.
function readable(m, what) {
  must(m && !m.noScroller, `${what}: the answer is not on the page`)
  must(m.answer.top >= m.region.top - 1 && m.answer.top < m.region.bottom - 20,
    `${what}: the answer starts at y=${m.answer.top}, outside the visible region ${m.region.top}..${m.region.bottom}`)
  if (m.answer.height <= m.region.height - 60) {
    must(m.answer.bottom <= m.region.bottom + 1, `${what}: the answer ends at y=${m.answer.bottom}, below the visible region (bottom ${m.region.bottom})`)
  }
  must(m.trailing.length === 0,
    `${what}: ${m.trailingHeight}px of components trail the newest turn (${m.trailing.map((x) => `${x.what} ${x.height}px`).join(', ')}), ${m.trailingControls} of their controls visible`)
  must(m.setupInRegion === 0, `${what}: a setup panel is rendered inside the conversation`)
  must(m.composer && m.composer.top >= m.region.bottom - 1 && m.composer.bottom <= m.vh, `${what}: the composer is not anchored beneath the conversation (composer ${m.composer?.top}..${m.composer?.bottom}, region bottom ${m.region.bottom}, window ${m.vh})`)
  must(m.pageSideways <= 1 && m.region.sideways <= 1, `${what}: sideways overflow (page ${m.pageSideways}px, conversation ${m.region.sideways}px)`)
  return `answer y=${m.answer.top}..${m.answer.bottom} in region ${m.region.top}..${m.region.bottom}; nothing after it`
}

try {
  await Promise.all([waitFor(bff, /READY /), waitFor(ui, /Local:/)])
  browser = await chromium.launch()
  const ctx = await browser.newContext({ viewport: DESKTOP })
  const page = await ctx.newPage()
  rec.watch(page, 'ann')
  await signIn(page, URL, 'ann')
  const annToken = await login('ann')
  const conversationsOf = async (token) => (await api('/api/conversations', token)).body.conversations
  const convId = async (title) => (await conversationsOf(annToken)).find((c) => title.test(c.title))?.id

  // ═══ 1. Starter suggestions in an empty workspace (before any work exists) ═══════════════════════════
  await rec.check('starters', 'home: starters shown in the empty state, gone once the user starts typing', async () => {
    const cards = page.getByTestId('suggestion-card')
    await cards.first().waitFor({ timeout: 8000 })
    must(await cards.count() === 4, `home shows ${await cards.count()} starters, expected 4`)
    await rec.shot(page, '01-home-empty')
    await page.locator('textarea').fill('A real question about my project')
    await page.waitForTimeout(250)
    const still = await page.evaluate(() => [...document.querySelectorAll('[data-testid=suggestion-card]')].filter((e) => getComputedStyle(e).visibility !== 'hidden' && e.getClientRects().length).length)
    await rec.shot(page, '01-home-typing')
    must(still === 0, `${still} starter card(s) still visible while the user is typing`)
    await page.locator('textarea').fill('')
    await page.waitForTimeout(250)
    must(await cards.first().isVisible(), 'starters did not return when the composer was emptied again')
  }, page)
  for (const [label, starters] of [['Grounded Q&A', QA_STARTERS], ['Research', RESEARCH_STARTERS], ['Checklist Drafting', []], ['Plan Review', []], ['Document Extraction', []]]) {
    await rec.check('starters', `${label}: empty workspace offers ${starters.length || 'no'} starters; typing removes them`, async () => {
      await goHome(page)
      await pick(page, label)
      await mustBeIn(page, label)
      const all = [...QA_STARTERS, ...RESEARCH_STARTERS]
      must(await visibleCount(page, all) === starters.length, `${await visibleCount(page, all)} starters visible, expected ${starters.length}`)
      if (!starters.length) return 'none, as designed'
      await page.locator('textarea').fill('typing my own question')
      await page.waitForTimeout(250)
      const n = await visibleCount(page, all)
      must(n === 0, `${n} starter(s) still visible while typing`)
      await page.locator('textarea').fill('')
      await page.waitForTimeout(250)
      await page.getByRole('button', { name: starters[1], exact: true }).click()
      must(await page.locator('textarea').inputValue() === starters[1], 'choosing a starter did not fill the composer')
      await page.waitForTimeout(250)
      must(await visibleCount(page, all) === 0, 'starters still visible after one was chosen')
      await page.locator('textarea').fill('')
    }, page)
  }
  await rec.check('starters', 'each starter is dismissible; the dismissal survives reload and is per-user', async () => {
    await goHome(page)
    await pick(page, 'Grounded Q&A')
    await page.getByRole('button', { name: QA_STARTERS[0], exact: true }).waitFor({ timeout: 8000 })
    const dismiss = page.getByRole('button', { name: `Dismiss suggestion: ${QA_STARTERS[0]}` })
    must(await dismiss.count() === 1, 'a Grounded Q&A starter has no dismiss control')
    await dismiss.click()
    await page.waitForTimeout(300)
    must(await visibleCount(page, QA_STARTERS) === 2, 'dismissing one starter did not leave exactly the other two')
    await rec.shot(page, '01-qa-one-dismissed')
    await page.reload({ waitUntil: 'load' })
    await page.getByTestId('sidebar').waitFor({ state: 'visible', timeout: 20000 })
    await pick(page, 'Grounded Q&A')
    await page.getByRole('button', { name: QA_STARTERS[1], exact: true }).waitFor({ timeout: 8000 })
    must(await visibleCount(page, QA_STARTERS) === 2 && await page.getByRole('button', { name: QA_STARTERS[0], exact: true }).count() === 0, 'the dismissed starter came back after reload')
    await pick(page, 'Research')
    await page.getByRole('button', { name: RESEARCH_STARTERS[0], exact: true }).waitFor({ timeout: 8000 })
    must(await visibleCount(page, RESEARCH_STARTERS) === 3, "dismissing a Grounded Q&A starter changed Research's")
    const benCtx = await browser.newContext({ viewport: DESKTOP })
    const ben = await benCtx.newPage()
    await signIn(ben, URL, 'ben')
    await pick(ben, 'Grounded Q&A')
    await ben.getByRole('button', { name: QA_STARTERS[1], exact: true }).waitFor({ timeout: 8000 })
    const benSees = await visibleCount(ben, QA_STARTERS)
    await benCtx.close()
    must(benSees === 3, `another user sees ${benSees} of 3 starters after this user's dismissal`)
  }, page)

  // ═══ 2. The conversation as the reading surface, capability by capability ════════════════════════════
  // Grounded Q&A: short, then long.
  await rec.check('reading', 'Grounded Q&A, short conversation: the answer is in view, nothing after it', async () => {
    await goHome(page)
    await pick(page, 'Grounded Q&A')
    await send(page, 'QA-ONE what is the retention period?', 'Heard: QA-ONE what is the retention period?')
    await rec.shot(page, '02-qa-short')
    await mustBeIn(page, 'Grounded Q&A')
    return readable(await measure(page, 'Heard: QA-ONE what is the retention period?'), 'short')
  }, page)
  await rec.check('reading', 'Grounded Q&A, long conversation: newest short answer in view after 8 turns', async () => {
    for (let i = 2; i <= 8; i++) await send(page, `QA follow-up number ${i}`, `Heard: QA follow-up number ${i}`)
    await rec.shot(page, '02-qa-long-conversation')
    return readable(await measure(page, 'Heard: QA follow-up number 8'), 'turn 8')
  }, page)
  await rec.check('reading', 'Grounded Q&A, an answer taller than the window: reading starts at its first line', async () => {
    await send(page, 'LONG_ANSWER please', 'END_OF_LONG_ANSWER')
    await rec.shot(page, '02-qa-long-answer')
    const m = await measure(page, 'END_OF_LONG_ANSWER')
    must(m.answer.height > m.region.height, 'fixture answer is not taller than the region')
    return readable(m, 'long answer')
  }, page)
  await rec.check('reading', 'Grounded Q&A: sending after a long answer scrolls to the new answer', async () => {
    await send(page, 'QA after the long one', 'Heard: QA after the long one')
    return readable(await measure(page, 'Heard: QA after the long one'), 'after long')
  }, page)

  // Research: evidence attached to its answer, concise, expandable, cited vs retrieved.
  await rec.check('evidence', 'Research: sources are one line under their answer, not a raw provenance block', async () => {
    await goHome(page)
    await pick(page, 'Research')
    await send(page, 'GROUNDED_ANSWER riser and rack room', 'The rack room is 140 sq ft')
    await rec.shot(page, '03-research-sources-collapsed')
    // innerText is what is rendered: it leaves out anything collapsed
    must(!/answered from 5 source\(s\)/.test(await page.locator('main').innerText()), 'the raw provenance record ("answered from 5 source(s): [...]") is permanently on screen')
    const toggle = page.getByTestId('answer-sources-toggle')
    must(await toggle.count() === 1, 'no Sources disclosure on the answer')
    must(await toggle.getAttribute('aria-expanded') === 'false', 'Sources is expanded by default')
    const line = (await toggle.innerText()).replace(/\s+/g, ' ')
    must(/2 cited/.test(line) && /3 retrieved, not cited/.test(line), `summary reads "${line}"`)
    return line
  }, page)
  await rec.check('evidence', 'Research: Sources opens by keyboard and separates cited from retrieved-but-unused', async () => {
    const toggle = page.getByTestId('answer-sources-toggle')
    await toggle.focus()
    await page.keyboard.press('Enter')
    must(await toggle.getAttribute('aria-expanded') === 'true', 'Enter did not open Sources')
    const panel = await toggle.getAttribute('aria-controls')
    must(panel && await page.evaluate((id) => !!document.getElementById(id) && !document.getElementById(id).hidden, panel), 'the toggle does not control a visible panel')
    const cited = (await page.getByTestId('sources-cited').innerText()).replace(/\s+/g, ' ')
    const retrieved = (await page.getByTestId('sources-retrieved').innerText()).replace(/\s+/g, ' ')
    must(/sheet A-101/.test(cited) && /sheet A-102/.test(cited) && !/A-103/.test(cited) && !/example-standards/.test(cited), `cited lists: ${cited.slice(0, 160)}`)
    must(/sheet A-103/.test(retrieved) && /example-standards\.pdf/.test(retrieved) && !/A-101/.test(retrieved), `retrieved lists: ${retrieved.slice(0, 160)}`)
    must(/answered from 5 source\(s\)/.test(await page.getByTestId('sources-provenance').innerText()), 'the provenance record is not available on demand')
    await rec.shot(page, '03-research-sources-open')
    await page.keyboard.press('Space')
    must(await toggle.getAttribute('aria-expanded') === 'false', 'Space did not close Sources')
  }, page)
  await rec.check('evidence', 'Research: a not-found answer keeps what was searched available on demand', async () => {
    await send(page, 'NOT_FOUND_ANSWER please', 'so there is no grounded answer')
    const toggle = page.getByTestId('answer-sources-toggle').last()
    must(/3 passages searched, none answered this/.test((await toggle.innerText()).replace(/\s+/g, ' ')), `summary reads "${await toggle.innerText()}"`)
    await toggle.click()
    must(/example-standards\.pdf#chunk9/.test(await page.getByTestId('sources-searched').innerText()), 'searched passages not listed')
    await toggle.click()
  }, page)
  await rec.check('reading', 'Research: newest answer in view with its evidence collapsed', async () => {
    await mustBeIn(page, 'Research')
    return readable(await measure(page, 'so there is no grounded answer'), 'research')
  }, page)

  // Review decisions: pending is explicit; decided collapses to a persistent summary; the record is intact.
  let rejected
  await rec.check('review', 'a result that needs review says so and offers the decision', async () => {
    const flag = page.getByTestId('review-flag').first()
    await page.getByTestId('review-reject').first().waitFor({ timeout: 8000 })
    must(/needs your review/i.test(await flag.innerText()), 'the pending result does not say review is required')
  }, page)
  await rec.check('review', 'rejected: collapses to a one-line decision that opens to the exact note, reviewer and time', async () => {
    const flag = page.getByTestId('review-flag').first()
    const before = (await flag.boundingBox()).height
    await page.getByTestId('review-note').first().fill('Riser length is wrong: sheet A-101 says 35 feet, not 25.')
    await page.getByTestId('review-reject').first().click()
    await page.getByTestId('review-state').first().waitFor({ timeout: 8000 })
    await page.waitForTimeout(300)
    const after = (await flag.boundingBox()).height
    await rec.shot(page, '04-review-rejected-collapsed')
    const text = (await flag.innerText()).replace(/\s+/g, ' ')
    must(/rejected/i.test(text) && /Ann/.test(text), `summary reads "${text.slice(0, 120)}"`)
    must(await flag.locator('input, [data-testid=review-approve], [data-testid=review-reject]').count() === 0, 'decision controls are still shown after the decision')
    must(after <= 44, `the decided review still occupies ${Math.round(after)}px (was ${Math.round(before)}px while pending); expected one line`)
    const toggle = page.getByTestId('review-decision-toggle').first()
    must(await toggle.count() === 1 && await toggle.getAttribute('aria-expanded') === 'false', 'the decision summary is not an expandable control')
    await toggle.focus()
    await page.keyboard.press('Enter')
    const record = (await page.getByTestId('review-record').first().innerText()).replace(/\s+/g, ' ')
    await rec.shot(page, '04-review-rejected-open')
    must(/Rejected/.test(record) && /Ann/.test(record) && /Riser length is wrong: sheet A-101 says 35 feet, not 25\./.test(record), `record reads "${record.slice(0, 160)}"`)
    must(await page.getByTestId('review-record').first().locator('time[datetime]').count() === 1, 'the record has no timestamp')
    rejected = (await api('/api/review/queue', annToken)).body.queue.find((q) => q.state === 'rejected')
    must(rejected?.decision?.note === 'Riser length is wrong: sheet A-101 says 35 feet, not 25.' && rejected.decision.reviewer_name === 'Ann', 'the saved decision does not match what was entered')
    await page.keyboard.press('Enter')
    return `${Math.round(before)}px pending -> ${Math.round(after)}px decided`
  }, page)

  // Document Extraction: the upload acknowledgement.
  await rec.check('uploads', 'Document Extraction: a 45-sheet upload is acknowledged compactly, not as a sheet enumeration', async () => {
    await goHome(page)
    await pick(page, 'Document Extraction')
    await page.locator('main input[type=file]').first().setInputFiles(pdf('harbor-45-sheets.pdf'))
    await page.getByText('Uploaded harbor-45-sheets.pdf').first().waitFor({ timeout: 20000 })
    await rec.shot(page, '05-extraction-reading')
    await uploadRead(page, 'harbor-45-sheets.pdf', 44, 45)
    await page.waitForTimeout(600)
    await rec.shot(page, '05-extraction-acknowledged')
    const h = await page.evaluate(() => {
      const el = document.querySelector('main [data-testid=attachment]') || [...document.querySelectorAll('main *')].filter((e) => e.children.length === 0 && e.textContent.includes('Read 44 of 45 sheets from')).pop()
      const turn = el.closest('[data-testid=turn]') || el.closest('.animate-fade-up')
      return Math.round(turn.getBoundingClientRect().height)
    })
    must(h <= 320, `the upload acknowledgement is ${h}px tall`)
    const status = (await page.getByTestId('attachment-status').innerText()).replace(/\s+/g, ' ')
    must(/44 of 45 sheets indexed/.test(status) && /1 not read/.test(status), `status reads "${status}"`)
    must(!/flagged/i.test(status), 'an older-shape result shows a flagged figure it does not carry')
    return `${h}px: ${status}`
  }, page)
  await rec.check('uploads', 'Document Extraction: sheets, extracted fields and provenance open on demand', async () => {
    const toggle = page.getByTestId('attachment-details-toggle')
    must(await toggle.count() === 1 && await toggle.getAttribute('aria-expanded') === 'false', 'no collapsed Details control on the attachment')
    await toggle.click()
    must(await page.getByTestId('attachment-sheets').locator('li').count() === 45, 'the sheet list is not complete')
    const sheets = await page.getByTestId('attachment-sheets').innerText()
    must(/A-101/.test(sheets) && /A-145/.test(sheets) && /not read/.test(sheets) && /read by OCR/.test(sheets), 'sheet detail is incomplete')
    const record = await page.getByTestId('attachment-record').innerText()
    must(/Callouts \(132\)/.test(record) && /Spaces \(88\)/.test(record) && /Harbor House \(fictional\)/.test(record), 'the extraction record lost its fields')
    must(/extracted from harbor-45-sheets\.pdf/.test(await page.getByTestId('attachment').innerText()), 'provenance is not in the detail')
    await rec.shot(page, '05-extraction-details-open')
    await toggle.click()
    must(!(await page.getByTestId('attachment-sheets').isVisible()), 'Details did not close')
  }, page)
  await rec.check('uploads', 'Document Extraction: the upload review can be approved where the upload is', async () => {
    await page.getByTestId('review-note').fill('Sheet index checked')
    await page.getByTestId('review-approve').click()
    await page.getByTestId('review-state').waitFor({ timeout: 8000 })
    must(/approved/i.test(await page.getByTestId('review-flag').innerText()), 'not shown as approved')
  }, page)
  await rec.check('reading', 'Document Extraction: later answers are not followed by the document card', async () => {
    await send(page, 'DOC first question about the set', 'Heard: DOC first question about the set')
    await send(page, 'DOC second question about the set', 'Heard: DOC second question about the set')
    await rec.shot(page, '05-extraction-after-questions')
    await mustBeIn(page, 'Document Extraction')
    return readable(await measure(page, 'Heard: DOC second question about the set'), 'extraction')
  }, page)

  // Checklist Drafting: two uploads, setup in the header, a long report.
  await rec.check('setup', 'Checklist Drafting: after the first upload the setup is a header control, not part of the conversation', async () => {
    await goHome(page)
    await pick(page, 'Checklist Drafting')
    await page.getByTestId('checklist-entry').waitFor({ timeout: 10000 })
    await page.getByRole('button', { name: REAL_CHECKLIST }).click()
    await page.locator('[data-testid=checklist-entry] input[type=file]').setInputFiles(pdf('set-5-sheets.pdf'))
    await page.getByText('Uploaded set-5-sheets.pdf').first().waitFor({ timeout: 20000 })
    await uploadRead(page, 'set-5-sheets.pdf', 5, 5)
    await rec.shot(page, '06-checklist-after-upload')
    const where = await page.evaluate(() => {
      const t = document.querySelector('[data-testid=checklist-setup-toggle]')
      if (!t) return null
      return { inHeader: !!t.closest('header'), expanded: t.getAttribute('aria-expanded'), top: Math.round(t.getBoundingClientRect().top) }
    })
    must(where, 'no setup control once the conversation has begun')
    must(where.inHeader, `the setup control is in the conversation (y=${where.top}), not in the capability header`)
    must(where.expanded === 'false', 'the setup is expanded by default in a conversation')
    return readable(await measure(page, await page.getByTestId('attachment-status').count() ? '5 of 5 sheets indexed' : 'Read 5 of 5 sheets from'), 'after first upload')
  }, page)
  await rec.check('setup', 'Checklist Drafting: setup reopens with its state (checklist, documents) and closes from the keyboard', async () => {
    const toggle = await openSetup(page, 'checklist-setup')
    const entry = page.getByTestId('checklist-entry')
    must(await entry.isVisible(), 'the setup panel did not open')
    must(await page.getByRole('button', { name: REAL_CHECKLIST }).getAttribute('aria-pressed') === 'true', 'the selected checklist was lost')
    must(/Using this conversation's uploaded documents/.test(await entry.innerText()), 'the uploaded document is no longer associated')
    must(await page.getByRole('button', { name: 'Run checklist' }).isEnabled(), 'Run checklist is not enabled although its prerequisites are met')
    await rec.shot(page, '06-checklist-setup-open')
    const panel = await toggle.getAttribute('aria-controls')
    must(panel && await page.evaluate((id) => !!document.getElementById(id), panel), 'toggle does not name its panel')
    await page.keyboard.press('Escape')
    must(await toggle.getAttribute('aria-expanded') === 'false', 'Escape did not close the setup')
    must(await toggle.evaluate((el) => document.activeElement === el), 'focus did not return to the setup control')
    await page.keyboard.press('Enter')
    must(await toggle.getAttribute('aria-expanded') === 'true', 'Enter did not reopen the setup')
    await page.keyboard.press('Space')
    must(await toggle.getAttribute('aria-expanded') === 'false', 'Space did not close the setup')
  }, page)
  await rec.check('uploads', 'Checklist Drafting: a second upload is added from the setup and reported in place', async () => {
    await openSetup(page, 'checklist-setup')
    await page.locator('[data-testid=checklist-entry] input[type=file]').setInputFiles(pdf('spec-12-sheets.pdf'))
    await page.getByText('Uploaded spec-12-sheets.pdf').first().waitFor({ timeout: 20000 })
    await uploadRead(page, 'spec-12-sheets.pdf', 11, 12)
    await page.waitForTimeout(500)
    await rec.shot(page, '06-checklist-two-uploads')
    return readable(await measure(page, await page.getByTestId('attachment-status').count() ? '11 of 12 sheets indexed' : 'Read 11 of 12 sheets from'), 'after second upload')
  }, page)
  await rec.check('reading', 'Checklist Drafting: the report is read from its first line; no setup form follows it', async () => {
    await openSetup(page, 'checklist-setup')
    await page.getByRole('button', { name: 'Run checklist' }).click()
    await page.getByText('Limits of this report').first().waitFor({ timeout: 20000 })
    await settled(page)
    await rec.shot(page, '06-checklist-report')
    must(await page.getByTestId('checklist-setup-toggle').getAttribute('aria-expanded') === 'false', 'the setup stayed open over the result')
    return readable(await measure(page, 'Limits of this report'), 'checklist report')
  }, page)
  await rec.check('reading', 'Checklist Drafting: a follow-up question after the report stays readable', async () => {
    await send(page, 'CHK which requirements are missing?', 'Heard: CHK which requirements are missing?')
    await rec.shot(page, '06-checklist-follow-up')
    await mustBeIn(page, 'Checklist Drafting')
    return readable(await measure(page, 'Heard: CHK which requirements are missing?'), 'checklist follow-up')
  }, page)

  // Plan Review: upload, review, approve.
  await rec.check('reading', 'Plan Review: the review result is in view with the setup in the header', async () => {
    await goHome(page)
    await pick(page, 'Plan Review')
    await page.getByTestId('plan-review-file').setInputFiles(pdf('plan-8-sheets.pdf'))
    await page.getByText('Uploaded plan-8-sheets.pdf').first().waitFor({ timeout: 20000 })
    await uploadRead(page, 'plan-8-sheets.pdf', 8, 8)
    await openSetup(page, 'plan-review-setup')
    await page.getByTestId('plan-review-run').click()
    await page.getByTestId('plan-review-coverage-summary').waitFor({ timeout: 20000 })
    await settled(page)
    await rec.shot(page, '07-plan-review-result')
    await mustBeIn(page, 'Plan Review')
    return readable(await measure(page, '2 possible issue(s) on 40 sheet(s).'), 'plan review')
  }, page)
  let approved
  await rec.check('review', 'approved: one-line decision; exact note, reviewer and time on demand', async () => {
    const flag = page.getByTestId('review-flag').last()
    await page.getByTestId('review-note').last().fill('Checked F1 and F2 against the set')
    await page.getByTestId('review-approve').last().click()
    await flag.getByTestId('review-state').waitFor({ timeout: 8000 })
    await page.waitForTimeout(300)
    const h = (await flag.boundingBox()).height
    must(h <= 44, `the approved review occupies ${Math.round(h)}px; expected one line`)
    await flag.getByTestId('review-decision-toggle').click()
    const record = (await flag.getByTestId('review-record').innerText()).replace(/\s+/g, ' ')
    must(/Approved/.test(record) && /Ann/.test(record) && /Checked F1 and F2 against the set/.test(record), `record reads "${record.slice(0, 140)}"`)
    await rec.shot(page, '07-plan-review-approved-open')
    await flag.getByTestId('review-decision-toggle').click()
    approved = (await api('/api/review/queue', annToken)).body.queue.find((q) => q.decision?.note === 'Checked F1 and F2 against the set')
    must(approved?.state === 'approved', 'the approval was not saved')
  }, page)

  // ═══ 3. Refreshed sessions ═══════════════════════════════════════════════════════════════════════════
  await rec.check('refresh', 'reload in a Plan Review conversation: same conversation, same capability, decision intact', async () => {
    await page.reload({ waitUntil: 'load' })
    await page.getByTestId('sidebar').waitFor({ state: 'visible', timeout: 20000 })
    await page.getByTestId('plan-review-coverage-summary').waitFor({ timeout: 15000 })
      .catch(() => { throw new Error('the conversation did not come back after reload') })
    await settled(page)
    await mustBeIn(page, 'Plan Review')
    const flag = page.getByTestId('review-flag').last()
    await flag.getByTestId('review-state').waitFor({ timeout: 8000 })
    const text = (await flag.innerText()).replace(/\s+/g, ' ')
    must(/approved/i.test(text) && /Checked F1 and F2 against the set/.test(text), `after reload the decision reads "${text.slice(0, 120)}"`)
    await rec.shot(page, '08-plan-review-after-reload')
    return readable(await measure(page, '2 possible issue(s) on 40 sheet(s).'), 'after reload')
  }, page)
  await rec.check('review', 'collapsing, expanding and reloading never altered the saved decisions', async () => {
    const queue = (await api('/api/review/queue', annToken)).body.queue
    for (const was of [rejected, approved]) {
      must(was, 'an earlier review step did not record a decision to compare')
      const now = queue.find((q) => q.message_id === was.message_id)
      must(now && JSON.stringify(now.decision) === JSON.stringify(was.decision) && now.artifact_hash === was.artifact_hash && now.state === was.state,
        `decision on ${was.message_id} changed: ${JSON.stringify(was.decision)} -> ${JSON.stringify(now?.decision)}`)
    }
    return 'reviewer, note, timestamp and result hash identical'
  })

  // ═══ 4. Capability isolation ═════════════════════════════════════════════════════════════════════════
  const before = await conversationsOf(annToken)
  const checklistId = await convId(/set-5-sheets/)
  const checklistMessages = (await api(`/api/conversations/${checklistId}`, annToken)).body.messages.length
  await rec.check('isolation', 'Recents reopens the Checklist Drafting conversation as itself', async () => {
    await openRecent(page, /set-5-sheets\.pdf/)
    await page.getByText('Heard: CHK which requirements are missing?').waitFor({ timeout: 15000 })
    await mustBeIn(page, 'Checklist Drafting')
    must(await page.getByText('Uploaded set-5-sheets.pdf').count() === 1 && await page.getByText('Uploaded spec-12-sheets.pdf').count() === 1, 'its uploads are not both in the history')
    await openSetup(page, 'checklist-setup')
    must(await page.getByRole('button', { name: REAL_CHECKLIST }).getAttribute('aria-pressed') === 'true', 'its checklist selection was not restored')
    await page.keyboard.press('Escape')
  }, page)
  await rec.check('isolation', 'Checklist Drafting conversation open, choose Plan Review -> a fresh Plan Review workspace', async () => {
    await pick(page, 'Plan Review')
    await page.waitForTimeout(500)
    await rec.shot(page, '09-switch-checklist-to-plan-review')
    await mustBeIn(page, 'Plan Review')
    const leaked = await page.evaluate(() => ['Uploaded set-5-sheets.pdf', 'Uploaded spec-12-sheets.pdf', 'Heard: CHK which requirements are missing?', 'Limits of this report']
      .filter((t) => [...document.querySelectorAll('main *')].some((e) => e.children.length === 0 && e.textContent.includes(t) && e.getClientRects().length)))
    must(leaked.length === 0, `the Plan Review view still shows the Checklist Drafting conversation: ${leaked.join(' | ')}`)
    must(await page.getByTestId('plan-review-entry').isVisible(), 'the fresh Plan Review entry view is not shown')
    must(/Upload the plan first/.test(await page.getByTestId('plan-review-entry').innerText()), "the other capability's documents were carried into Plan Review")
    must(await page.getByTestId('plan-review-run').isDisabled(), 'Plan Review can be run against documents uploaded in another capability')
  }, page)
  await rec.check('isolation', 'switching deleted or changed nothing: same conversations, same messages', async () => {
    const after = await conversationsOf(annToken)
    must(JSON.stringify(after.map((c) => [c.id, c.mode, c.title]).sort()) === JSON.stringify(before.map((c) => [c.id, c.mode, c.title]).sort()), 'the conversation list changed')
    must((await api(`/api/conversations/${checklistId}`, annToken)).body.messages.length === checklistMessages, 'the checklist conversation lost or gained messages')
    return `${after.length} conversations, ${checklistMessages} messages in the checklist conversation`
  })
  for (const label of CAPABILITIES) {
    await rec.check('isolation', `from the open Checklist Drafting conversation, choosing ${label}`, async () => {
      await openRecent(page, /set-5-sheets\.pdf/)
      await page.getByText('Uploaded set-5-sheets.pdf').waitFor({ timeout: 15000 })
      await pick(page, label)
      await page.waitForTimeout(400)
      await mustBeIn(page, label)
      const shown = await page.getByText('Uploaded set-5-sheets.pdf').count()
      if (label === 'Checklist Drafting') { must(shown === 1, 'choosing its own capability left the conversation'); return 'stays in its own conversation' }
      must(shown === 0, `${label} is showing the Checklist Drafting conversation's messages`)
      return 'fresh workspace'
    }, page)
  }
  await rec.check('isolation', 'back and forward move between workspaces; reload stays put', async () => {
    await openRecent(page, /set-5-sheets\.pdf/)
    await page.getByText('Uploaded set-5-sheets.pdf').waitFor({ timeout: 15000 })
    await pick(page, 'Plan Review')
    await pick(page, 'Research')
    await mustBeIn(page, 'Research')
    await page.goBack()
    await page.waitForTimeout(500)
    must(await page.getByTestId('sidebar').count() === 1, 'Back left the application')
    await mustBeIn(page, 'Plan Review')
    must(await page.getByTestId('plan-review-entry').isVisible() && await page.getByText('Uploaded set-5-sheets.pdf').count() === 0, 'Back did not return to the empty Plan Review workspace')
    await page.goBack()
    await page.getByText('Uploaded set-5-sheets.pdf').waitFor({ timeout: 15000 }).catch(() => { throw new Error('Back did not return to the Checklist Drafting conversation') })
    await mustBeIn(page, 'Checklist Drafting')
    await page.goForward()
    await page.waitForTimeout(500)
    await mustBeIn(page, 'Plan Review')
    must(await page.getByText('Uploaded set-5-sheets.pdf').count() === 0, 'Forward showed the conversation inside Plan Review')
    await page.reload({ waitUntil: 'load' })
    await page.getByTestId('sidebar').waitFor({ state: 'visible', timeout: 20000 })
    await page.getByTestId('plan-review-entry').waitFor({ timeout: 10000 }).catch(() => { throw new Error('reload in an empty Plan Review workspace did not return to it') })
    await mustBeIn(page, 'Plan Review')
    await page.goBack()
    await page.getByText('Uploaded set-5-sheets.pdf').waitFor({ timeout: 15000 }).catch(() => { throw new Error('Back after a reload did not return to the conversation') })
    await mustBeIn(page, 'Checklist Drafting')
  }, page)
  await rec.check('isolation', 'a conversation started by an upload in Checklist Drafting is still Checklist Drafting after reload', async () => {
    await goHome(page)
    await pick(page, 'Checklist Drafting')
    await page.getByTestId('checklist-entry').waitFor({ timeout: 10000 })
    await page.locator('[data-testid=checklist-entry] input[type=file]').setInputFiles(pdf('unrun-3-sheets.pdf'))
    await uploadRead(page, 'unrun-3-sheets.pdf', 3, 3)
    await mustBeIn(page, 'Checklist Drafting')
    await page.reload({ waitUntil: 'load' })
    await page.getByTestId('sidebar').waitFor({ state: 'visible', timeout: 20000 })
    if (await page.getByText('Uploaded unrun-3-sheets.pdf').count() === 0) await openRecent(page, /unrun-3-sheets\.pdf/)
    await page.getByText('Uploaded unrun-3-sheets.pdf').waitFor({ timeout: 15000 })
    await mustBeIn(page, 'Checklist Drafting')
    await pick(page, 'Research')
    await openRecent(page, /unrun-3-sheets\.pdf/)
    await page.getByText('Uploaded unrun-3-sheets.pdf').waitFor({ timeout: 15000 })
    await mustBeIn(page, 'Checklist Drafting')
  }, page)
  await rec.check('isolation', 'text typed in one workspace is not carried into a conversation opened from Recents', async () => {
    await goHome(page)
    await pick(page, 'Research')
    await page.locator('textarea').fill('half-typed research question')
    await openRecent(page, /QA-ONE/)
    await page.getByText('Heard: QA-ONE what is the retention period?').waitFor({ timeout: 15000 })
    await mustBeIn(page, 'Grounded Q&A')
    must(await page.locator('textarea').inputValue() === '', `the Research draft followed into the Grounded Q&A conversation: "${await page.locator('textarea').inputValue()}"`)
  }, page)
  await rec.check('isolation', 'an answer to a question asked in Grounded Q&A does not open inside Research', async () => {
    await goHome(page)
    await pick(page, 'Grounded Q&A')
    // hold the submission so the user can change capability before the server replies
    let release
    const held = new Promise((r) => { release = r })
    await page.route('**/api/jobs', async (route) => { if (route.request().method() === 'POST') await held; await route.continue() })
    await page.locator('textarea').fill('RACE question asked in Grounded QA')
    await page.getByRole('button', { name: 'Send' }).click()
    await pick(page, 'Research')
    release()
    await page.waitForTimeout(2500)
    await page.unroute('**/api/jobs')
    await rec.shot(page, '09-race-research-stays-empty')
    await mustBeIn(page, 'Research')
    must(await page.getByText(/RACE question asked in Grounded QA/).locator('visible=true').count() === 0
      || !(await page.locator('main').innerText()).includes('RACE question asked in Grounded QA'), 'the Grounded Q&A question and answer appeared inside the Research workspace')
    must(await page.locator('textarea').isEnabled() && await page.getByRole('button', { name: RESEARCH_STARTERS[0], exact: true }).isVisible(), 'the Research workspace is not the empty, usable one')
    await openRecent(page, /RACE question asked/)
    await page.getByText('Heard: RACE question asked in Grounded QA').waitFor({ timeout: 15000 })
    await mustBeIn(page, 'Grounded Q&A')
  }, page)
  await rec.check('isolation', 'every conversation reopens from Recents with its original capability', async () => {
    const expect = [[/QA-ONE/, 'Grounded Q&A', 'Heard: QA-ONE'], [/GROUNDED_ANSWER riser/, 'Research', 'The rack room is 140 sq ft'],
      [/harbor-45-sheets/, 'Document Extraction', 'Heard: DOC second question'], [/set-5-sheets/, 'Checklist Drafting', 'Limits of this report'],
      [/plan-8-sheets/, 'Plan Review', '2 possible issue(s) on 40 sheet(s).']]
    for (const [name, label, text] of expect) {
      await openRecent(page, name)
      await page.getByText(text).first().waitFor({ timeout: 15000 })
      await mustBeIn(page, label)
    }
    return expect.map((e) => e[1]).join(', ')
  }, page)

  await rec.check('isolation', 'a server that records capabilities refuses a job of another capability, and the composer recovers', async () => {
    const conv = (await api(`/api/conversations/${checklistId}`, annToken)).body.conversation
    if (conv.capability === undefined) return 'not applicable: this server does not record a capability (the SPA enforces it alone)'
    must(conv.capability === 'checklist_draft' && conv.mode === 'checklist_draft', `the server recorded capability ${conv.capability}, mode ${conv.mode}`)
    await openRecent(page, /set-5-sheets\.pdf/)
    await page.getByText('Uploaded set-5-sheets.pdf').waitFor({ timeout: 15000 })
    // The interface cannot produce this request any more, so one is forged on the wire to prove the server's refusal is shown.
    let forged = false
    await page.route('**/api/jobs', async (route) => {
      const req = route.request()
      if (req.method() !== 'POST' || forged) return route.continue()
      forged = true
      await route.continue({ postData: JSON.stringify({ ...req.postDataJSON(), mode: 'research' }) })
    })
    rec.induced(true)
    await page.locator('textarea').fill('FORGED cross-capability job')
    await page.getByRole('button', { name: 'Send' }).click()
    await page.getByText(/This conversation belongs to Checklist Drafting/).first().waitFor({ timeout: 15000 })
    rec.induced(false)
    await page.unroute('**/api/jobs')
    await rec.shot(page, '09-server-refusal-shown')
    must(await page.locator('textarea').isEnabled(), 'the composer is disabled after the refusal')
    await send(page, 'CHK still works after the refusal', 'Heard: CHK still works after the refusal')
    must((await api(`/api/conversations/${checklistId}`, annToken)).body.messages.every((m) => m.meta?.mode !== 'research'), 'a research job was written into the checklist conversation')
    return 'refused with 409, message shown, next question answered'
  }, page)

  // ═══ 4b. Newer result shapes (additive fields), beside the older shapes exercised above ═══════════════
  await rec.check('new-fields', 'upload of a written document: the flagged count is explained, pages are text pages', async () => {
    await goHome(page)
    await pick(page, 'Document Extraction')
    await page.locator('main input[type=file]').first().setInputFiles(pdf('rom-5-pages-explained.pdf'))
    await uploadRead(page, 'rom-5-pages-explained.pdf', 5, 5)
    const status = (await page.getByTestId('attachment-status').innerText()).replace(/\s+/g, ' ')
    must(/5 of 5 sheets indexed/.test(status) && /5 flagged/.test(status), `status reads "${status}"`)
    must(!/limited/.test(await page.locator('main').innerText()), 'the explanation is on screen before it is asked for')
    await page.getByTestId('attachment-details-toggle').click()
    const flagged = (await page.getByTestId('attachment-flagged').innerText()).replace(/\s+/g, ' ')
    must(/read was limited/.test(flagged) && /not a problem found in the document/.test(flagged), `meaning reads "${flagged.slice(0, 120)}"`)
    must(/Page 1/.test(flagged) && /expected for a written document/.test(flagged), 'the per-sheet reasons are not listed')
    const sheets = (await page.getByTestId('attachment-sheets').innerText()).replace(/\s+/g, ' ')
    must(/Page 1 text page/.test(sheets) && !/untitled|other/.test(sheets), `sheet rows read "${sheets.slice(0, 80)}"`)
    await rec.shot(page, '11-upload-flagged-explained')
  }, page)
  await rec.check('new-fields', 'plan review with coverage: one coverage line; per-sheet table and "Not checked" on demand', async () => {
    await send(page, 'PLAN_REVIEW_COVERAGE please', '0 possible issue(s) on 3 sheet(s) with coverage.')
    const line = (await page.getByTestId('plan-review-coverage-line').innerText()).replace(/\s+/g, ' ')
    must(line === '3 indexed · 3 examined · 2 fully checked · 0 findings', `coverage line reads "${line}"`)
    const toggle = page.getByTestId('plan-review-sheet-coverage-toggle')
    must(await toggle.getAttribute('aria-expanded') === 'false', 'the per-sheet table is expanded by default')
    must(!/Building-code compliance is not checked/.test(await page.locator('main').innerText()), '"Not checked" is on screen before it is asked for')
    await rec.shot(page, '11-plan-review-coverage-collapsed')
    await toggle.focus()
    await page.keyboard.press('Enter')
    must(await page.getByTestId('plan-review-coverage-row').count() === 3, 'the table does not have one row per sheet')
    const table = (await page.getByTestId('plan-review-coverage-table').innerText()).replace(/\s+/g, ' ')
    must(/A100/.test(table) && /Site plan/.test(table) && /text layer/.test(table) && /partly checked/.test(table) && /Visual read: failed \(the vision model did not answer\)/.test(table), `table reads "${table.slice(0, 200)}"`)
    must(/Building-code compliance is not checked/.test(await page.getByTestId('plan-review-not-checked').innerText()), '"Not checked" list missing')
    must(/3 suggestions from the visual read were discarded after verification\./.test(await page.getByTestId('plan-review-discarded').innerText()), 'discarded count missing')
    await rec.shot(page, '11-plan-review-coverage-open')
    must(!(await page.content()).includes('SECRET_CANDIDATE_CLAIM'), 'a rejected candidate is present in the page')
    must(await page.evaluate(() => document.scrollingElement.scrollWidth - innerWidth) <= 1, 'the coverage table makes the page scroll sideways')
    return line
  }, page)
  await rec.check('new-fields', 'the download is labelled for what the file is', async () => {
    const report = (await page.getByTestId('annotated-plan').last().innerText()).trim()
    must(report === 'Download review report (PDF)', `a report-only export with no marks is labelled "${report}"`)
    await send(page, 'PLAN_REVIEW_MARKED please', '1 possible issue(s) on 3 sheet(s) with coverage.')
    const marked = (await page.getByTestId('annotated-plan').last().innerText()).trim()
    must(marked === 'Download annotated plan (PDF)', `an export with marks is labelled "${marked}"`)
    return `${report} / ${marked}`
  }, page)
  await rec.check('new-fields', 'an older-shape plan review renders as before: no coverage line, original download label', async () => {
    await send(page, 'PLAN_REVIEW_LEGACY_FILE please', 'Nothing was flagged on 2 sheet(s), older shape.')
    const turn = page.locator('[data-testid=turn], .animate-fade-up').last()
    must(await turn.getByTestId('plan-review-coverage').count() === 1, 'the "What was reviewed" block is gone')
    must(await turn.getByTestId('plan-review-coverage-line').count() === 0 && await turn.getByTestId('plan-review-sheet-coverage').count() === 0, 'coverage detail invented for a result that has none')
    const label = (await turn.getByTestId('annotated-plan').innerText()).trim()
    must(label === 'Download the annotated plan (PDF)', `label reads "${label}"`)
    return readable(await measure(page, 'Nothing was flagged on 2 sheet(s), older shape.'), 'older shape')
  }, page)

  // ═══ 5. Starters never live in a conversation (all five capabilities) ════════════════════════════════
  await rec.check('starters', 'no starter suggestion is part of any conversation, in any of the five capabilities', async () => {
    const all = [...QA_STARTERS, ...RESEARCH_STARTERS]
    for (const name of [/QA-ONE/, /GROUNDED_ANSWER riser/, /harbor-45-sheets/, /set-5-sheets/, /plan-8-sheets/]) {
      await openRecent(page, name)
      await page.waitForTimeout(300)
      const n = await visibleCount(page, all) + await page.locator('main [data-testid=suggestion-card]:visible').count()
      must(n === 0, `${n} starter(s) visible inside the ${name} conversation`)
    }
    await goHome(page)
    await send(page, 'HOME question from the neutral home', 'Heard: HOME question from the neutral home')
    must(await page.locator('main [data-testid=suggestion-card]:visible').count() === 0, 'home starters remain in the conversation')
    return readable(await measure(page, 'Heard: HOME question from the neutral home'), 'home conversation')
  }, page)
  await rec.check('starters', 'separate from the checklist-example dismissal: the example checklist is still offered and dismissible', async () => {
    await goHome(page)
    await pick(page, 'Checklist Drafting')
    await page.getByTestId('checklist-entry').waitFor({ timeout: 10000 })
    must(await page.getByTestId('dismiss-example-example_document_package_review').count() === 1, 'the example checklist (or its Dismiss) is gone')
    must(await page.getByRole('button', { name: REAL_CHECKLIST }).getAttribute('aria-pressed') !== 'true', "a fresh workspace inherited another conversation's checklist selection")
  }, page)

  // the checklist conversation's newest answer depends on whether the server-refusal check above applied
  const CHECKLIST_LAST = (await api(`/api/conversations/${checklistId}`, annToken)).body.messages.some((m) => m.content === 'Heard: CHK still works after the refusal')
    ? 'Heard: CHK still works after the refusal' : 'Heard: CHK which requirements are missing?'
  // ═══ 6. Narrow window (390x760): every capability's conversation, reopened ═══════════════════════════
  await page.setViewportSize(NARROW)
  await page.waitForTimeout(400)
  for (const [name, label, text] of [[/QA-ONE/, 'Grounded Q&A', 'Heard: QA after the long one'], [/GROUNDED_ANSWER riser/, 'Research', 'so there is no grounded answer'],
    [/harbor-45-sheets/, 'Document Extraction', 'Heard: DOC second question about the set'], [/set-5-sheets/, 'Checklist Drafting', CHECKLIST_LAST],
    [/plan-8-sheets/, 'Plan Review', '2 possible issue(s) on 40 sheet(s).']]) {
    await rec.check('narrow', `${label} conversation at 390x760: newest answer in view, composer anchored, no sideways scroll`, async () => {
      await openRecent(page, name)
      await page.getByText(text).first().waitFor({ timeout: 15000 })
      await settled(page)
      await rec.shot(page, `10-narrow-${label.toLowerCase().replace(/[^a-z]+/g, '-')}`)
      await mustBeIn(page, label)
      const clipped = await page.evaluate(() => { const h = document.querySelector('main header'); return h.scrollWidth - h.clientWidth })
      must(clipped <= 1, `the capability header overflows by ${clipped}px`)
      return readable(await measure(page, text), `narrow ${label}`)
    }, page)
  }
  await rec.check('narrow', 'Checklist Drafting setup opens within the narrow window and keeps its state', async () => {
    await openRecent(page, /set-5-sheets/)
    await page.getByText('Uploaded set-5-sheets.pdf').waitFor({ timeout: 15000 })
    const toggle = await openSetup(page, 'checklist-setup')
    const box = await page.getByTestId('checklist-entry').boundingBox()
    await rec.shot(page, '10-narrow-checklist-setup-open')
    must(box && box.x >= 0 && box.x + box.width <= NARROW.width + 1, `the setup panel is wider than the window (${Math.round(box?.x)}..${Math.round((box?.x || 0) + (box?.width || 0))})`)
    must(await page.getByRole('button', { name: REAL_CHECKLIST }).getAttribute('aria-pressed') === 'true', 'the selected checklist was lost')
    must(await page.evaluate(() => document.scrollingElement.scrollWidth - innerWidth) <= 1, 'sideways page scroll with the setup open')
    await toggle.click()
  }, page)
  await rec.check('narrow', 'a new question at 390x760 lands in view', async () => {
    await openRecent(page, /QA-ONE/)
    await send(page, 'QA narrow follow-up', 'Heard: QA narrow follow-up')
    await rec.shot(page, '10-narrow-after-send')
    return readable(await measure(page, 'Heard: QA narrow follow-up'), 'narrow send')
  }, page)
  for (const label of [null, ...CAPABILITIES]) {
    await rec.check('narrow', `${label || 'home'} empty workspace at 390x760: no sideways scroll`, async () => {
      await goHome(page)
      if (label) await pick(page, label)
      await page.waitForTimeout(300)
      if (label === 'Grounded Q&A' || !label) await rec.shot(page, `10-narrow-empty-${(label || 'home').toLowerCase().replace(/[^a-z]+/g, '-')}`)
      const over = await page.evaluate(() => document.scrollingElement.scrollWidth - innerWidth)
      must(over <= 1, `page is ${over}px wider than the window`)
    }, page)
  }
  // The sidebar header must hold the logo beside the collapse control: expanded, collapsed, and opened over a narrow page.
  const headerFit = () => page.evaluate(() => {
    const side = document.querySelector('[data-testid=sidebar]')
    const head = side.firstElementChild
    const hr = head.getBoundingClientRect()
    const kids = [...head.querySelectorAll('button')].map((b) => b.getBoundingClientRect())
    const art = head.querySelector('img, svg')?.getBoundingClientRect()
    const inside = kids.every((r) => r.left >= hr.left - 0.5 && r.right <= hr.right + 0.5 && r.top >= hr.top - 0.5 && r.bottom <= hr.bottom + 0.5)
    const overlap = kids.length > 1 && kids[0].right > kids[1].left + 0.5
    return { inside, overlap, clipped: head.scrollWidth - head.clientWidth, art: art ? Math.round(art.width) : 0, width: Math.round(hr.width) }
  })
  for (const [name, prepare] of [
    ['narrow, opened over the page', async () => { await goHome(page); await page.getByTitle('Expand sidebar').first().click(); await page.getByTestId('sidebar-scrim').waitFor({ timeout: 5000 }); await page.waitForTimeout(450) }],
    ['narrow rail', async () => { if (await page.getByTestId('sidebar-scrim').count()) await page.getByTestId('sidebar-scrim').click({ position: { x: 370, y: 400 } }); await page.waitForTimeout(450) }],
    ['desktop expanded', async () => { await page.setViewportSize(DESKTOP); await page.waitForTimeout(500) }],
    ['desktop collapsed', async () => { await page.getByTitle('Collapse sidebar').click(); await page.getByTitle('Expand sidebar').waitFor({ timeout: 5000 }); await page.waitForTimeout(450) }],
  ]) {
    await rec.check('brand', `sidebar header holds the logo without clipping or overlap (${name})`, async () => {
      await prepare()
      const f = await headerFit()
      await rec.shot(page, `12-sidebar-header-${name.replace(/[^a-z]+/g, '-')}`, { clip: { x: 0, y: 0, width: 300, height: 80 } })
      must(f.art > 0, 'no logo in the sidebar header')
      must(f.inside && !f.overlap && f.clipped <= 1, `logo ${f.art}px in a ${f.width}px header: inside=${f.inside} overlap=${f.overlap} clipped=${f.clipped}px`)
      return `logo ${f.art}px in a ${f.width}px header`
    }, page)
  }
  if (await page.getByTitle('Expand sidebar').count()) { await page.getByTitle('Expand sidebar').first().click(); await page.waitForTimeout(450) }
  await page.setViewportSize(DESKTOP)

  // ═══ 7. Clean run ════════════════════════════════════════════════════════════════════════════════════
  await rec.check('hygiene', 'no console errors and no unexpected network errors during the run', async () => {
    must(rec.consoleErrors.length === 0, `console errors: ${rec.consoleErrors.slice(0, 3).join(' || ')}`)
    must(rec.networkErrors.length === 0, `network errors: ${rec.networkErrors.slice(0, 3).join(' || ')}`)
  })
  await ctx.close()
} finally {
  if (browser) await browser.close().catch(() => {})
  reap(bff); reap(ui)
}
const summary = rec.finish({ bundle, ui: UI })
writeFileSync(path.join(OUT, `${LABEL}-summary.txt`), `${LABEL} bundle=${bundle} ${summary.passed}/${summary.checks} passed\n`)
process.exit(summary.failed ? 1 : 0)
