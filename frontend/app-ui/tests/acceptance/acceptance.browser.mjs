// UI acceptance for a built ALIS frontend, driven in real Chromium against the DEPLOYED BFF code running on a
// disposable SQLite database with a stubbed orchestrator transport (tests/integration/harness_ui.py).
// The same script runs against any build (ALIS_UI_DIR), so the deployed bundle and a candidate are judged by
// identical checks. Every check is independent: a missing feature fails its own check and the run continues.
//
// Covers: sign-in + session/conversation restoration, dialog rounded silhouette at top/middle/bottom on a
// desktop and a narrow viewport, select chevron inset + keyboard operation, composer recovery after a failed
// request, persisted UI state, collapsible capability setup, review approve/reject + provenance, the
// provider-disabled state, example-checklist dismissal persistence, and narrow layout.
import { chromium } from 'playwright'
import path from 'node:path'
import { readdirSync, writeFileSync } from 'node:fs'
import { freePort, start, waitFor, reap, signIn, recorder, must, PW } from './lib.mjs'

const UI = process.env.ALIS_UI_DIR
const BFF_ROOT = process.env.ALIS_BFF_ROOT
const LABEL = process.env.ALIS_LABEL || 'build'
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
const DESKTOP = { width: 1366, height: 640 }
const NARROW = { width: 600, height: 560 }
let browser

async function api(pathname, token, init = {}) {
  const r = await fetch(`http://127.0.0.1:${BFF}${pathname}`, {
    ...init, headers: { 'Content-Type': 'application/json', ...(token ? { Authorization: `Bearer ${token}` } : {}) },
  })
  return { status: r.status, body: await r.json().catch(() => null) }
}
async function send(page, text) {
  await page.locator('textarea').fill(text)
  await page.getByRole('button', { name: 'Send' }).click()
}
async function newConversation(page) {
  const nav = page.getByTestId('nav-new-conversation')
  if (await nav.isVisible().catch(() => false)) await nav.click()
  else await page.getByTitle('New conversation').first().click()
}
async function pickMode(page, label) {
  await page.getByRole('button', { name: label }).first().click()
}

// The element that actually scrolls inside an open dialog, and the bordered box the user sees as "the dialog".
async function dialogGeometry(page, modalTestid, panelTestid) {
  return page.evaluate(([m, p]) => {
    const modal = document.querySelector(`[data-testid="${m}"]`)
    const panel = document.querySelector(`[data-testid="${p}"]`)
    if (!modal || !panel) return null
    let scroller = null
    for (const el of [panel, ...panel.querySelectorAll('*'), ...modal.querySelectorAll('*'), modal]) {
      const cs = getComputedStyle(el)
      if (/(auto|scroll)/.test(cs.overflowY) && el.scrollHeight > el.clientHeight + 4 && (el === panel || el.contains(panel))) { scroller = el; break }
    }
    const r = panel.getBoundingClientRect()
    const cs = getComputedStyle(panel)
    const radii = [cs.borderTopLeftRadius, cs.borderTopRightRadius, cs.borderBottomLeftRadius, cs.borderBottomRightRadius].map(parseFloat)
    return {
      scrollerIsPanel: scroller === panel,
      scrollable: !!scroller,
      max: scroller ? scroller.scrollHeight - scroller.clientHeight : 0,
      top: scroller ? scroller.scrollTop : 0,
      panel: { top: r.top, bottom: r.bottom, left: r.left, right: r.right },
      radii, border: parseFloat(cs.borderTopWidth), vh: innerHeight, vw: innerWidth,
      pageScroll: document.scrollingElement.scrollTop,
    }
  }, [modalTestid, panelTestid])
}
async function scrollDialog(page, modalTestid, panelTestid, fraction) {
  await page.evaluate(([m, p, f]) => {
    const modal = document.querySelector(`[data-testid="${m}"]`)
    const panel = document.querySelector(`[data-testid="${p}"]`)
    for (const el of [panel, ...panel.querySelectorAll('*'), ...modal.querySelectorAll('*'), modal]) {
      const cs = getComputedStyle(el)
      if (/(auto|scroll)/.test(cs.overflowY) && el.scrollHeight > el.clientHeight + 4 && (el === panel || el.contains(panel))) {
        el.scrollTop = Math.round((el.scrollHeight - el.clientHeight) * f); return
      }
    }
  }, [modalTestid, panelTestid, fraction])
  await page.waitForTimeout(150)
}

try {
  await Promise.all([waitFor(bff, /READY /), waitFor(ui, /Local:/)])
  browser = await chromium.launch()
  const ctx = await browser.newContext({ viewport: DESKTOP })
  await ctx.tracing.start({ screenshots: true, snapshots: true })
  const page = await ctx.newPage()
  rec.watch(page, 'ann')

  // An admin offers one connector type, so the Connectors dialog has its select and is tall enough to scroll.
  const admin = (await api('/api/auth/login', null, { method: 'POST', body: JSON.stringify({ username: 'admin', password: PW }) })).body
  const typeIds = ((await api('/api/admin/connectors', admin.token)).body?.types || []).map((t) => t.id)
  for (const id of typeIds.slice(0, 3)) await api(`/api/admin/connector-types/${id}/approved`, admin.token, { method: 'POST', body: JSON.stringify({ enabled: true }) })

  // ── 1. sign-in, session and conversation persistence ───────────────────────────────────────────────
  await rec.check('session', 'sign in', async () => { await signIn(page, URL, 'ann') }, page)
  await rec.shot(page, '01-landing-desktop')
  // The title the bundle was built with (index.html). A branded build sets ALIS_EXPECTED_TITLE.
  const expectedTitle = process.env.ALIS_EXPECTED_TITLE || 'ALIS'
  await rec.check('session', 'branding: document title', async () => {
    const t = await page.title()
    must(t.toLowerCase().includes(expectedTitle.toLowerCase()), `title is "${t}", expected ${expectedTitle}`)
    return t
  })
  await rec.check('session', 'session restored after reload', async () => {
    await page.reload({ waitUntil: 'load' })
    await page.getByTestId('sidebar').waitFor({ state: 'visible', timeout: 20000 })
    must(await page.locator('input[autocomplete="username"]').count() === 0, 'sign-in form shown after reload')
  }, page)
  await rec.check('session', 'conversation persists after reload', async () => {
    await send(page, 'What is on sheet A1?')
    await page.getByText('Heard: What is on sheet A1?').waitFor({ timeout: 15000 })
    await page.reload({ waitUntil: 'load' })
    await page.getByTestId('sidebar').waitFor({ state: 'visible', timeout: 20000 })
    if (await page.getByText('Heard: What is on sheet A1?').count() === 0) await page.getByRole('listitem', { name: /sheet A1/ }).click()
    await page.getByText('Heard: What is on sheet A1?').waitFor({ timeout: 15000 })
    must(await page.getByText('Heard: What is on sheet A1?').count() === 1, 'answer duplicated after reload')
  }, page)

  // ── 2. dialogs: rounded silhouette at every scroll position, desktop + narrow ──────────────────────
  const DIALOGS = [
    { name: 'connectors', nav: 'nav-connectors', modal: 'connectors-modal', panel: 'connectors-panel' },
    { name: 'account', nav: 'nav-profile', modal: 'profile-modal', panel: 'profile-panel' },
  ]
  for (const [vpName, vp] of [['desktop', DESKTOP], ['narrow', NARROW]]) {
    await page.setViewportSize(vp)
    await page.waitForTimeout(200)
    for (const d of DIALOGS) {
      await rec.check('dialog', `${d.name} @ ${vpName}: rounded frame holds at top/middle/bottom`, async () => {
        await page.getByTestId(d.nav).first().click()
        await page.getByTestId(d.modal).waitFor({ timeout: 8000 })
        await page.waitForTimeout(450)
        const seen = []
        for (const [pos, f] of [['top', 0], ['middle', 0.5], ['bottom', 1]]) {
          await scrollDialog(page, d.modal, d.panel, f)
          const g = await dialogGeometry(page, d.modal, d.panel)
          must(g, 'dialog not found')
          must(g.scrollable, `dialog content does not scroll at ${vp.width}x${vp.height}; cannot exercise scroll positions`)
          await rec.shot(page, `02-${d.name}-${vpName}-${pos}`)
          seen.push({ pos, ...g })
        }
        // At the bottom the last control must be reachable, and the close button must still be on screen.
        const reach = await page.evaluate(([mt, pt]) => {
          const modal = document.querySelector(`[data-testid="${mt}"]`), panel = document.querySelector(`[data-testid="${pt}"]`)
          // The last thing in the dialog, whether a control or closing text: the Connectors dialog ends in a
          // sentence (no add-secret form) while external AI providers are turned off.
          const ctls = [...panel.querySelectorAll('button, input, select, textarea, p, li')].filter((e) => e.offsetParent !== null)
          const last = ctls[ctls.length - 1]?.getBoundingClientRect()
          const close = modal.querySelector('button[aria-label^="Close"]')?.getBoundingClientRect()
          const pr = panel.getBoundingClientRect()
          return { last: last ? { top: last.top, bottom: last.bottom } : null, close: close ? { top: close.top, bottom: close.bottom } : null, pTop: pr.top, pBottom: pr.bottom, vh: innerHeight }
        }, [d.modal, d.panel])
        must(reach.last && reach.last.top >= Math.max(0, reach.pTop) - 1 && reach.last.bottom <= Math.min(reach.vh, reach.pBottom) + 1,
          `bottom: the last control is not reachable (control bottom ${reach.last?.bottom?.toFixed(0)}, frame bottom ${reach.pBottom.toFixed(0)}, viewport ${reach.vh})`)
        must(reach.close && reach.close.top >= 0 && reach.close.bottom <= reach.vh, 'bottom: the close button scrolled out of view')
        const [t, m, b] = seen
        must(b.top > m.top && m.top > t.top, 'scroll position did not advance')
        for (const g of seen) {
          must(g.radii.every((r) => r >= 6), `${g.pos}: a corner radius is ${g.radii.join('/')}`)
          must(g.border >= 1, `${g.pos}: frame has no border`)
          // The visible frame must stay put and stay whole: if the bordered box itself scrolls, its top or
          // bottom edge leaves the clip and the dialog reads as squared-off.
          must(Math.abs(g.panel.top - t.panel.top) < 1 && Math.abs(g.panel.bottom - t.panel.bottom) < 1,
            `${g.pos}: the bordered frame moved with the scroll (top ${t.panel.top.toFixed(0)} -> ${g.panel.top.toFixed(0)}), so its rounded edge is clipped`)
          must(g.panel.top >= 0 && g.panel.bottom <= g.vh + 0.5, `${g.pos}: frame extends past the viewport (bottom ${g.panel.bottom.toFixed(0)} > ${g.vh})`)
          must(g.panel.left >= 0 && g.panel.right <= g.vw + 0.5, `${g.pos}: frame wider than the viewport`)
          must(g.pageScroll === 0, `${g.pos}: the page behind the dialog scrolled`)
        }
        return `scroll range ${b.max}px`
      }, page)
      await page.keyboard.press('Escape')
      await page.getByTestId(d.modal).waitFor({ state: 'detached', timeout: 5000 }).catch(() => {})
    }
  }
  await page.setViewportSize(DESKTOP)

  // ── 3. select: inset chevron, keyboard operation ───────────────────────────────────────────────────
  await rec.check('select', 'connector type select: inset chevron with text clearance', async () => {
    await page.getByTestId('nav-connectors').first().click()
    await page.getByTestId('connectors-modal').waitFor({ timeout: 8000 })
    const sel = page.getByTestId('connector-type')
    await sel.waitFor({ timeout: 8000 })
    await sel.scrollIntoViewIfNeeded()
    const s = await sel.evaluate((el) => {
      const cs = getComputedStyle(el)
      return { appearance: cs.appearance, bg: cs.backgroundImage.slice(0, 40), pos: cs.backgroundPosition, pr: parseFloat(cs.paddingRight), pl: parseFloat(cs.paddingLeft), size: cs.backgroundSize, w: el.getBoundingClientRect().width }
    })
    await rec.shot(page, '03-select-chevron', { clip: await sel.evaluate((el) => { const r = el.getBoundingClientRect(); return { x: Math.max(0, r.x - 20), y: Math.max(0, r.y - 14), width: r.width + 40, height: r.height + 28 } }) })
    must(s.appearance === 'none', `native arrow still drawn (appearance: ${s.appearance})`)
    must(/svg/.test(s.bg), 'no chevron image')
    must(/calc\(100% - 12px\)|right 12px|right 0\.75rem/.test(s.pos), `chevron position is "${s.pos}"`)
    must(s.pr >= 32, `right padding ${s.pr}px leaves no clearance for the chevron`)
    return `chevron inset 12px, padding-right ${s.pr}px`
  }, page)
  await rec.check('select', 'connector type select: keyboard operable', async () => {
    const sel = page.getByTestId('connector-type')
    const options = await sel.evaluate((el) => [...el.options].map((o) => o.value))
    must(options.length >= 2, `only ${options.length} option(s) to choose between`)
    await sel.focus()
    must(await sel.evaluate((el) => document.activeElement === el), 'select did not take focus')
    const before = await sel.inputValue()
    // Type-ahead is the keyboard path that works on a closed select on every platform; arrows are the fallback
    // (on macOS they open the native popup, which Enter then commits).
    const other = await sel.evaluate((el) => [...el.options].find((o) => o.value !== el.value && o.label.trim())?.label || '')
    await page.keyboard.type(other.slice(0, 4), { delay: 40 })
    let after = await sel.inputValue()
    let how = 'type-ahead'
    if (after === before) { await page.keyboard.press('ArrowDown'); await page.keyboard.press('Enter'); after = await sel.inputValue(); how = 'arrow + enter' }
    must(after !== before, 'neither type-ahead nor arrow keys changed the selection')
    return `${how}: ${before || '(none)'} -> ${after}`
  }, page)

  // ── 4. provider-disabled state (external providers are off on this deployment) ─────────────────────
  await rec.check('providers', 'disabled deployment shows the turned-off note and no add form', async () => {
    if (await page.getByTestId('connectors-modal').count() === 0) { await page.getByTestId('nav-connectors').first().click(); await page.getByTestId('connectors-modal').waitFor() }
    const note = page.getByTestId('providers-disabled-note')
    must(await note.count() === 1, 'no provider-disabled note in the Connectors dialog')
    await note.scrollIntoViewIfNeeded()
    await rec.shot(page, '04-providers-disabled')
    must(await page.getByTestId('provider-form').count() === 0, 'the add-provider form is shown although providers are disabled')
    return (await note.innerText()).slice(0, 80)
  }, page)
  await page.keyboard.press('Escape')
  await page.getByTestId('connectors-modal').waitFor({ state: 'detached', timeout: 5000 }).catch(() => {})

  // ── 5. composer recovery after a controlled failed request ─────────────────────────────────────────
  await rec.check('composer', 'failed request is reported and the composer recovers', async () => {
    await newConversation(page)
    rec.induced(true)
    await send(page, 'FAIL_ORCH please')
    await page.getByText(/orchestrator is unavailable|orchestrator unavailable/i).first().waitFor({ timeout: 15000 })
    rec.induced(false)
    await rec.shot(page, '05-composer-after-failure')
    must(await page.getByTestId('job-cancel').count() === 0, 'still shows a running job after the failure')
    const ta = page.locator('textarea')
    must(await ta.isEnabled(), 'composer is disabled after the failure')
    await ta.fill('Second attempt after the failure')
    const sendBtn = page.getByRole('button', { name: 'Send' })
    must(await sendBtn.isEnabled(), 'Send stays disabled after the failure')
    await sendBtn.click()
    await page.getByText('Heard: Second attempt after the failure').waitFor({ timeout: 15000 })
  }, page)
  await rec.check('composer', 'a retryable failure offers retry and survives reload', async () => {
    await newConversation(page)
    rec.induced(true)
    await send(page, 'FAIL_BUSY please')
    await page.getByText('The shared model capacity is busy. Try again shortly.').waitFor({ timeout: 15000 })
    rec.induced(false)
    await page.getByTestId('job-retry').waitFor({ timeout: 8000 })
    await page.reload({ waitUntil: 'load' })
    await page.getByTestId('sidebar').waitFor({ state: 'visible' })
    if (await page.getByText('The shared model capacity is busy. Try again shortly.').count() === 0) await page.getByRole('listitem', { name: /FAIL_BUSY/ }).click()
    await page.getByText('The shared model capacity is busy. Try again shortly.').waitFor({ timeout: 15000 })
  }, page)

  // ── 6. review controls + provenance ────────────────────────────────────────────────────────────────
  await rec.check('review', 'approve persists after reload', async () => {
    await newConversation(page)
    await send(page, 'PLAN_REVIEW approve-me set')
    await page.getByTestId('review-approve').waitFor({ timeout: 15000 })
    await page.getByTestId('review-note').fill('checked against the set')
    await page.getByTestId('review-approve').click()
    await page.getByTestId('review-state').waitFor({ timeout: 8000 })
    must(/approved/i.test(await page.getByTestId('review-flag').innerText()), 'not shown as approved')
    await rec.shot(page, '06-review-approved')
    await page.reload({ waitUntil: 'load' })
    await page.getByTestId('sidebar').waitFor({ state: 'visible' })
    if (await page.getByTestId('review-flag').count() === 0) await page.getByRole('listitem', { name: /approve-me/ }).click()
    await page.getByTestId('review-state').waitFor({ timeout: 15000 })
    const txt = await page.getByTestId('review-flag').innerText()
    must(/approved/i.test(txt) && /checked against the set/.test(txt), `after reload: ${txt.slice(0, 120)}`)
  }, page)
  await rec.check('review', 'reject persists after reload and shows in the review queue', async () => {
    await newConversation(page)
    await send(page, 'PLAN_REVIEW reject-me set')
    await page.getByTestId('review-reject').waitFor({ timeout: 15000 })
    await page.getByTestId('review-note').fill('riser count is wrong')
    await page.getByTestId('review-reject').click()
    await page.getByTestId('review-state').waitFor({ timeout: 8000 })
    must(/rejected/i.test(await page.getByTestId('review-flag').innerText()), 'not shown as rejected')
    await page.reload({ waitUntil: 'load' })
    await page.getByTestId('sidebar').waitFor({ state: 'visible' })
    if (await page.getByTestId('review-flag').count() === 0) await page.getByRole('listitem', { name: /reject-me/ }).click()
    await page.getByTestId('review-state').waitFor({ timeout: 15000 })
    must(/rejected/i.test(await page.getByTestId('review-flag').innerText()), 'rejection lost on reload')
    await page.getByTestId('nav-review').first().click()
    await page.getByTestId('review-queue-item').first().waitFor({ timeout: 8000 })
    const q = await page.getByTestId('review-queue').innerText()
    await rec.shot(page, '06-review-queue')
    must(/approved/i.test(q) && /rejected/i.test(q), 'queue does not list both decisions')
    await page.keyboard.press('Escape')
  }, page)
  await rec.check('review', 'provenance: uploaded-document and organization citations are labelled', async () => {
    await newConversation(page)
    await send(page, 'CITE_SOURCES please')
    // Provenance is a concise expandable "Sources" on its answer, so it is opened first.
    await page.getByTestId('answer-sources-toggle').last().click({ timeout: 15000 })
    await page.getByTestId('citations-session').waitFor({ timeout: 15000 })
    await page.getByTestId('citations-curated').waitFor()
    const s = await page.getByTestId('citations-session').innerText()
    must(/set\.pdf/.test(s) && /A1/.test(s), `session citation reads "${s.slice(0, 80)}"`)
    must(await page.locator('[data-testid=citations-session] a[href^="http"]').count() === 0, 'citation rendered as an external link')
    await rec.shot(page, '06-provenance')
  }, page)

  // ── 7. persisted UI state (sidebar collapse is saved per user on the server) ───────────────────────
  await rec.check('ui-state', 'sidebar collapse persists after reload', async () => {
    await page.getByTitle('Collapse sidebar').click()
    await page.getByTitle('Expand sidebar').waitFor({ timeout: 5000 })
    await page.waitForTimeout(400)
    await page.reload({ waitUntil: 'load' })
    await page.getByTestId('sidebar').waitFor({ state: 'visible' })
    await page.getByTitle('Expand sidebar').waitFor({ timeout: 8000 })
    await page.getByTitle('Expand sidebar').click()
    await page.getByTitle('Collapse sidebar').waitFor({ timeout: 5000 })
    await page.waitForTimeout(400)
  }, page)

  // ── 8. Checklist Drafting: catalog, example dismissal persistence, collapsible setup ───────────────
  await rec.check('checklist', 'catalog lists the real 32-requirement checklist ahead of the example', async () => {
    await newConversation(page)
    await pickMode(page, 'Checklist Drafting')
    const entry = page.getByTestId('checklist-entry')
    await entry.waitFor({ timeout: 10000 })
    await page.getByText('Low-Voltage Coordination').first().waitFor({ timeout: 10000 })
    const t = await entry.innerText()
    must(/32 requirements/.test(t), 'requirement count not shown')
    must(t.indexOf('Low-Voltage Coordination') < t.indexOf('Example document package review'), 'example listed first')
    await rec.shot(page, '08-checklist-entry')
  }, page)
  await rec.check('checklist', 'example dismissal persists after reload and is per-user', async () => {
    const dismiss = page.getByTestId('dismiss-example-example_document_package_review')
    must(await dismiss.count() === 1, 'no Dismiss control on the example checklist')
    await dismiss.click()
    must(await page.getByText('Example document package review').count() === 0, 'example still listed after dismissing')
    must(await page.getByText('Low-Voltage Coordination').count() >= 1, 'the real checklist was hidden too')
    await page.reload({ waitUntil: 'load' })
    await page.getByTestId('sidebar').waitFor({ state: 'visible' })
    await pickMode(page, 'Checklist Drafting')
    await page.getByText('Low-Voltage Coordination').first().waitFor({ timeout: 10000 })
    must(await page.getByText('Example document package review').count() === 0, 'dismissed example came back after reload')
    const benCtx = await browser.newContext({ viewport: DESKTOP })
    const ben = await benCtx.newPage()
    await signIn(ben, URL, 'ben')
    await pickMode(ben, 'Checklist Drafting')
    await ben.getByText('Low-Voltage Coordination').first().waitFor({ timeout: 10000 })
    const benSees = await ben.getByText('Example document package review').count()
    await benCtx.close()
    must(benSees >= 1, "another user's example was hidden by this user's dismissal")
  }, page)
  await rec.check('checklist', 'setup collapses once the conversation has turns, and reopens (mouse + keyboard)', async () => {
    await newConversation(page)
    await pickMode(page, 'Checklist Drafting')
    await page.getByTestId('checklist-entry').waitFor({ timeout: 10000 })
    // Uploading a document starts the conversation; the setup is then a compact control in the capability
    // header (no setup panel appended after the answers), same testids as before.
    await page.locator('[data-testid=checklist-entry] input[type=file]').setInputFiles({ name: 'set.pdf', mimeType: 'application/pdf', buffer: Buffer.from('%PDF-1.4\n1 0 obj\n<<>>\nendobj\n%%EOF\n') })
    await page.getByText('Uploaded set.pdf').first().waitFor({ timeout: 20000 })
    const toggle = page.getByTestId('checklist-setup-toggle')
    must(await toggle.count() === 1, 'no collapsible setup control once the conversation has begun')
    await page.waitForFunction(() => document.querySelector('[data-testid=checklist-setup-toggle]')?.getAttribute('aria-expanded') === 'false', null, { timeout: 5000 })
      .catch(() => { throw new Error('setup is not collapsed after the conversation began') })
    await rec.shot(page, '08-setup-collapsed')
    const panelId = await toggle.getAttribute('aria-controls')
    must(panelId && await page.evaluate((id) => !!document.getElementById(id), panelId), 'toggle does not name its panel')
    await toggle.click()
    must(await toggle.getAttribute('aria-expanded') === 'true', 'click did not reopen the setup')
    must(await page.getByTestId('checklist-entry').isVisible(), 'setup panel not visible after reopening')
    must(await page.getByRole('button', { name: /Low-Voltage Coordination/ }).getAttribute('aria-pressed') === 'true', 'selected checklist was lost')
    await rec.shot(page, '08-setup-reopened')
    await toggle.focus()
    await page.keyboard.press('Enter')
    must(await toggle.getAttribute('aria-expanded') === 'false', 'Enter did not collapse the setup')
    await page.keyboard.press('Space')
    must(await toggle.getAttribute('aria-expanded') === 'true', 'Space did not reopen the setup')
  }, page)

  // ── 9. narrow layout ───────────────────────────────────────────────────────────────────────────────
  await rec.check('layout', 'narrow window: no sideways page scroll, sidebar opens over the page', async () => {
    await page.setViewportSize(NARROW)
    await page.waitForTimeout(300)
    await newConversation(page).catch(() => {})
    const over = await page.evaluate(() => document.scrollingElement.scrollWidth - innerWidth)
    await rec.shot(page, '09-narrow-landing')
    must(over <= 1, `page is ${over}px wider than the window`)
    await page.getByTitle('Expand sidebar').first().click()
    await page.getByTestId('sidebar-scrim').waitFor({ timeout: 5000 })
    await rec.shot(page, '09-narrow-sidebar-open')
    await page.getByTestId('sidebar-scrim').click({ position: { x: 580, y: 300 } })
    await page.getByTestId('sidebar-scrim').waitFor({ state: 'detached', timeout: 5000 })
    must(await page.locator('textarea').isVisible(), 'composer not visible at narrow width')
  }, page)

  await ctx.tracing.stop({ path: path.join(OUT, `${LABEL}-trace.zip`) })
  await ctx.close()
} finally {
  if (browser) await browser.close().catch(() => {})
  reap(bff); reap(ui)
}
const summary = rec.finish({ bundle, ui: UI })
writeFileSync(path.join(OUT, `${LABEL}-summary.txt`), `${LABEL} bundle=${bundle} ${summary.passed}/${summary.checks} passed\n`)
process.exit(summary.failed ? 1 : 0)
