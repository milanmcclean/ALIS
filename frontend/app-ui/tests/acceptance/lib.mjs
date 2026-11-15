// Shared plumbing for the acceptance suites: process control, sign-in, evidence capture.
import { spawn, spawnSync } from 'node:child_process'
import net from 'node:net'
import { mkdirSync, writeFileSync } from 'node:fs'
import path from 'node:path'

export const PW = 'correct-horse-battery'

export function freePort() {
  return new Promise((res, rej) => {
    const s = net.createServer()
    s.once('error', rej)
    s.listen(0, '127.0.0.1', () => { const p = s.address().port; s.close((e) => (e ? rej(e) : res(p))) })
  })
}

export function start(cmd, args, env, cwd) {
  const p = spawn(cmd, args, { cwd, env: { ...process.env, ...env }, stdio: ['ignore', 'pipe', 'pipe'], detached: true })
  p.buf = ''
  const c = (b) => { p.buf += b.toString() }
  p.stdout.on('data', c)
  p.stderr.on('data', c)
  return p
}

export function waitFor(proc, re, ms = 60000) {
  return new Promise((res, rej) => {
    if (re.test(proc.buf)) return res()
    const t = setTimeout(() => rej(new Error(`timeout ${re}\n${proc.buf.slice(-1500)}`)), ms)
    const on = () => { if (re.test(proc.buf)) { clearTimeout(t); res() } }
    proc.stdout.on('data', on)
    proc.stderr.on('data', on)
  })
}

export function reap(p) {
  if (!p?.pid) return
  try { process.kill(-p.pid, 'SIGTERM') } catch { /* gone */ }
  spawnSync('sleep', ['1'])
  try { process.kill(-p.pid, 'SIGKILL') } catch { /* gone */ }
}

export async function signIn(page, url, username) {
  await page.goto(url, { waitUntil: 'load' })
  await page.locator('input[autocomplete="username"]').waitFor({ state: 'visible', timeout: 20000 })
  await page.fill('input[autocomplete="username"]', username)
  await page.fill('input[type="password"]', PW)
  await page.getByTestId('sign-in').click()
  await page.getByTestId('sidebar').waitFor({ state: 'visible', timeout: 20000 })
}

export function must(cond, msg) { if (!cond) throw new Error(msg) }

// One recorder per run: named checks, screenshots, console + failed-request capture.
export function recorder(outDir, label) {
  mkdirSync(path.join(outDir, 'shots'), { recursive: true })
  const results = []
  const consoleErrors = []
  const networkErrors = []
  let induced = false
  const rec = {
    results, consoleErrors, networkErrors,
    // Wrap steps that deliberately provoke a failure, so its console/network noise isn't counted as a defect.
    induced(v) { induced = v },
    watch(page, who) {
      page.on('console', (m) => { if (m.type() === 'error' && !induced) consoleErrors.push(`[${who}] ${m.text().slice(0, 300)}`) })
      page.on('pageerror', (e) => consoleErrors.push(`[${who}] pageerror ${String(e).slice(0, 300)}`))
      page.on('response', (r) => {
        if (r.status() >= 500 && !induced) networkErrors.push(`[${who}] ${r.status()} ${r.request().method()} ${r.url().replace(/^https?:\/\/[^/]+/, '')}`)
      })
      page.on('requestfailed', (r) => {
        const why = r.failure()?.errorText || ''
        if (!induced && !/ERR_ABORTED/.test(why)) networkErrors.push(`[${who}] failed ${r.url().replace(/^https?:\/\/[^/]+/, '')} ${why}`)
      })
    },
    async shot(page, name, opts = {}) {
      const f = path.join(outDir, 'shots', `${label}-${name}.png`)
      await page.screenshot({ path: f, ...opts }).catch(() => {})
      return f
    },
    async check(area, name, fn, page) {
      try {
        const detail = await fn()
        results.push({ area, name, pass: true, detail: detail ?? '' })
      } catch (e) {
        results.push({ area, name, pass: false, detail: String(e?.message || e).split('\n')[0].slice(0, 400) })
        if (page) await rec.shot(page, `FAIL-${area}-${name}`.replace(/[^a-z0-9-]+/gi, '_').slice(0, 90))
      }
    },
    finish(extra = {}) {
      const failed = results.filter((r) => !r.pass)
      const summary = { label, ...extra, checks: results.length, passed: results.length - failed.length, failed: failed.length, results, consoleErrors, networkErrors }
      writeFileSync(path.join(outDir, `${label}-results.json`), JSON.stringify(summary, null, 2))
      for (const r of results) console.log(`  [${r.pass ? 'PASS' : 'FAIL'}] ${r.area} :: ${r.name}${r.pass ? (r.detail ? '  (' + r.detail + ')' : '') : '  -> ' + r.detail}`)
      console.log(`${label}: ${summary.passed}/${summary.checks} passed; console errors ${consoleErrors.length}; network errors ${networkErrors.length}`)
      return summary
    },
  }
  return rec
}
