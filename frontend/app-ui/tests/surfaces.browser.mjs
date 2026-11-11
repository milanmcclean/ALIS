// Rendered-UI regression for the conversation and connector surfaces, driven against the real BFF
// (harness.py) and the built dist. Each assertion inspects user-visible text/markup, not internal state:
//   A  the landing's background (mark watermark and daylight) is present on a capability page too
//   B  the capability action reads "Also draft a note" with no "(unverified)" tail
//   C  the model picker shows what is loaded now, and the selected model's residency agrees with More Models
//   D  the Connectors surface offers a real AI-providers experience with honest methods and no fake OAuth
// Run one model as loaded (ALIS_HARNESS_LOADED_MODEL) so the affirmative "Loaded" path is exercised end to end.
// External providers are turned on for this run (ALIS_AI_PROVIDERS_ENABLED) so the add form renders.
import { spawn, spawnSync } from 'node:child_process'
import { existsSync } from 'node:fs'
import net from 'node:net'
import assert from 'node:assert/strict'
import { chromium } from 'playwright'
import { fileURLToPath } from 'node:url'
import path from 'node:path'

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../../..')
const UI = path.join(ROOT, 'frontend/app-ui')
const LOADED = 'qwen3:30b-a3b-instruct-2507-q8_0'
if (!existsSync(path.join(UI, 'dist', 'index.html'))) throw new Error('dist missing; build first')

function freePort() {
  return new Promise((res, rej) => { const s = net.createServer(); s.once('error', rej); s.listen(0, '127.0.0.1', () => { const p = s.address().port; s.close((e) => e ? rej(e) : res(p)) }) })
}
function waitFor(proc, re, ms = 20000) {
  return new Promise((res, rej) => { if (re.test(proc.buf)) return res(); const t = setTimeout(() => rej(new Error('timeout ' + re)), ms); const on = () => { if (re.test(proc.buf)) { clearTimeout(t); res() } }; proc.stdout.on('data', on); proc.stderr.on('data', on) })
}
function start(cmd, args, env = {}, cwd = ROOT) { const p = spawn(cmd, args, { cwd, env: { ...process.env, ...env }, stdio: ['ignore', 'pipe', 'pipe'], detached: true }); p.buf = ''; const c = (b) => { p.buf += b.toString() }; p.stdout.on('data', c); p.stderr.on('data', c); return p }
function reap(p) { if (!p?.pid) return; spawnSync('pkill', ['-TERM', '-P', String(p.pid)], { stdio: 'ignore' }); try { process.kill(-p.pid, 'SIGTERM') } catch {} try { p.kill('SIGKILL') } catch {} }

const BFF = await freePort(), UIP = await freePort(), URL = `http://127.0.0.1:${UIP}`, PW = 'correct-horse-battery'
const NAV = { waitUntil: 'load' }
const bff = start('uv', ['run', '--project', 'frontend', 'python', 'frontend/app-ui/tests/integration/harness.py'],
  { PYTHONPATH: path.join(ROOT, 'frontend'), ALIS_ORCH_TOKEN: 'test-only-token', ALIS_HARNESS_PORT: String(BFF), ALIS_HARNESS_LOADED_MODEL: LOADED, ALIS_AI_PROVIDERS_ENABLED: '1' })
const ui = start('npx', ['vite', 'preview', '--host', '127.0.0.1', '--port', String(UIP), '--strictPort'], { ALIS_UI_API: `http://127.0.0.1:${BFF}`, NO_COLOR: '1' }, UI)

const out = {}
let browser
try {
  await Promise.all([waitFor(bff, /READY /), waitFor(ui, /Local:/)])
  browser = await chromium.launch()
  const page = await browser.newPage()
  await page.setViewportSize({ width: 1280, height: 900 })
  await page.goto(URL, NAV)
  await page.locator('input[autocomplete="username"]').waitFor({ timeout: 20000 })
  await page.fill('input[autocomplete="username"]', 'admin')
  await page.fill('input[type="password"]', PW)
  await page.getByTestId('sign-in').click()
  await page.getByTestId('sidebar').waitFor({ timeout: 20000 })

  // C — model picker: what's loaded now, and selected-vs-loaded agreement. The picker lives in the
  // landing composer, so assert it before navigating away.
  await page.getByTestId('model-button').click()
  await page.getByTestId('model-menu').waitFor({ timeout: 10000 })
  out.loadedNowNamesModel = /Loaded now\s*·\s*Qwen3 30B/i.test(await page.getByTestId('model-loaded-now').innerText())
  const selRuntime = (await page.getByTestId('selected-runtime').innerText()).trim()
  out.selectedShowsLoaded = /Selected\s*·\s*Loaded\b/i.test(selRuntime)
  out.selectedNotOverclaimed = !/not loaded|not resident/i.test(selRuntime) // it really is loaded in this run
  await page.getByTestId('model-more').click()
  await page.getByTestId('model-list').waitFor({ timeout: 10000 })
  const qwenRow = await page.getByTestId(`engine-${LOADED}`).innerText()
  const vlRow = await page.getByTestId('engine-qwen3-vl:32b-instruct-q8_0').innerText()
  // The loaded model reads "Loaded" in More Models too (agrees with the selected row); an idle one reads
  // "Installed, not loaded". No row claims a residency the backend did not report.
  out.moreModelsAgreesLoaded = /·\s*Loaded\b/i.test(qwenRow)
  out.idleModelSaysNotLoaded = /Installed, not loaded/i.test(vlRow)
  await page.keyboard.press('Escape')

  // A + B — a capability page carries the architectural background and the un-suffixed action label.
  await page.getByRole('button', { name: 'Checklist Drafting' }).click()
  await page.getByTestId('arch-background').first().waitFor({ timeout: 10000 })
  out.capabilityHasArchBackground = await page.getByTestId('arch-background').first().isVisible()
  const draftBtn = page.getByRole('button', { name: /Also draft a note/ })
  await draftBtn.waitFor({ timeout: 10000 })
  out.draftNoteLabelClean = !/unverified/i.test(await draftBtn.innerText())

  // D — Connectors offers a real AI-providers experience with honest methods and no fabricated OAuth.
  await page.getByTestId('nav-connectors').click()
  await page.getByTestId('ai-providers').waitFor({ timeout: 10000 })
  const providers = await page.getByTestId('ai-providers').innerText()
  // The form renders once the server says providers are on for this deployment.
  out.providersHasForm = await page.getByTestId('provider-form').waitFor({ timeout: 10000 }).then(() => true, () => false)
  out.providersStatesMethods = /Anthropic/i.test(providers) && /OpenAI/i.test(providers) && /Cursor/i.test(providers)
  out.providersCursorHonest = /Not supported here/i.test(providers)
  out.providersApiKeyNotSubscription = /not an API key|does not grant API access|not a consumer login/i.test(providers)
  // No fake "Connect Claude/ChatGPT/Cursor" OAuth button anywhere in the modal.
  const connectBtns = await page.getByRole('button', { name: /Connect (Claude|ChatGPT|Cursor|with Google)/i }).count()
  out.noFakeOAuthButtons = connectBtns === 0
} finally {
  if (browser) await browser.close()
  reap(ui); reap(bff)
}

console.log(JSON.stringify({ kind: 'SURFACES', ...out }, null, 2))
for (const [k, v] of Object.entries(out)) assert.equal(v, true, `surfaces regression failed: ${k}`)
console.log('surfaces browser: ok')
