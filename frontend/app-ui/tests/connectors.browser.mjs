// MOCKED Playwright coverage of the connectors UI. Does not start the BFF or the
// orchestrator: every /api call is intercepted. Two-user isolation of the real
// routes is server/test_isolation.py. Live path: verify-connectors.mjs.
import { chromium } from 'playwright'
import assert from 'node:assert/strict'

const URL = process.env.ALIS_UI_URL || 'http://127.0.0.1:4174'

function userStore(name) {
  return {
    types: [],
    connectors: [],
    secrets: [],
    providers: [],
    token: `${name}-token`,
    user: { id: `${name}-id`, username: name, display_name: name, role: 'member' },
  }
}

const stores = { ann: userStore('ann'), ben: userStore('ben') }

function json(route, status, body) {
  return route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) })
}

async function attachMocks(page, who) {
  const store = stores[who]
  await page.route('**/api/**', async (route) => {
    const req = route.request()
    const path = req.url().replace(/^https?:\/\/[^/]+/, '').split('?')[0]
    const method = req.method()
    const auth = req.headers().authorization || ''
    const signedIn = auth === `Bearer ${store.token}`

    if (path === '/api/auth/login' && method === 'POST') {
      const body = req.postDataJSON()
      if (body.username === who && body.password === 'correct') {
        return json(route, 200, { token: store.token, user: store.user })
      }
      return json(route, 401, { detail: 'Those credentials were not recognised.' })
    }
    if (!signedIn && path !== '/api/health') return json(route, 401, { detail: 'Not Found' })
    if (path === '/api/auth/me') return json(route, 200, { user: store.user })
    if (path === '/api/auth/logout') return json(route, 200, { ok: true })
    if (path === '/api/modes') return json(route, 200, { modes: [] })
    if (path === '/api/conversations') return json(route, 200, { conversations: [] })
    if (path === '/api/me/settings') return json(route, 200, { settings: {} })
    if (path.startsWith('/api/me/settings/')) return json(route, 200, { settings: {} })
    if (path === '/api/engines') return json(route, 200, { engines: [], selected: null, available: false })
    if (path === '/api/status') return json(route, 200, { orchestrator: 'ok', queue: { queued: 0, running: 0 } })
    // Personal AI providers now render in the same modal; load them cleanly so no error alert appears.
    if (path === '/api/me/ai-providers' && method === 'GET') {
      return json(route, 200, { enabled: false, providers: store.providers, disclosure: 'These are external services. Selecting one routes that request outside the building; local inference stays the default.' })
    }
    if (path === '/api/me/secrets' && method === 'GET') {
      return json(route, 200, { secrets: store.secrets })
    }
    if (path.startsWith('/api/me/secrets/') && method === 'PUT') {
      const secretName = decodeURIComponent(path.split('/').pop() || '')
      const body = req.postDataJSON()
      if (!body?.value) return json(route, 400, { detail: "That secret's name or value isn't accepted." })
      const row = { name: secretName, created_at: 1, updated_at: 1 }
      const i = store.secrets.findIndex((s) => s.name === secretName)
      if (i >= 0) store.secrets[i] = row
      else store.secrets.push(row)
      return json(route, 200, { secrets: store.secrets })
    }
    if (path.startsWith('/api/me/secrets/') && method === 'DELETE') {
      const secretName = decodeURIComponent(path.split('/').pop() || '')
      const before = store.secrets.length
      store.secrets = store.secrets.filter((s) => s.name !== secretName)
      if (store.secrets.length === before) return json(route, 404, { detail: 'Not Found' })
      return json(route, 200, { secrets: store.secrets })
    }
    if (path === '/api/me/connectors' && method === 'GET') {
      return json(route, 200, { connectors: store.connectors, types: store.types })
    }
    if (path === '/api/me/connectors' && method === 'POST') {
      const body = req.postDataJSON()
      const secret = JSON.stringify(body.config || {}).match(/token|password|api_key/i)
      if (secret) return json(route, 400, { detail: 'Secrets do not belong in connector config.' })
      if (!store.types.some((t) => t.id === body.type)) {
        return json(route, 400, { detail: "That connector type isn't approved here." })
      }
      const row = {
        id: `conn-${store.connectors.length + 1}`,
        type_id: body.type, name: body.name, config: body.config || {},
        enabled: true, disabled_by: null, created_at: Date.now() / 1000,
      }
      store.connectors.push(row)
      return json(route, 201, { connector: row })
    }
    if (path.startsWith('/api/me/connectors/') && method === 'DELETE') {
      if (store.failDelete) return json(route, 500, { detail: 'Could not remove that connector.' })
      if (store.expireOnDelete) return json(route, 401, { detail: 'invalid or expired session' })
      const id = path.split('/').pop()
      const before = store.connectors.length
      store.connectors = store.connectors.filter((c) => c.id !== id)
      if (store.connectors.length === before) return json(route, 404, { detail: 'Not Found' })
      return json(route, 200, { deleted: id })
    }
    if (path.startsWith('/api/admin')) return json(route, 404, { detail: 'Not Found' })
    return json(route, 404, { detail: 'Not Found' })
  })
}

async function signIn(page, who) {
  await page.goto(URL, { waitUntil: 'networkidle' })
  await page.fill('input[autocomplete="username"]', who)
  await page.fill('input[type="password"]', 'correct')
  await page.click('button:has-text("Sign in")')
  await page.waitForSelector('[data-testid=nav-connectors]')
}

const browser = await chromium.launch()
const results = {}

try {
  stores.ann.types = [{ id: 'revit', label: 'Autodesk Revit', description: 'Building models, through an MCP server on your workstation.' }]
  stores.ben.types = [{ id: 'revit', label: 'Autodesk Revit', description: 'Building models, through an MCP server on your workstation.' }]

  const annPage = await browser.newPage({ viewport: { width: 1280, height: 900 } })
  await attachMocks(annPage, 'ann')
  await signIn(annPage, 'ann')
  await annPage.locator('[data-testid=nav-connectors]').click()
  await annPage.waitForSelector('[data-testid=connectors-modal]')
  results.annModal = true
  // The mock deployment has external providers off: the section says so and offers no add form.
  await annPage.getByTestId('providers-off').waitFor()
  results.annProvidersOffWithoutForm = (await annPage.getByTestId('provider-form').count()) === 0
  results.annConnectorPasswordFields = await annPage.locator('[data-testid=connector-form] input[type=password]').count()
  await annPage.fill('[data-testid=connector-name]', 'Ann Revit')
  await annPage.fill('[data-testid=connector-url]', 'javascript:alert(1)')
  await annPage.click('[data-testid=connector-save]')
  results.annRejectsJavascript = /http or https/i.test(await annPage.locator('[role=alert]').innerText())
  await annPage.fill('[data-testid=connector-url]', 'http://ann-pc:9000')
  await annPage.fill('[data-testid=connector-workstation]', 'Ann PC')
  await annPage.click('[data-testid=connector-save]')
  await annPage.waitForSelector('[data-testid=connector-list]')
  const annList = await annPage.locator('[data-testid=connector-list]').innerText()
  results.annSeesOwn = /Ann Revit/.test(annList) && /Ann PC/.test(annList) && /Recorded/.test(annList)
  results.annDoesNotClaimConnected = !/Connected|Online/.test(annList)
  await annPage.fill('[data-testid=secret-name]', 'revit-token')
  await annPage.fill('[data-testid=secret-value]', 'super-secret-value')
  await annPage.getByTestId('secret-save').scrollIntoViewIfNeeded()
  await annPage.getByTestId('secret-save').click()
  await annPage.waitForSelector('[data-testid=secret-revit-token]')
  const secretList = await annPage.locator('[data-testid=secret-list]').innerText()
  results.annSecretStoredByName = /revit-token/.test(secretList)
  results.annSecretValueNotShown = !/super-secret-value/.test(await annPage.locator('[data-testid=connectors-panel]').innerText())
  results.annSecretDoesNotClaimConnected = !/Authenticated|Connected/.test(await annPage.locator('[data-testid=secrets-section]').innerText())
  results.annSecretInputCleared = (await annPage.locator('[data-testid=secret-value]').inputValue()) === ''

  const benPage = await browser.newPage({ viewport: { width: 1280, height: 900 } })
  await attachMocks(benPage, 'ben')
  await signIn(benPage, 'ben')
  await benPage.locator('[data-testid=nav-connectors]').click()
  await benPage.waitForSelector('[data-testid=connectors-modal]')
  const benPanel = await benPage.locator('[data-testid=connectors-panel]').innerText()
  results.benDoesNotSeeAnn = !/Ann Revit/.test(benPanel) && !/ann-pc/.test(benPanel)
  results.benEmpty = /None yet/.test(benPanel)
  results.benDoesNotSeeAnnSecret = !/revit-token/.test(benPanel)

  await benPage.fill('[data-testid=connector-name]', 'Ben CAD')
  await benPage.fill('[data-testid=connector-url]', 'http://ben-pc:9000')
  await benPage.click('[data-testid=connector-save]')
  await benPage.waitForSelector('[data-testid=connector-list]')
  results.benSeesOwn = /Ben CAD/.test(await benPage.locator('[data-testid=connector-list]').innerText())

  const annAgain = await annPage.locator('[data-testid=connector-list]').innerText()
  results.annStillOnlyOwn = /Ann Revit/.test(annAgain) && !/Ben CAD/.test(annAgain)

  await annPage.keyboard.press('Escape')
  results.annClosesOnEscape = await annPage.locator('[data-testid=connectors-modal]').count() === 0

  stores.cam = userStore('cam')
  stores.cam.types = [{ id: 'revit', label: 'Autodesk Revit', description: 'Building models.' }]
  stores.cam.connectors = [
    { id: 'c-recorded', type_id: 'revit', name: 'Desk', enabled: true, disabled_by: null, created_at: 1, config: { url: 'http://desk:9000', workstation: 'Desk' } },
    { id: 'c-disabled', type_id: 'revit', name: 'Off', enabled: false, disabled_by: 'ops', created_at: 1, config: { url: 'http://off:9000' } },
    { id: 'c-unreadable', type_id: 'revit', name: 'Sealed', enabled: true, disabled_by: null, created_at: 1, config: null, workstation: null, scopes: [], status: 'unreadable', status_detail: 'configuration could not be decrypted; remove and recreate it', last_seen_at: null },
    { id: 'c-cipher', type_id: 'revit', name: 'Blob', enabled: true, disabled_by: null, created_at: 1, config: 'v1:AAAAAAAAAAAAAAAA', status: 'recorded' },
    { id: 'c-session', type_id: 'revit', name: 'Live', enabled: true, disabled_by: null, created_at: 1, status: 'session', config: { url: 'http://live:9000' } },
    { id: 'c-unreachable', type_id: 'revit', name: 'Down', enabled: true, disabled_by: null, created_at: 1, status: 'unreachable', config: { url: 'http://down:9000' } },
    { id: 'c-online', type_id: 'revit', name: 'Guess', enabled: true, disabled_by: null, created_at: 1, status: 'online', config: { url: 'http://guess:9000' } },
    null,
  ]
  const camPage = await browser.newPage({ viewport: { width: 1280, height: 900 } })
  await attachMocks(camPage, 'cam')
  await signIn(camPage, 'cam')
  await camPage.locator('[data-testid=nav-connectors]').click()
  await camPage.waitForSelector('[data-testid=connector-list]')
  const camList = await camPage.locator('[data-testid=connector-list]').innerText()
  const stateOf = async (id) => camPage.locator(`[data-testid=connector-${id}] [data-testid=connector-state]`).innerText()
  results.camRecorded = (await stateOf('c-recorded')) === 'Recorded'
  results.camDisabled = (await stateOf('c-disabled')) === 'Disabled'
  results.camUnreadable = (await stateOf('c-unreadable')) === 'Unreadable'
  results.camConnected = (await stateOf('c-session')) === 'Connected'
  results.camUnreachable = (await stateOf('c-unreachable')) === 'Unreachable'
  results.camUnknownStatusIsRecorded = (await stateOf('c-online')) === 'Recorded'
  results.camNullRowDropped = await camPage.locator('[data-testid=connector-list] > div').count() === 7
  results.camNoEnableControl = !/Enable/.test(camList)
  results.camDisabledHelp = /Disabled on this system/.test(await camPage.locator('[data-testid=connector-c-disabled]').innerText())
  results.camUnreadableHelp = /remove and recreate it/.test(await camPage.locator('[data-testid=connector-c-unreadable] [data-testid=connector-detail]').innerText())
  results.camCipherUnreadable = (await stateOf('c-cipher')) === 'Unreadable'
  results.camCipherNotShown = !/v1:/.test(await camPage.locator('[data-testid=connector-c-cipher]').innerText())
  await camPage.close()

  stores.del = userStore('del')
  stores.del.types = [{ id: 'revit', label: 'Autodesk Revit', description: 'Building models.' }]
  stores.del.failDelete = true
  stores.del.connectors = [{ id: 'c-keep', type_id: 'revit', name: 'Keep', enabled: true, disabled_by: null, created_at: 1, config: { url: 'http://keep:9000' } }]
  const delPage = await browser.newPage({ viewport: { width: 1280, height: 900 } })
  await attachMocks(delPage, 'del')
  await signIn(delPage, 'del')
  await delPage.locator('[data-testid=nav-connectors]').click()
  await delPage.waitForSelector('[data-testid=connector-c-keep]')
  await delPage.locator('[data-testid=connector-remove-c-keep]').click()
  await delPage.locator('[data-testid=connector-remove-c-keep]').click()
  await delPage.waitForSelector('[role=alert]')
  results.deleteFailureKeepsRow = /Could not remove that connector/.test(await delPage.locator('[role=alert]').innerText())
    && await delPage.locator('[data-testid=connector-c-keep]').count() === 1
  await delPage.close()

  stores.exp = userStore('exp')
  stores.exp.types = [{ id: 'revit', label: 'Autodesk Revit', description: 'Building models.' }]
  stores.exp.expireOnDelete = true
  stores.exp.connectors = [{ id: 'c-exp', type_id: 'revit', name: 'Mine', enabled: true, disabled_by: null, created_at: 1, config: { url: 'http://exp:9000' } }]
  const expPage = await browser.newPage({ viewport: { width: 1280, height: 900 } })
  await attachMocks(expPage, 'exp')
  await signIn(expPage, 'exp')
  await expPage.locator('[data-testid=nav-connectors]').click()
  await expPage.waitForSelector('[data-testid=connector-c-exp]')
  await expPage.locator('[data-testid=connector-remove-c-exp]').click()
  await expPage.locator('[data-testid=connector-remove-c-exp]').click()
  await expPage.waitForSelector('input[autocomplete="username"]')
  results.deleteExpiredSession = await expPage.locator('[data-testid=sidebar]').count() === 0
  await expPage.close()

  await annPage.close()
  await benPage.close()
} finally {
  await browser.close()
}

console.log(JSON.stringify(results, null, 2))
assert.equal(results.annConnectorPasswordFields, 0)
assert.equal(results.annModal, true)
assert.equal(results.annProvidersOffWithoutForm, true)
assert.equal(results.annSecretStoredByName, true)
assert.equal(results.annSecretValueNotShown, true)
assert.equal(results.annSecretDoesNotClaimConnected, true)
assert.equal(results.annSecretInputCleared, true)
assert.equal(results.benDoesNotSeeAnnSecret, true)
assert.equal(results.annRejectsJavascript, true)
assert.equal(results.annSeesOwn, true)
assert.equal(results.annDoesNotClaimConnected, true)
assert.equal(results.benDoesNotSeeAnn, true)
assert.equal(results.benEmpty, true)
assert.equal(results.benSeesOwn, true)
assert.equal(results.annStillOnlyOwn, true)
assert.equal(results.annClosesOnEscape, true)
assert.equal(results.camRecorded, true)
assert.equal(results.camDisabled, true)
assert.equal(results.camUnreadable, true)
assert.equal(results.camConnected, true)
assert.equal(results.camUnreachable, true)
assert.equal(results.camUnknownStatusIsRecorded, true)
assert.equal(results.camNullRowDropped, true)
assert.equal(results.camNoEnableControl, true)
assert.equal(results.camDisabledHelp, true)
assert.equal(results.camUnreadableHelp, true)
assert.equal(results.camCipherUnreadable, true)
assert.equal(results.camCipherNotShown, true)
assert.equal(results.deleteFailureKeepsRow, true)
assert.equal(results.deleteExpiredSession, true)
console.log('MOCKED connectors browser path: ok')
