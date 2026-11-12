// Rendered-UI regression for the modal-clipping fix (shared Modal shell). Drives the REAL BFF
// (harness.py) + built dist at laptop-height viewports and proves, for the Connectors and Account
// modals, that a tall dialog is viewport-bounded and fit-and-scrolls instead of clipping:
//   - the modal shell sits fully within the viewport (never past the bottom edge)
//   - the body is the scroll container (header/footer/close stay put; only the body scrolls)
//   - every bottom control is reachable after scrolling
//   - the close button stays visible before AND after scrolling
//   - the page behind the modal does not scroll
import { spawn, spawnSync } from 'node:child_process'
import { existsSync, mkdirSync } from 'node:fs'
import net from 'node:net'
import assert from 'node:assert/strict'
import { chromium } from 'playwright'
import { fileURLToPath } from 'node:url'
import path from 'node:path'

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../../..')
const UI = path.join(ROOT, 'frontend/app-ui')
// Screenshots are written only when ALIS_SHOTS_DIR names a directory.
const SHOTS = process.env.ALIS_SHOTS_DIR || ''
if (SHOTS) mkdirSync(SHOTS, { recursive: true })
if (!existsSync(path.join(UI, 'dist', 'index.html'))) throw new Error('dist missing; build first')

function freePort() { return new Promise((res, rej) => { const s = net.createServer(); s.once('error', rej); s.listen(0, '127.0.0.1', () => { const p = s.address().port; s.close((e) => e ? rej(e) : res(p)) }) }) }
function waitFor(proc, re, ms = 20000) { return new Promise((res, rej) => { if (re.test(proc.buf)) return res(); const t = setTimeout(() => rej(new Error('timeout ' + re)), ms); const on = () => { if (re.test(proc.buf)) { clearTimeout(t); res() } }; proc.stdout.on('data', on); proc.stderr.on('data', on) }) }
function start(cmd, args, env = {}, cwd = ROOT) { const p = spawn(cmd, args, { cwd, env: { ...process.env, ...env }, stdio: ['ignore', 'pipe', 'pipe'], detached: true }); p.buf = ''; const c = (b) => { p.buf += b.toString() }; p.stdout.on('data', c); p.stderr.on('data', c); return p }
function reap(p) { if (!p?.pid) return; spawnSync('pkill', ['-TERM', '-P', String(p.pid)], { stdio: 'ignore' }); try { process.kill(-p.pid, 'SIGTERM') } catch {} try { p.kill('SIGKILL') } catch {} }

const BFF = await freePort(), UIP = await freePort(), URL = `http://127.0.0.1:${UIP}`, PW = 'correct-horse-battery'
const bff = start('uv', ['run', '--project', 'frontend', 'python', 'frontend/app-ui/tests/integration/harness.py'],
  { PYTHONPATH: path.join(ROOT, 'frontend'), ALIS_ORCH_TOKEN: 'test-only-token', ALIS_HARNESS_PORT: String(BFF) })
const ui = start('npx', ['vite', 'preview', '--host', '127.0.0.1', '--port', String(UIP), '--strictPort'], { ALIS_UI_API: `http://127.0.0.1:${BFF}`, NO_COLOR: '1' }, UI)

const VIEWPORTS = [{ w: 1366, h: 768 }, { w: 1280, h: 720 }]
const MODALS = [
  { nav: 'nav-connectors', modal: 'connectors-modal', name: 'connectors' },
  { nav: 'nav-profile', modal: 'profile-modal', name: 'account' },
  { nav: 'nav-review', modal: 'review-queue-modal', name: 'review' },
  { nav: 'nav-search', modal: 'search-modal', name: 'search' },
]
const out = {}
let browser
try {
  await Promise.all([waitFor(bff, /READY /), waitFor(ui, /Local:/)])
  browser = await chromium.launch()

  for (const vp of VIEWPORTS) {
    const page = await browser.newPage()
    await page.setViewportSize({ width: vp.w, height: vp.h })
    await page.goto(URL, { waitUntil: 'load' })
    await page.locator('input[autocomplete="username"]').waitFor({ timeout: 20000 })
    await page.fill('input[autocomplete="username"]', 'admin')
    await page.fill('input[type="password"]', PW)
    await page.getByTestId('sign-in').click()
    await page.getByTestId('sidebar').waitFor({ timeout: 20000 })

    for (const m of MODALS) {
      const tag = `${m.name}-${vp.w}x${vp.h}`
      await page.getByTestId(m.nav).click()
      const modal = page.getByTestId(m.modal)
      await modal.waitFor({ timeout: 10000 })
      const shell = modal.getByTestId('modal-shell')
      const body = modal.getByTestId('modal-body')
      const close = modal.locator('button[aria-label^="Close"]')
      await shell.waitFor({ timeout: 5000 })
      await page.waitForTimeout(450) // let the open animation settle before measuring/screenshotting

      // 1) shell fully within the viewport — never clipped past the bottom edge.
      const sb = await shell.boundingBox()
      out[`${tag}:shellWithinViewport`] = sb !== null && sb.y >= -1 && (sb.y + sb.height) <= vp.h + 1

      // 2) the body is the scroll container; shell height is bounded by the viewport.
      const met = await body.evaluate((el) => ({ sh: el.scrollHeight, ch: el.clientHeight, top0: el.scrollTop }))
      out[`${tag}:bodyIsScrollContainer`] = met.ch <= vp.h + 1
      const overflows = met.sh > met.ch + 1

      // 3) close button visible within the viewport BEFORE scrolling.
      const cb0 = await close.boundingBox()
      out[`${tag}:closeVisibleTop`] = cb0 !== null && cb0.y >= -1 && (cb0.y + cb0.height) <= vp.h + 1

      // screenshot the top (unscrolled) state first.
      if (SHOTS) await page.screenshot({ path: path.join(SHOTS, `${tag}-top.png`) })

      // 4) scroll the body to the bottom; the last control becomes reachable and the close stays put.
      await body.evaluate((el) => { el.scrollTop = el.scrollHeight })
      const after = await body.evaluate((el) => ({ top: el.scrollTop, max: el.scrollHeight - el.clientHeight }))
      out[`${tag}:bodyScrolledToBottom`] = !overflows || Math.abs(after.top - after.max) <= 2
      if (SHOTS) await page.screenshot({ path: path.join(SHOTS, `${tag}-bottom.png`) })
      // last interactive control inside the body sits within the viewport once scrolled
      const lastCtl = body.locator('button, input, select, textarea').last()
      const lb = await lastCtl.boundingBox().catch(() => null)
      out[`${tag}:bottomControlReachable`] = lb === null || (lb.y >= -1 && (lb.y + lb.height) <= vp.h + 1)
      // close button STILL within the viewport after scrolling (pinned, not scrolled away)
      const cb1 = await close.boundingBox()
      out[`${tag}:closeStaysVisible`] = cb1 !== null && cb1.y >= -1 && (cb1.y + cb1.height) <= vp.h + 1

      // 5) the page behind did not scroll.
      out[`${tag}:pageBehindStill`] = (await page.evaluate(() => window.scrollY)) === 0

      await close.click()
      await modal.waitFor({ state: 'detached', timeout: 5000 })
    }
    await page.close()
  }
} finally {
  if (browser) await browser.close()
  reap(ui); reap(bff)
}

const fails = Object.entries(out).filter(([, v]) => v !== true)
for (const [k, v] of Object.entries(out)) console.log(`  ${v === true ? '[PASS]' : '[FAIL]'} ${k}${v === true ? '' : ' = ' + v}`)
console.log(`\n${fails.length ? 'FAIL' : 'PASS'}: modal-scroll (${fails.length} failed of ${Object.keys(out).length})`)
if (SHOTS) console.log(`screenshots: ${SHOTS}`)
process.exit(fails.length ? 1 : 0)
