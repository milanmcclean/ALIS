// MOCKED Playwright coverage of the real admin bundle (dist-admin/console.js):
// offer/withdraw types, disable a connector, no config/secrets on the listing,
// and a member cannot load the console or admin routes.
// Does not start the BFF. Labeled MOCKED: this is not production verification.
import { chromium } from 'playwright'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { dirname, join } from 'node:path'

const URL = process.env.ALIS_UI_URL || 'http://127.0.0.1:4174'
const consolePath = join(dirname(fileURLToPath(import.meta.url)), '..', 'dist-admin', 'console.js')
const consoleJs = readFileSync(consolePath)

function json(route, status, body) {
  return route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) })
}

const types = [
  { id: 'revit', label: 'Autodesk Revit', description: 'Building models.', approved: 1, approved_by: 'ops' },
]
const connectors = [
  { id: 'c-ann', type_id: 'revit', name: 'Ann Revit', enabled: true, disabled_by: null, created_at: 1, username: 'ann' },
]
const accountRequests = [
  {
    id: 'req-1', kind: 'display_name', state: 'pending', proposed: 'Ann Marie',
    requester_note: '', admin_note: '', resolved_by: '', created_at: 1, resolved_at: null, expires_at: 99,
    username: 'ann', display_name: 'Ann', email: 'ann@example.com',
  },
  {
    id: 'req-2', kind: 'password_recovery', state: 'pending', proposed: '',
    requester_note: '', admin_note: '', resolved_by: '', created_at: 1, resolved_at: null, expires_at: 99,
    username: 'ann', display_name: 'Ann', email: 'ann@example.com',
  },
]

function adminUser() {
  return { id: 'ops-id', username: 'ops', display_name: 'ops', role: 'admin', console: '/api/admin/ui/console.js' }
}

async function mock(page, { token, user, member = false } = {}) {
  await page.route('**/api/**', async (route) => {
    const req = route.request()
    const path = req.url().replace(/^https?:\/\/[^/]+/, '').split('?')[0]
    const method = req.method()
    const auth = req.headers().authorization || ''
    const signedIn = token && auth === `Bearer ${token}`
    if (path === '/api/auth/me') return signedIn ? json(route, 200, { user }) : json(route, 401, { detail: 'expired' })
    if (!signedIn) return json(route, 401, { detail: 'Not Found' })
    if (path === '/api/modes') return json(route, 200, { modes: [] })
    if (path === '/api/conversations') return json(route, 200, { conversations: [] })
    if (path === '/api/me/settings' || path.startsWith('/api/me/settings/')) return json(route, 200, { settings: {} })
    if (path === '/api/engines') return json(route, 200, { engines: [], selected: null, available: false })
    if (path === '/api/status') return json(route, 200, { orchestrator: 'ok', queue: { queued: 0, running: 0 } })
    if (path === '/api/me/connectors') return json(route, 200, { connectors: [], types: member ? [] : types.filter((t) => t.approved) })
    if (path.startsWith('/api/admin')) {
      if (member || user.role !== 'admin') return json(route, 404, { detail: 'Not Found' })
      if (path === '/api/admin/ui/console.js') {
        return route.fulfill({ status: 200, contentType: 'text/javascript', body: consoleJs, headers: { 'Cache-Control': 'no-store' } })
      }
      if (path === '/api/admin/users') return json(route, 200, { users: [] })
      if (path === '/api/admin/roster') return json(route, 200, { roster: [] })
      if (path.startsWith('/api/admin/account-requests/') && path.endsWith('/resolve') && method === 'POST') {
        const body = req.postDataJSON()
        const id = path.split('/')[4]
        const row = accountRequests.find((r) => r.id === id)
        if (row) { row.state = body.state; row.admin_note = body.note || '' }
        return json(route, 200, { ok: true, request: row })
      }
      if (path.startsWith('/api/admin/account-requests')) return json(route, 200, { requests: accountRequests })
      if (path === '/api/admin/connectors') {
        return json(route, 200, { connectors, types })
      }
      if (path.startsWith('/api/admin/connectors/') && path.endsWith('/enabled') && method === 'POST') {
        const body = req.postDataJSON()
        connectors[0].enabled = !!body.enabled
        connectors[0].disabled_by = body.enabled ? null : 'ops'
        return json(route, 200, { ok: true })
      }
      if (path.startsWith('/api/admin/connector-types/') && method === 'POST') {
        const body = req.postDataJSON()
        types[0].approved = body.enabled ? 1 : 0
        if (!body.enabled) {
          connectors[0].enabled = false
          connectors[0].disabled_by = 'type withdrawn by ops'
        }
        return json(route, 200, { ok: true })
      }
      return json(route, 404, { detail: 'Not Found' })
    }
    return json(route, 404, { detail: 'Not Found' })
  })
}

const browser = await chromium.launch()
const out = {}

try {
  const ops = await browser.newPage({ viewport: { width: 1280, height: 900 } })
  await ops.addInitScript(() => localStorage.setItem('alis.token', 'ops-token'))
  await mock(ops, { token: 'ops-token', user: adminUser() })
  await ops.goto(URL, { waitUntil: 'networkidle' })
  await ops.locator('[title="Admin · Dev console"]').click()
  await ops.getByTestId('account-request-req-1').waitFor()
  out.adminSeesNameRequest = /Ann Marie/.test(await ops.getByTestId('account-requests').innerText())
  const recoveryText = await ops.getByTestId('account-request-req-2').innerText()
  out.adminRecoveryHasNoPassword = !/correct-horse|password:/i.test(recoveryText) && /no password is shown/i.test(recoveryText)
  await ops.getByTestId('account-request-approve-req-1').click()
  await ops.waitForFunction(() => /Approved Name for ann/i.test(document.body.innerText))
  out.adminCanApproveRequest = true
  await ops.waitForSelector('[data-testid=admin-tab-connectors]')
  await ops.locator('[data-testid=admin-tab-connectors]').click()
  await ops.waitForSelector('[data-testid=admin-connector-c-ann]')
  const listing = await ops.locator('[data-testid=admin-connectors]').innerText()
  const row = await ops.locator('[data-testid=admin-connector-c-ann]').innerText()
  out.noConfigOnListing = !/token|password|ann-pc|9000|v1:/i.test(listing)
  out.seesUserConnector = /Ann Revit/.test(row)
  out.recordsNotSessions = /not live sessions/i.test(listing)
  await ops.locator('[data-testid=admin-connector-toggle-c-ann]').click()
  await ops.waitForFunction(() => /off · ops/i.test(document.querySelector('[data-testid=admin-connectors]')?.innerText || ''))
  out.operatorCanDisable = true
  await ops.locator('[data-testid=admin-type-revit]').click()
  await ops.waitForFunction(() => /not offered/i.test(document.querySelector('[data-testid=connector-types]')?.innerText || ''))
  out.operatorCanWithdraw = true
  await ops.close()

  const member = await browser.newPage({ viewport: { width: 1280, height: 900 } })
  await member.addInitScript(() => localStorage.setItem('alis.token', 'ann-token'))
  await mock(member, {
    token: 'ann-token', member: true,
    user: { id: 'ann-id', username: 'ann', display_name: 'ann', role: 'member' },
  })
  await member.goto(URL, { waitUntil: 'networkidle' })
  await member.waitForSelector('[data-testid=nav-connectors]')
  out.memberHasNoConsole = await member.locator('[title="Admin · Dev console"]').count() === 0
  const adminStatus = await member.evaluate(async () => {
    const res = await fetch('/api/admin/connectors', { headers: { Authorization: `Bearer ${localStorage.getItem('alis.token')}` } })
    const consoleRes = await fetch('/api/admin/ui/console.js', { headers: { Authorization: `Bearer ${localStorage.getItem('alis.token')}` } })
    return { connectors: res.status, console: consoleRes.status }
  })
  out.memberAdminConnectors404 = adminStatus.connectors === 404
  out.memberConsole404 = adminStatus.console === 404
  await member.locator('[data-testid=nav-connectors]').click()
  await member.waitForSelector('[data-testid=connectors-panel]')
  out.memberHasNoEnable = !/Enable/.test(await member.locator('[data-testid=connectors-panel]').innerText())
  await member.close()
} finally {
  await browser.close()
}

console.log(JSON.stringify(out, null, 2))
assert.equal(out.adminSeesNameRequest, true)
assert.equal(out.adminRecoveryHasNoPassword, true)
assert.equal(out.adminCanApproveRequest, true)
assert.equal(out.noConfigOnListing, true)
assert.equal(out.seesUserConnector, true)
assert.equal(out.recordsNotSessions, true)
assert.equal(out.operatorCanDisable, true)
assert.equal(out.operatorCanWithdraw, true)
assert.equal(out.memberHasNoConsole, true)
assert.equal(out.memberAdminConnectors404, true)
assert.equal(out.memberConsole404, true)
assert.equal(out.memberHasNoEnable, true)
console.log('MOCKED admin bundle browser path: ok')
