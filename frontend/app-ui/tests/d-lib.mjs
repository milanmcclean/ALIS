// Shared boot for the design browser suites (composer, "+" menu, account and
// connectors dialogs). Same stack as tests/acceptance: the real BFF on a disposable SQLite database with
// a stubbed orchestrator transport, and `vite preview` serving the BUILT bundle in ALIS_UI_DIR/dist, so
// a baseline build and a candidate build are judged by identical checks.
//
//   ALIS_UI_DIR    app-ui directory whose dist/ is served
//   ALIS_BFF_ROOT  repository root that holds frontend/app-ui/server
//   ALIS_OUT       output directory (results JSON + shots/)
//   ALIS_LABEL     label for this run (default "build")
import { chromium } from 'playwright'
import path from 'node:path'
import { readdirSync } from 'node:fs'
import { freePort, start, waitFor, reap, recorder, must, PW } from './acceptance/lib.mjs'

export { must, PW }
export { signIn } from './acceptance/lib.mjs'

export async function boot(suite) {
  const UI = process.env.ALIS_UI_DIR
  const BFF_ROOT = process.env.ALIS_BFF_ROOT
  const OUT = process.env.ALIS_OUT
  const LABEL = `${process.env.ALIS_LABEL || 'build'}-${suite}`
  must(UI && BFF_ROOT && OUT, 'ALIS_UI_DIR, ALIS_BFF_ROOT and ALIS_OUT are required')
  const bundle = readdirSync(path.join(UI, 'dist', 'assets')).filter((f) => /^index-.*\.js$/.test(f))[0]
  const bffPort = await freePort()
  const uiPort = await freePort()
  const url = `http://127.0.0.1:${uiPort}`
  const bff = start('uv', ['run', '--project', 'frontend', 'python', 'frontend/app-ui/tests/integration/harness_ui.py'],
    { PYTHONPATH: path.join(BFF_ROOT, 'frontend'), ALIS_ORCH_TOKEN: 'test-only-token', ALIS_HARNESS_PORT: String(bffPort) }, BFF_ROOT)
  const ui = start('npx', ['vite', 'preview', '--host', '127.0.0.1', '--port', String(uiPort), '--strictPort'],
    { ALIS_UI_API: `http://127.0.0.1:${bffPort}`, NO_COLOR: '1' }, UI)
  const rec = recorder(OUT, LABEL)
  let browser
  async function api(pathname, token, init = {}) {
    const r = await fetch(`http://127.0.0.1:${bffPort}${pathname}`, {
      ...init, headers: { 'Content-Type': 'application/json', ...(token ? { Authorization: `Bearer ${token}` } : {}) },
    })
    return { status: r.status, body: await r.json().catch(() => null) }
  }
  async function login(username) {
    return (await api('/api/auth/login', null, { method: 'POST', body: JSON.stringify({ username, password: PW }) })).body
  }
  async function up() {
    await Promise.all([waitFor(bff, /READY /), waitFor(ui, /Local:/)])
    browser = await chromium.launch()
    return browser
  }
  async function down() {
    if (browser) await browser.close().catch(() => {})
    reap(bff); reap(ui)
  }
  function finish() {
    const summary = rec.finish({ bundle, ui: UI })
    process.exit(summary.failed ? 1 : 0)
  }
  return { url, rec, api, login, up, down, finish, OUT, LABEL, bundle }
}
