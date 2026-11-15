// The Admin Console's account-request queue and its AI-provider page, in real Chromium, against the real BFF code
// on a disposable SQLite database (tests/integration/harness_ui.py: members `ann` and `ben`, admin `admin`; the
// orchestrator transport is stubbed). The console is the built bundle (dist-admin/console.js), served by the
// BFF's own admin-only route. Nothing here is mocked in the browser.
//
// Covers: pending is the default view; approved, rejected, archived and all are filters; a completed request can
// be archived and returned; an archived request shows every original detail and never reappears as pending; the
// filters by user and type; persistence across a reload; the audit trail; the provider page is read-only, says
// off and server-managed, and opening it sends nothing anywhere but this server; a member has no console and
// every admin call a member makes is a 404.
//
// Run (from frontend/app-ui, after `npm run build`):
//   ALIS_UI_DIR=$PWD ALIS_BFF_ROOT=<worktree root> ALIS_OUT=<evidence dir> node tests/acceptance/admin-console.browser.mjs
// Ports are chosen free at run time. External AI providers are never enabled.
import { chromium } from 'playwright'
import path from 'node:path'
import { createHash } from 'node:crypto'
import { mkdirSync, readFileSync, writeFileSync } from 'node:fs'
import { freePort, start, waitFor, reap, signIn, recorder, must, PW } from './lib.mjs'

const UI = process.env.ALIS_UI_DIR
const BFF_ROOT = process.env.ALIS_BFF_ROOT
const LABEL = process.env.ALIS_LABEL || 'admin-console'
const OUT = process.env.ALIS_OUT
must(UI && BFF_ROOT && OUT, 'ALIS_UI_DIR, ALIS_BFF_ROOT and ALIS_OUT are required')
mkdirSync(OUT, { recursive: true })

const consoleSha = createHash('sha256').update(readFileSync(path.join(UI, 'dist-admin', 'console.js'))).digest('hex')
const BFF = await freePort()
const UIP = await freePort()
const URL = `http://127.0.0.1:${UIP}`
// ALIS_AI_PROVIDERS_ENABLED is set to "0" below: providers stay off, as deployed.
const bff = start('uv', ['run', '--project', 'frontend', 'python', 'frontend/app-ui/tests/integration/harness_ui.py'],
  { PYTHONPATH: path.join(BFF_ROOT, 'frontend'), ALIS_ORCH_TOKEN: 'test-only-token', ALIS_HARNESS_PORT: String(BFF),
    ALIS_AI_PROVIDERS_ENABLED: '0', ALIS_VAULT_KEY_FILE: path.join(OUT, `${LABEL}-keys`, 'harness-master.bin') }, BFF_ROOT)
const ui = start('npx', ['vite', 'preview', '--host', '127.0.0.1', '--port', String(UIP), '--strictPort'],
  { ALIS_UI_API: `http://127.0.0.1:${BFF}`, NO_COLOR: '1' }, UI)

const rec = recorder(OUT, LABEL)
let browser

async function api(pathname, token, init = {}) {
  const r = await fetch(`http://127.0.0.1:${BFF}${pathname}`, {
    ...init, headers: { 'Content-Type': 'application/json', ...(token ? { Authorization: `Bearer ${token}` } : {}) },
  })
  return { status: r.status, body: await r.json().catch(() => null) }
}
const post = (pathname, token, body) => api(pathname, token, { method: 'POST', body: JSON.stringify(body ?? {}) })
const login = async (username) => (await post('/api/auth/login', null, { username, password: PW })).body.token

// The rows the queue shows right now, by request id.
async function shown(page) {
  return page.evaluate(() => [...document.querySelectorAll('[data-testid="account-requests"] > [data-testid^="account-request-"]')]
    .map((el) => el.getAttribute('data-testid').replace('account-request-', '')))
}
async function view(page, name, expectIds) {
  await page.getByTestId('account-request-filter').selectOption(name)
  await page.waitForFunction((want) => {
    const got = [...document.querySelectorAll('[data-testid="account-requests"] > [data-testid^="account-request-"]')]
      .map((el) => el.getAttribute('data-testid').replace('account-request-', '')).sort().join(',')
    return got === want
  }, [...expectIds].sort().join(','), { timeout: 8000 }).catch(async () => {
    throw new Error(`view ${name}: expected [${[...expectIds].sort()}], shows [${(await shown(page)).sort()}]`)
  })
}
async function openConsole(page) {
  await page.locator('[title="Admin · Dev console"]').click()
  await page.getByTestId('account-requests').waitFor({ timeout: 15000 })
}

try {
  await Promise.all([waitFor(bff, /READY /), waitFor(ui, /Local:/)])

  // ── a queue with history, made through the real API ──
  const [annT, benT, adminT] = [await login('ann'), await login('ben'), await login('admin')]
  const mk = async (token, kind, proposed, note) => (await post('/api/me/account-requests', token, { kind, proposed, note })).body.request.id
  const annName = await mk(annT, 'display_name', 'Ann Marie', 'married name')
  const annEmail = await mk(annT, 'email', 'ann.marie@example.com')
  const benEmail = await mk(benT, 'email', 'ben.new@example.com', 'new address')
  await post('/api/auth/recovery-request', null, { identifier: 'ben@example.com' })
  const benRecovery = (await api('/api/me/account-requests', benT)).body.requests.find((r) => r.kind === 'password_recovery').id
  must((await post(`/api/admin/account-requests/${benEmail}/resolve`, adminT, { state: 'rejected', note: 'use the office domain' })).status === 200, 'setup: reject failed')

  browser = await chromium.launch()
  const ctx = await browser.newContext({ viewport: { width: 1366, height: 900 } })
  const page = await ctx.newPage()
  rec.watch(page, 'admin')
  const requests = []          // every request the admin's browser makes, for the "nothing leaves" check
  page.on('request', (r) => requests.push({ url: r.url(), method: r.method() }))
  await signIn(page, URL, 'admin')

  await rec.check('bundle', 'the console is the built bundle, served by the BFF admin route', async () => {
    const served = await page.evaluate(async () => {
      const res = await fetch('/api/admin/ui/console.js', { headers: { Authorization: `Bearer ${localStorage.getItem('alis.token')}` } })
      const buf = await res.arrayBuffer()
      const hash = await crypto.subtle.digest('SHA-256', buf)
      return { status: res.status, sha: [...new Uint8Array(hash)].map((b) => b.toString(16).padStart(2, '0')).join('') }
    })
    must(served.status === 200 && served.sha === consoleSha, `served ${served.status} ${served.sha} vs built ${consoleSha}`)
    return `sha256 ${consoleSha.slice(0, 16)}…`
  }, page)

  await openConsole(page)

  await rec.check('requests', 'the queue opens on Pending, and shows only what is waiting', async () => {
    must(await page.getByTestId('account-request-filter').inputValue() === 'pending', 'default view is not pending')
    await view(page, 'pending', [annName, annEmail, benRecovery])
    must(!(await shown(page)).includes(benEmail), 'a rejected request is in the pending view')
    const counts = await page.getByTestId('account-request-counts').innerText()
    must(/3 pending · 0 approved · 1 rejected · 0 expired · 0 archived/.test(counts), counts)
    await rec.shot(page, '01-pending-default')
    return counts
  }, page)

  await rec.check('requests', 'approving moves a request out of Pending and into Approved', async () => {
    await page.getByTestId(`account-request-approve-${annName}`).click()
    await page.waitForFunction(() => /Approved Name for ann/.test(document.body.innerText), null, { timeout: 8000 })
    await view(page, 'pending', [annEmail, benRecovery])
    await view(page, 'approved', [annName])
    const row = await page.getByTestId(`account-request-${annName}`).innerText()
    must(/Ann Marie/.test(row) && /was Ann\b/.test(row) && /Approved by admin/.test(row), row)
    await rec.shot(page, '02-approved')
  }, page)

  await rec.check('requests', 'Rejected is its own view, with the admin note', async () => {
    await view(page, 'rejected', [benEmail])
    const row = await page.getByTestId(`account-request-${benEmail}`).innerText()
    must(/ben\.new@example\.com/.test(row) && /use the office domain/.test(row) && /Rejected by admin/.test(row), row)
  }, page)

  await rec.check('requests', 'a pending request offers no Archive', async () => {
    await view(page, 'pending', [annEmail, benRecovery])
    must(await page.getByTestId(`account-request-archive-${annEmail}`).count() === 0, 'Archive is offered on a pending request')
    must(await page.getByTestId(`account-request-approve-${annEmail}`).count() === 1, 'a pending request lost its Approve')
  }, page)

  await rec.check('requests', 'archiving a completed request takes it out of its list and into Archived', async () => {
    await view(page, 'approved', [annName])
    await page.getByTestId(`account-request-archive-${annName}`).click()
    await page.waitForFunction(() => /Archived the name request from ann/.test(document.body.innerText), null, { timeout: 8000 })
    await view(page, 'approved', [])
    await view(page, 'archived', [annName])
    must(await page.getByTestId(`account-request-archived-${annName}`).innerText() === 'Archived', 'no Archived badge')
    must((await page.getByTestId(`account-request-state-${annName}`).innerText()).trim() === 'Approved', 'an archived request lost its state')
    await rec.shot(page, '03-archived')
  }, page)

  await rec.check('requests', "an archived request's original details are all there", async () => {
    await page.getByTestId(`account-request-details-${annName}`).click()
    const detail = await page.getByTestId(`account-request-detail-${annName}`).innerText()
    for (const want of [annName, 'Name', 'Approved · archived', 'ann@example.com', 'Ann Marie', 'married name', 'by admin']) {
      must(detail.includes(want), `details are missing "${want}": ${detail.replace(/\n/g, ' | ')}`)
    }
    must(/Replaced\s+Ann\b/.test(detail), `the replaced value is not shown: ${detail.replace(/\n/g, ' | ')}`)
    must((detail.match(/\d{4}-\d{2}-\d{2}T/g) || []).length >= 4, 'made, resolved, expiry and archived times are not all shown')
    await rec.shot(page, '04-archived-details')
  }, page)

  await rec.check('requests', 'an archived request is not in Pending, and All shows it marked archived', async () => {
    await view(page, 'pending', [annEmail, benRecovery])
    await view(page, 'all', [annName, annEmail, benEmail, benRecovery])
    must(await page.getByTestId(`account-request-archived-${annName}`).count() === 1, 'All does not mark the archived one')
    must(await page.getByTestId(`account-request-approve-${annName}`).count() === 0, 'an archived request offers Approve')
  }, page)

  await rec.check('requests', 'filter by user and by type', async () => {
    await page.getByTestId('account-request-user').fill('ben')
    await view(page, 'all', [benEmail, benRecovery])
    await page.getByTestId('account-request-kind').selectOption('email')
    await view(page, 'all', [benEmail])
    await page.getByTestId('account-request-user').fill('ANN@EXAMPLE')
    await view(page, 'all', [annEmail])
    await page.getByTestId('account-request-kind').selectOption('display_name')
    await view(page, 'all', [annName])
    await rec.shot(page, '05-filtered')
    await page.getByTestId('account-request-reset').click()
    await view(page, 'pending', [annEmail, benRecovery])
    must(await page.getByTestId('account-request-user').inputValue() === '', 'Reset left the user filter')
  }, page)

  await rec.check('requests', 'filter by date', async () => {
    const day = (offset) => { const d = new Date(Date.now() + offset * 86400000); return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}` }
    await page.getByTestId('account-request-filter').selectOption('all')
    await page.getByTestId('account-request-to').fill(day(-2))
    await view(page, 'all', [])
    await page.getByTestId('account-request-to').fill('')
    await page.getByTestId('account-request-from').fill(day(0))
    await view(page, 'all', [annName, annEmail, benEmail, benRecovery])
    await page.getByTestId('account-request-reset').click()
    await view(page, 'pending', [annEmail, benRecovery])
  }, page)

  await rec.check('requests', 'an archived request can be returned to its list, and never to Pending', async () => {
    await view(page, 'archived', [annName])
    await page.getByTestId(`account-request-unarchive-${annName}`).click()
    await page.waitForFunction(() => /Returned the name request from ann to Approved/.test(document.body.innerText), null, { timeout: 8000 })
    await view(page, 'archived', [])
    await view(page, 'approved', [annName])
    await view(page, 'pending', [annEmail, benRecovery])
    await view(page, 'approved', [annName])
    await page.getByTestId(`account-request-archive-${annName}`).click()
    await view(page, 'approved', [])
  }, page)

  await rec.check('requests', 'the same person asking again makes a new pending request; the archived one stays archived', async () => {
    const again = await mk(annT, 'display_name', 'Ann M.')
    must(again !== annName, 'the archived request was reused')
    await page.getByTestId('account-request-reset').click()
    await view(page, 'archived', [annName])
    await view(page, 'pending', [annEmail, benRecovery, again])
  }, page)

  await rec.check('requests', 'after a reload the queue is as it was left', async () => {
    await page.reload({ waitUntil: 'load' })
    await page.getByTestId('sidebar').waitFor({ state: 'visible', timeout: 20000 })
    await openConsole(page)
    must(await page.getByTestId('account-request-filter').inputValue() === 'pending', 'default view after reload is not pending')
    must(!(await shown(page)).includes(annName), 'the archived request is back in Pending after a reload')
    await view(page, 'archived', [annName])
    const counts = await page.getByTestId('account-request-counts').innerText()
    must(/3 pending · 0 approved · 1 rejected · 0 expired · 1 archived/.test(counts), counts)
    return counts
  }, page)

  await rec.check('requests', 'the server holds it: state kept, nothing deleted, each step in the audit log', async () => {
    const all = (await api('/api/admin/account-requests?archived=include', adminT)).body.requests
    const row = all.find((r) => r.id === annName)
    must(all.length === 5, `expected 5 requests stored, found ${all.length}`)
    must(row.state === 'approved' && row.archived === true && row.proposed === 'Ann Marie' && row.previous === 'Ann' && row.requester_note === 'married name', JSON.stringify(row))
    const audit = (await api('/api/admin/audit?limit=200&action=admin.account_request', adminT)).body.audit.map((a) => a.action)
    const n = (a) => audit.filter((x) => x === a).length
    must(n('admin.account_request.archived') === 2 && n('admin.account_request.unarchived') === 1 && n('admin.account_request.approved') === 1 && n('admin.account_request.rejected') === 1, JSON.stringify(audit))
    const mine = (await api('/api/me/account-requests', annT)).body.requests
    must(mine.some((r) => r.id === annName && r.state === 'approved') && mine.every((r) => !('archived' in r)), "the member's own list changed")
    return `${all.length} stored; audit ${audit.length} entries`
  }, page)

  // ── the provider page ──
  await rec.check('providers', 'the AI providers page says off, server-managed, and how it is changed', async () => {
    const before = requests.length
    await page.getByTestId('admin-tab-providers').click()
    await page.getByTestId('provider-state').waitFor({ timeout: 8000 })
    must(await page.getByTestId('provider-state').getAttribute('data-enabled') === 'false', 'the page does not say providers are off')
    must((await page.getByTestId('provider-fact-enabled').innerText()).trim() === 'Off', 'state fact is not Off')
    must((await page.getByTestId('provider-fact-managed').innerText()).trim() === 'Server configuration', 'not shown as server-managed')
    const authority = await page.getByTestId('provider-authority').innerText()
    must(/no switch for this in the console/i.test(authority) && /ALIS_AI_PROVIDERS_ENABLED/.test(authority) && /restarts/.test(authority)
      && /system owner's decision/i.test(authority), authority)
    must(/OpenAI-compatible API/.test(await page.getByTestId('provider-kinds').innerText()), 'approved provider types are not listed')
    must(/outside the building/.test(await page.getByTestId('provider-egress').innerText()), 'the data-egress warning is missing')
    must(/Nobody has a provider stored/.test(await page.getByTestId('provider-usage').innerText()), 'usage is not shown')
    await page.waitForTimeout(800)
    const during = requests.slice(before)
    // The app's own status polling may fall in this window. What matters: the page read its one admin route,
    // everything stayed on this server, and no provider route was touched.
    const read = during.filter((r) => r.url === `${URL}/api/admin/ai-providers` && r.method === 'GET')
    const provider = during.filter((r) => /ai-providers/.test(r.url) && !read.includes(r))
    must(read.length === 1 && provider.length === 0 && during.every((r) => r.url.startsWith(`${URL}/`)),
      `opening the page requested: ${JSON.stringify(during)}`)
    await rec.shot(page, '06-providers-off', { fullPage: true })
    return `opening it made ${during.length} request(s): ${during.map((r) => `${r.method} ${r.url.replace(URL, '')}`).join(', ')}`
  }, page)

  await rec.check('providers', 'there is nothing on the page that could switch providers on', async () => {
    const controls = await page.evaluate(() => {
      const root = document.querySelector('[data-testid="admin-providers"]')
      return { inputs: root.querySelectorAll('input, select, textarea, [role="switch"], [role="checkbox"]').length,
               buttons: [...root.querySelectorAll('button')].map((b) => b.innerText.trim()) }
    })
    must(controls.inputs === 0 && controls.buttons.join('|') === 'Check now', JSON.stringify(controls))
    rec.induced(true)
    const tries = await page.evaluate(async () => {
      const h = { Authorization: `Bearer ${localStorage.getItem('alis.token')}`, 'Content-Type': 'application/json' }
      const out = []
      for (const method of ['POST', 'PUT', 'PATCH', 'DELETE']) out.push((await fetch('/api/admin/ai-providers', { method, headers: h, body: JSON.stringify({ enabled: true }) })).status)
      return out
    })
    rec.induced(false)
    must(tries.every((s) => s === 405), `a write to the provider route answered ${tries}`)
    const state = (await api('/api/admin/ai-providers', adminT)).body
    must(state.enabled === false && state.runtime_toggle === false, JSON.stringify(state))
    must((await api('/api/me/ai-providers', annT)).body.enabled === false, 'a member is told providers are on')
    return 'no input; writes answer 405; still off'
  }, page)

  await rec.check('providers', "nothing the admin's browser did went anywhere but this server", async () => {
    const elsewhere = requests.filter((r) => !r.url.startsWith(`${URL}/`) && !/^(data|blob):/.test(r.url))
    must(elsewhere.length === 0, JSON.stringify(elsewhere.slice(0, 5)))
    const audit = (await api('/api/admin/audit?limit=500', adminT)).body.audit
    must(!audit.some((a) => a.action.startsWith('ai_provider.')), 'a provider action is in the audit log')
    return `${requests.length} requests, all to ${URL}`
  }, page)

  // ── a member ──
  const memberCtx = await browser.newContext({ viewport: { width: 1366, height: 900 } })
  const member = await memberCtx.newPage()
  rec.watch(member, 'ben')
  await signIn(member, URL, 'ben')
  await rec.check('member', 'a member has no console, and every admin call they make is a 404', async () => {
    must(await member.locator('[title="Admin · Dev console"]').count() === 0, 'a member sees the console launcher')
    rec.induced(true)
    const statuses = await member.evaluate(async ([archived, pending]) => {
      const h = { Authorization: `Bearer ${localStorage.getItem('alis.token')}`, 'Content-Type': 'application/json' }
      const calls = [['GET', '/api/admin/ui/console.js'], ['GET', '/api/admin/account-requests'], ['GET', '/api/admin/account-requests?archived=only'],
        ['POST', `/api/admin/account-requests/${pending}/resolve`], ['POST', `/api/admin/account-requests/${archived}/unarchive`],
        ['POST', `/api/admin/account-requests/${pending}/archive`], ['GET', '/api/admin/ai-providers'], ['POST', '/api/admin/ai-providers'], ['GET', '/api/admin/users']]
      const out = {}
      for (const [method, url] of calls) {
        const res = await fetch(url, { method, headers: h, body: method === 'GET' ? undefined : JSON.stringify({ state: 'approved', enabled: true }) })
        out[`${method} ${url}`] = `${res.status} ${await res.text()}`
      }
      return out
    }, [annName, benRecovery])
    rec.induced(false)
    const wrong = Object.entries(statuses).filter(([, v]) => v !== '404 {"detail":"Not Found"}')
    must(wrong.length === 0, JSON.stringify(wrong))
    const still = (await api('/api/admin/account-requests?archived=include', adminT)).body.requests
    must(still.find((r) => r.id === benRecovery).state === 'pending' && still.find((r) => r.id === annName).archived === true, 'a member changed the queue')
    await rec.shot(member, '07-member-no-console')
    return `${Object.keys(statuses).length} admin calls, all 404`
  }, member)
  await memberCtx.close()
  await ctx.close()
} finally {
  if (browser) await browser.close().catch(() => {})
  reap(bff); reap(ui)
}
const summary = rec.finish({ console_sha256: consoleSha, ui: UI })
writeFileSync(path.join(OUT, `${LABEL}-summary.txt`), `${LABEL} console.js sha256=${consoleSha} ${summary.passed}/${summary.checks} passed\n`)
process.exit(summary.failed || summary.consoleErrors.length || summary.networkErrors.length ? 1 : 0)
