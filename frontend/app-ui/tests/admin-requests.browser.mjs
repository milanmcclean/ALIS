// MOCKED Playwright coverage of the real admin bundle (dist-admin/console.js): the account-request queue's
// views and the AI-provider page, in the states a disposable BFF can't be put into: a provider switch that
// reads ON, a server that doesn't report it at all, and an older server with no archive fields.
// Does not start the BFF. Labeled MOCKED: this is not production verification, and it turns nothing on.
// The real-BFF run of the same console is tests/acceptance/admin-console.browser.mjs.
//
// Run: start `vite preview` on a free port, then  ALIS_UI_URL=http://127.0.0.1:<port> node tests/admin-requests.browser.mjs
import { chromium } from 'playwright'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { dirname, join } from 'node:path'

const URL = process.env.ALIS_UI_URL || 'http://127.0.0.1:4174'
const consoleJs = readFileSync(join(dirname(fileURLToPath(import.meta.url)), '..', 'dist-admin', 'console.js'))

function json(route, status, body) {
  return route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) })
}

const YEAR = 365 * 24 * 3600
const now = Math.floor(Date.now() / 1000)
function request(id, state, extra = {}) {
  return { id, kind: 'display_name', state, proposed: `Name ${id}`, requester_note: '', admin_note: '', resolved_by: state === 'pending' ? '' : 'u-ops',
    created_at: now - 60, resolved_at: state === 'pending' ? null : now - 30, expires_at: now + 14 * 86400,
    user_id: 'u-ann', username: 'ann', display_name: 'Ann', email: 'ann@example.com',
    previous: '', resolved_by_name: state === 'pending' ? '' : 'ops', archived: false, archived_at: null, archived_by: '', archived_by_name: '', ...extra }
}
function queue() {
  return [
    request('p1', 'pending'),
    request('a1', 'approved', { created_at: now - 3 * YEAR, resolved_at: now - 3 * YEAR + 60, proposed: 'Admin', username: 'ops', display_name: 'Admin', email: 'ops@example.com' }),
    request('r1', 'rejected', { kind: 'email', proposed: 'ben@elsewhere.example', username: 'ben', display_name: 'Ben', email: 'ben@example.com', admin_note: 'use the office domain' }),
    request('e1', 'expired', { resolved_by: '', resolved_by_name: '' }),
    request('z1', 'approved', { previous: 'Annie', archived: true, archived_at: now - 10, archived_by: 'u-ops', archived_by_name: 'ops' }),
  ]
}
const OFF = { enabled: false, default_inference: 'local', managed_by: 'server_configuration', runtime_toggle: false, restart_required: true,
  setting: { name: 'ALIS_AI_PROVIDERS_ENABLED', on_value: '1', present: false, service: 'the UI API service' },
  kinds: [{ id: 'openai_compatible', label: 'OpenAI-compatible API', description: "A user's own API key against an OpenAI-compatible base URL." }],
  private_hosts: [], disclosure: "These are external services. Selecting one routes that request's content outside the building; local inference stays the default.",
  usage: { users: [], providers: 0, stored_keys: 0 } }
const ON = { ...OFF, enabled: true, setting: { ...OFF.setting, present: true }, private_hosts: ['llm.office.example'],
  usage: { users: [{ username: 'ann', providers: 2 }], providers: 2, stored_keys: 2 } }

// `providers`: the body the provider route answers with, or null for a server that has no such route.
// `legacy`: an older server: no counts, no archive fields, and it ignores the archive filter.
async function mock(page, { providers = OFF, legacy = false } = {}) {
  const rows = queue()
  const calls = []
  await page.route('**/api/**', async (route) => {
    const req = route.request()
    const url = new globalThis.URL(req.url())
    const path = url.pathname
    const method = req.method()
    calls.push({ method, path, query: url.search })
    if ((req.headers().authorization || '') !== 'Bearer ops-token') return json(route, 401, { detail: 'expired' })
    if (path === '/api/auth/me') return json(route, 200, { user: { id: 'u-ops', username: 'ops', display_name: 'Admin', role: 'admin', console: '/api/admin/ui/console.js' } })
    if (path === '/api/modes') return json(route, 200, { modes: [] })
    if (path === '/api/conversations') return json(route, 200, { conversations: [] })
    if (path.startsWith('/api/me/settings')) return json(route, 200, { settings: {} })
    if (path === '/api/engines') return json(route, 200, { engines: [], selected: null, available: false })
    if (path === '/api/status') return json(route, 200, { orchestrator: 'ok', queue: { queued: 0, running: 0 } })
    if (path === '/api/me/connectors') return json(route, 200, { connectors: [], types: [] })
    if (path === '/api/admin/ui/console.js') return route.fulfill({ status: 200, contentType: 'text/javascript', body: consoleJs })
    if (path === '/api/admin/users') return json(route, 200, { users: [] })
    if (path === '/api/admin/roster') return json(route, 200, { roster: [] })
    if (path === '/api/admin/debug/state') return json(route, 200, { state: { services: {}, ports_listening: {} }, restartable: [], node: [] })
    if (path === '/api/admin/review/rejected-candidates') {
      if (url.searchParams.get('job_id') !== 'job-7') return json(route, 400, { detail: 'no saved result for that job or message' })
      return json(route, 200, { job_id: 'job-7', message_id: 'msg-7', conversation_id: 'conv-7', owner: 'ann', vision: { raised: 1 }, count: 1,
        rejected_candidates: [{ candidate_id: 'cand-1', file: 'plan.pdf', page: 2, sheet: 'A101', claim: 'Stair looks narrow', quote: 'STAIR 36"',
          second_quote: null, reason: 'not_confirmed', reason_text: 'A second look did not confirm it.', verifier_note: 'dimensioned elsewhere' }] })
    }
    if (path === '/api/admin/ai-providers') return providers && method === 'GET' ? json(route, 200, providers) : json(route, 404, { detail: 'Not Found' })
    const act = /^\/api\/admin\/account-requests\/([^/]+)\/(archive|unarchive)$/.exec(path)
    if (act && method === 'POST') {
      const row = rows.find((r) => r.id === act[1])
      Object.assign(row, act[2] === 'archive' ? { archived: true, archived_at: now, archived_by: 'u-ops', archived_by_name: 'ops' }
        : { archived: false, archived_at: null, archived_by: '', archived_by_name: '' })
      return json(route, 200, { ok: true, request: row })
    }
    if (path === '/api/admin/account-requests') {
      const q = url.searchParams
      if (legacy) {
        const old = rows.filter((r) => !q.get('state') || r.state === q.get('state'))
          .map(({ previous, resolved_by_name, archived, archived_at, archived_by, archived_by_name, ...rest }) => rest)
        return json(route, 200, { requests: old })
      }
      const archived = q.get('archived') || 'exclude'
      const listed = rows.filter((r) => (!q.get('state') || r.state === q.get('state'))
        && (archived === 'include' || (archived === 'only') === r.archived)
        && (!q.get('kind') || r.kind === q.get('kind')))
      const counts = { pending: 0, approved: 0, rejected: 0, expired: 0, archived: rows.filter((r) => r.archived).length }
      for (const r of rows) if (!r.archived) counts[r.state] += 1
      return json(route, 200, { requests: listed, counts })
    }
    return json(route, 404, { detail: 'Not Found' })
  })
  return calls
}

async function open(browser, options) {
  const page = await browser.newPage({ viewport: { width: 1280, height: 900 } })
  const everything = []
  page.on('request', (r) => everything.push(r.url()))
  await page.addInitScript(() => localStorage.setItem('alis.token', 'ops-token'))
  const calls = await mock(page, options)
  await page.goto(URL, { waitUntil: 'networkidle' })
  await page.locator('[title="Admin · Dev console"]').click()
  await page.getByTestId('account-requests').waitFor()
  return { page, calls, everything }
}
const ids = (page) => page.evaluate(() => [...document.querySelectorAll('[data-testid="account-requests"] > [data-testid^="account-request-"]')]
  .map((el) => el.getAttribute('data-testid').replace('account-request-', '')).join(','))
async function show(page, view, want) {
  await page.getByTestId('account-request-filter').selectOption(view)
  await page.waitForFunction((w) => [...document.querySelectorAll('[data-testid="account-requests"] > [data-testid^="account-request-"]')]
    .map((el) => el.getAttribute('data-testid').replace('account-request-', '')).join(',') === w, want, { timeout: 5000 })
}

const browser = await chromium.launch()
const out = {}
try {
  // ── the queue ──
  const a = await open(browser)
  await a.page.getByTestId('account-request-p1').waitFor()
  const first = a.calls.find((c) => c.path === '/api/admin/account-requests')
  out.firstLoadAsksForPending = first.query === '?state=pending'
  out.opensOnPendingOnly = await ids(a.page) === 'p1' && await a.page.getByTestId('account-request-filter').inputValue() === 'pending'
  out.countsShown = /1 pending · 1 approved · 1 rejected · 1 expired · 1 archived/.test(await a.page.getByTestId('account-request-counts').innerText())
  await show(a.page, 'approved', 'a1')
  out.approvedLeavesOutArchived = await ids(a.page) === 'a1'   // z1 is approved too, and archived
  out.oldRequestDated = new RegExp(String(new Date((now - 3 * YEAR) * 1000).getFullYear())).test(await a.page.getByTestId('account-request-a1').innerText())
  await a.page.getByTestId('account-request-details-a1').click()
  out.unknownPreviousIsNotInvented = /\(not recorded for this request\)/.test(await a.page.getByTestId('account-request-detail-a1').innerText())
  await show(a.page, 'expired', 'e1')
  out.expiredCanBeArchivedNotApproved = await a.page.getByTestId('account-request-archive-e1').count() === 1
    && await a.page.getByTestId('account-request-approve-e1').count() === 0
  await show(a.page, 'archived', 'z1')
  const archivedCall = a.calls.filter((c) => c.path === '/api/admin/account-requests').at(-1)
  out.archivedViewAsksForArchivedOnly = archivedCall.query === '?archived=only'
  out.archivedRowKeepsStateAndValues = /Approved/.test(await a.page.getByTestId('account-request-state-z1').innerText())
    && /was Annie/.test(await a.page.getByTestId('account-request-z1').innerText())
    && await a.page.getByTestId('account-request-approve-z1').count() === 0 && await a.page.getByTestId('account-request-archive-z1').count() === 0
  await show(a.page, 'all', 'p1,a1,r1,e1,z1')
  out.allAsksToIncludeArchived = a.calls.filter((c) => c.path === '/api/admin/account-requests').at(-1).query === '?archived=include'
  await a.page.getByTestId('account-request-kind').selectOption('email')
  await a.page.waitForFunction(() => document.querySelectorAll('[data-testid="account-requests"] > [data-testid^="account-request-"]').length === 1)
  out.typeFilterIsSentToServer = /kind=email/.test(a.calls.filter((c) => c.path === '/api/admin/account-requests').at(-1).query) && await ids(a.page) === 'r1'
  await a.page.getByTestId('account-request-user').fill('Ben & co')
  await a.page.waitForTimeout(300)
  out.userFilterIsEncoded = a.calls.filter((c) => c.path === '/api/admin/account-requests').at(-1).query.includes('user=Ben%20%26%20co')
  await a.page.getByTestId('account-request-reset').click()
  await show(a.page, 'rejected', 'r1')
  await a.page.getByTestId('account-request-archive-r1').click()
  await a.page.waitForFunction(() => /Archived the email request from ben/.test(document.body.innerText))
  out.archiveCallsTheServerOnce = a.calls.filter((c) => c.method === 'POST' && c.path === '/api/admin/account-requests/r1/archive').length === 1
  await a.page.waitForFunction(() => document.querySelectorAll('[data-testid="account-requests"] > [data-testid^="account-request-"]').length === 0)
  out.archivedLeavesItsList = await ids(a.page) === ''
  await show(a.page, 'archived', 'r1,z1')
  await a.page.getByTestId('account-request-unarchive-z1').click()
  await a.page.waitForFunction(() => /Returned the name request from ann to Approved/.test(document.body.innerText))
  await a.page.waitForFunction(() => document.querySelectorAll('[data-testid="account-requests"] > [data-testid^="account-request-"]').length === 1)
  out.returnCallsTheServer = a.calls.some((c) => c.method === 'POST' && c.path === '/api/admin/account-requests/z1/unarchive') && await ids(a.page) === 'r1'
  out.policyIsStated = /Nothing here deletes a request/.test(await a.page.getByTestId('account-request-policy').innerText())
  out.noDeleteControl = await a.page.locator('[data-testid="account-requests"] button', { hasText: /delete|remove|clear/i }).count() === 0
  out.noDeleteCallMade = !a.calls.some((c) => c.method === 'DELETE')

  // ── the provider page, off ──
  const before = a.everything.length
  await a.page.getByTestId('admin-tab-providers').click()
  await a.page.getByTestId('provider-state').waitFor()
  await a.page.waitForTimeout(500)
  const during = a.everything.slice(before)
  // The app's own status polling may fall in this window; the page itself reads exactly one route.
  out.providerPageReadsOneLocalRoute = during.filter((u) => /ai-providers/.test(u)).join() === `${URL}/api/admin/ai-providers`
    && during.every((u) => u.startsWith(`${URL}/`))
  out.offIsShownAsOff = await a.page.getByTestId('provider-state').getAttribute('data-enabled') === 'false'
    && (await a.page.getByTestId('provider-fact-enabled').innerText()).trim() === 'Off'
    && /not set, which is off/.test(await a.page.getByTestId('provider-authority').innerText())
  out.nothingLeftThisOrigin = a.everything.every((u) => u.startsWith(`${URL}/`) || /^(data|blob):/.test(u))
  // ── a plan review's discarded candidates, in the Debugging tab ──
  await a.page.getByTestId('admin-tab-debug').click()
  await a.page.getByTestId('diagnostics-id').fill('job-7')
  await a.page.getByTestId('diagnostics-load').click()
  const cand = await a.page.getByTestId('diagnostics-cand-1').innerText()
  out.discardedCandidatesShownAsUnconfirmed = /plan\.pdf, page 2 \(A101\)/.test(cand) && /Unconfirmed claim: Stair looks narrow/.test(cand)
    && /A second look did not confirm it/.test(cand) && /dimensioned elsewhere/.test(cand)
    && /1 discarded · review by ann/.test(await a.page.getByTestId('diagnostics-result').innerText())
  out.diagnosticsReadOnly = a.calls.filter((c) => /rejected-candidates/.test(c.path)).every((c) => c.method === 'GET' && c.query === '?job_id=job-7')
  await a.page.getByTestId('diagnostics-id').fill('job-none')
  await a.page.getByTestId('diagnostics-load').click()
  await a.page.waitForFunction(() => /no saved result for that job or message/.test(document.body.innerText))
  out.unknownJobShowsNothing = await a.page.getByTestId('diagnostics-result').count() === 0
  await a.page.close()

  // ── the provider page when the server reports ON: shown truthfully, and still nothing to switch ──
  const b = await open(browser, { providers: ON })
  await b.page.getByTestId('admin-tab-providers').click()
  await b.page.getByTestId('provider-state').waitFor()
  const text = await b.page.getByTestId('admin-providers').innerText()
  out.onIsShownAsOn = await b.page.getByTestId('provider-state').getAttribute('data-enabled') === 'true'
    && (await b.page.getByTestId('provider-fact-enabled').innerText()).trim() === 'On' && /are ON for this deployment/.test(text)
  out.onStillHasNoSwitch = await b.page.locator('[data-testid="admin-providers"] input, [data-testid="admin-providers"] select, [data-testid="admin-providers"] [role="switch"]').count() === 0
    && (await b.page.locator('[data-testid="admin-providers"] button').allInnerTexts()).join('|') === 'Check now'
  out.onShowsAllowedHostsAndUsage = /llm\.office\.example/.test(text) && /ann/.test(await b.page.getByTestId('provider-usage').innerText()) && /2 stored/.test(text)
  out.onNeverWritesToTheServer = !b.calls.some((c) => /ai-providers/.test(c.path) && c.method !== 'GET')
  await b.page.close()

  // ── a server that doesn't report the provider state: no claim either way ──
  const c = await open(browser, { providers: null })
  await c.page.getByTestId('admin-tab-providers').click()
  await c.page.waitForFunction(() => /didn't report its external-provider state/.test(document.querySelector('[data-testid="admin-providers"]')?.innerText || ''))
  const silent = await c.page.getByTestId('admin-providers').innerText()
  out.unknownStateIsNotGuessed = !/\b(are ON|are OFF)\b/.test(silent) && await c.page.getByTestId('provider-state').count() === 0
  await c.page.close()

  // ── an older server: no counts, no archive fields. The queue still works, without the archive ──
  const d = await open(browser, { legacy: true })
  await d.page.getByTestId('account-request-p1').waitFor()
  out.legacyStillListsPending = await ids(d.page) === 'p1' && await d.page.getByTestId('account-request-counts').count() === 0
  await show(d.page, 'approved', 'a1,z1')
  out.legacyRowsRenderWithoutArchiveFields = await d.page.getByTestId('account-request-archived-z1').count() === 0
    && /Approved/.test(await d.page.getByTestId('account-request-state-a1').innerText())
  await d.page.close()
} finally {
  await browser.close()
}

console.log(JSON.stringify(out, null, 2))
for (const [name, ok] of Object.entries(out)) assert.equal(ok, true, name)
assert.equal(Object.keys(out).length, 31, 'a check was skipped')
console.log(`MOCKED admin request queue and provider page: ok (${Object.keys(out).length} checks)`)
