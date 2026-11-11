// Real browser-to-BFF test for the composer "+" action menu and the
// server-backed, per-user dismissal of landing suggestions. Starts the actual BFF (disposable
// SQLite, stubbed orchestrator) and serves the built dist, same harness as integration.browser.mjs.
import { spawn, spawnSync } from 'node:child_process'
import { existsSync } from 'node:fs'
import net from 'node:net'
import { chromium } from 'playwright'
import assert from 'node:assert/strict'
import { fileURLToPath } from 'node:url'
import path from 'node:path'

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../../..')
const UI = path.join(ROOT, 'frontend/app-ui')
if (!existsSync(path.join(UI, 'dist', 'index.html'))) throw new Error('dist missing; run npm run build first')

function freePort() {
  return new Promise((resolve, reject) => {
    const s = net.createServer()
    s.once('error', reject)
    s.listen(0, '127.0.0.1', () => { const a = s.address(); const p = typeof a === 'object' && a ? a.port : 0; s.close((e) => (e ? reject(e) : resolve(p))) })
  })
}
function waitFor(proc, pattern, ms = 20000) {
  return new Promise((resolve, reject) => {
    if (pattern.test(proc.buf)) return resolve()
    const t = setTimeout(() => reject(new Error(`timeout waiting for ${pattern}`)), ms)
    const on = () => { if (pattern.test(proc.buf)) { clearTimeout(t); resolve() } }
    proc.stdout.on('data', on); proc.stderr.on('data', on)
  })
}
function start(cmd, args, extraEnv = {}, cwd = ROOT) {
  const proc = spawn(cmd, args, { cwd, env: { ...process.env, ...extraEnv }, stdio: ['ignore', 'pipe', 'pipe'], detached: true })
  proc.buf = ''
  const collect = (b) => { proc.buf += b.toString() }
  proc.stdout.on('data', collect); proc.stderr.on('data', collect)
  return proc
}
function reap(proc) {
  if (!proc?.pid) return
  spawnSync('pkill', ['-TERM', '-P', String(proc.pid)], { stdio: 'ignore' })
  try { process.kill(-proc.pid, 'SIGTERM') } catch { /* gone */ }
  try { proc.kill('SIGKILL') } catch { /* gone */ }
}

const BFF_PORT = await freePort()
const UI_PORT = await freePort()
const UI_URL = `http://127.0.0.1:${UI_PORT}`
const PW = 'correct-horse-battery'
const NAV = { waitUntil: 'load' }

async function signIn(page, username) {
  await page.goto(UI_URL, NAV)
  await page.locator('input[autocomplete="username"]').waitFor({ state: 'visible', timeout: 20000 })
  await page.fill('input[autocomplete="username"]', username)
  await page.fill('input[type="password"]', PW)
  await page.getByTestId('sign-in').click()
  await page.getByTestId('sidebar').waitFor({ state: 'visible', timeout: 20000 })
}

const out = { kind: 'COMPOSER', uiPort: UI_PORT }
const bff = start('uv', ['run', '--project', 'frontend', 'python', 'frontend/app-ui/tests/integration/harness.py'],
  { PYTHONPATH: path.join(ROOT, 'frontend'), ALIS_ORCH_TOKEN: 'test-only-token', ALIS_HARNESS_PORT: String(BFF_PORT) })
const bffReady = waitFor(bff, /READY /)
const ui = start('npx', ['vite', 'preview', '--host', '127.0.0.1', '--port', String(UI_PORT), '--strictPort'],
  { ALIS_UI_API: `http://127.0.0.1:${BFF_PORT}`, NO_COLOR: '1' }, UI)
const uiReady = waitFor(ui, /Local:/)

let browser
try {
  await Promise.all([bffReady, uiReady])
  browser = await chromium.launch()
  const page = await browser.newPage()
  await signIn(page, 'ann')

  // ---- Composer "+" action menu ----
  const trigger = page.getByTestId('composer-attach')
  await trigger.waitFor({ state: 'visible', timeout: 20000 })
  assert.equal(await page.getByTestId('composer-menu').count(), 0, 'menu starts closed')
  await trigger.click()
  await page.getByTestId('composer-menu').waitFor({ state: 'visible', timeout: 8000 })
  out.menuOpens = true
  assert.equal(await trigger.getAttribute('aria-expanded'), 'true', 'trigger marks expanded')
  out.hasUploadAction = await page.getByTestId('composer-menu-upload').isVisible()
  const modeItems = await page.locator('[data-testid^="composer-menu-mode-"]').count()
  out.hasCapabilityActions = modeItems > 0
  assert.ok(modeItems > 0, 'menu lists at least one capability')
  // Escape closes and returns focus to the trigger.
  await page.keyboard.press('Escape')
  await page.getByTestId('composer-menu').waitFor({ state: 'detached', timeout: 8000 })
  out.escapeCloses = (await page.getByTestId('composer-menu').count()) === 0
  // Selecting a capability from the menu closes it (and selects the mode).
  await trigger.click()
  await page.getByTestId('composer-menu').waitFor({ state: 'visible', timeout: 8000 })
  await page.locator('[data-testid^="composer-menu-mode-"]').first().click()
  await page.getByTestId('composer-menu').waitFor({ state: 'detached', timeout: 8000 })
  out.menuActionRuns = (await page.getByTestId('composer-menu').count()) === 0

  // ---- Menu accessibility ----
  await trigger.click()
  out.menuHasMenuRole = (await page.getByTestId('composer-menu').getAttribute('role')) === 'menu'
  out.triggerHasHaspopup = (await trigger.getAttribute('aria-haspopup')) === 'menu'
  await page.keyboard.press('Escape')
  await page.getByTestId('composer-menu').waitFor({ state: 'detached', timeout: 8000 })

  // ---- Server-backed per-user suggestion dismissal ----
  await page.goto(UI_URL, NAV) // back to the neutral landing
  await page.getByTestId('sidebar').waitFor({ state: 'visible', timeout: 20000 })
  const before = await page.getByTestId('suggestion-card').count()
  out.suggestionsPresent = before > 0
  assert.ok(before > 0, 'landing shows suggestion cards')
  await page.getByTestId('suggestion-remove').first().click()
  // the card count drops immediately
  await page.waitForFunction((n) => document.querySelectorAll('[data-testid=suggestion-card]').length === n, before - 1, { timeout: 8000 })
  out.dismissImmediate = (await page.getByTestId('suggestion-card').count()) === before - 1
  // reload: the dismissal persists from the server (not just this session)
  await page.reload(NAV)
  await page.getByTestId('sidebar').waitFor({ state: 'visible', timeout: 20000 })
  await page.waitForFunction((n) => document.querySelectorAll('[data-testid=suggestion-card]').length === n, before - 1, { timeout: 8000 })
  out.dismissPersistsAfterReload = (await page.getByTestId('suggestion-card').count()) === before - 1

  console.log(JSON.stringify(out, null, 2))
  for (const key of ['menuOpens', 'hasUploadAction', 'hasCapabilityActions', 'escapeCloses', 'menuActionRuns',
    'menuHasMenuRole', 'triggerHasHaspopup',
    'suggestionsPresent', 'dismissImmediate', 'dismissPersistsAfterReload']) {
    assert.equal(out[key], true, key)
  }
  console.log('composer browser: ok')
} finally {
  if (browser) await browser.close()
  reap(ui); reap(bff)
}
