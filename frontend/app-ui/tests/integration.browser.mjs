// REAL browser-to-BFF integration. Starts the actual FastAPI BFF with a disposable
// SQLite database and a stubbed orchestrator transport. The React UI talks HTTP
// to that BFF (Vite proxy). Labeled INTEGRATION, not MOCKED.
import { spawn, spawnSync } from 'node:child_process'
import { closeSync, existsSync, ftruncateSync, mkdtempSync, openSync, rmSync } from 'node:fs'
import net from 'node:net'
import os from 'node:os'
import { chromium } from 'playwright'
import assert from 'node:assert/strict'
import { fileURLToPath } from 'node:url'
import path from 'node:path'

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../../..')
const UI = path.join(ROOT, 'frontend/app-ui')
if (!existsSync(path.join(UI, 'dist', 'index.html'))) {
  throw new Error('frontend/app-ui/dist is missing; run npm run build first')
}

function freePort() {
  return new Promise((resolve, reject) => {
    const server = net.createServer()
    server.once('error', reject)
    server.listen(0, '127.0.0.1', () => {
      const addr = server.address()
      const port = typeof addr === 'object' && addr ? addr.port : 0
      server.close((err) => (err ? reject(err) : resolve(port)))
    })
  })
}

const BFF_PORT = Number(process.env.ALIS_HARNESS_PORT) || await freePort()
const UI_PORT = Number(process.env.ALIS_UI_PORT) || await freePort()
const UI_URL = `http://127.0.0.1:${UI_PORT}`
const PW = 'correct-horse-battery'
const NAV = { waitUntil: 'load' }
const COLD_LOGINS = 3

function waitFor(proc, pattern, ms = 20000) {
  return new Promise((resolve, reject) => {
    if (pattern.test(proc.buf)) return resolve()
    const t = setTimeout(() => reject(new Error(`timeout waiting for ${pattern}`)), ms)
    const on = () => {
      if (pattern.test(proc.buf)) { clearTimeout(t); proc.stdout.off('data', on); proc.stderr.off('data', on); resolve() }
    }
    proc.stdout.on('data', on)
    proc.stderr.on('data', on)
  })
}

function start(cmd, args, extraEnv = {}, cwd = ROOT) {
  const proc = spawn(cmd, args, {
    cwd,
    env: { ...process.env, ...extraEnv },
    stdio: ['ignore', 'pipe', 'pipe'],
    detached: true,
  })
  proc.buf = ''
  const collect = (b) => { proc.buf += b.toString(); process.stdout.write(b) }
  proc.stdout.on('data', collect)
  proc.stderr.on('data', (b) => { proc.buf += b.toString(); process.stderr.write(b) })
  return proc
}

function killTree(proc) {
  if (!proc?.pid) return
  spawnSync('pkill', ['-TERM', '-P', String(proc.pid)], { stdio: 'ignore' })
  try { process.kill(-proc.pid, 'SIGTERM') } catch { /* not a group leader */ }
  try { proc.kill('SIGTERM') } catch { /* already gone */ }
}

async function reap(proc, ms = 2000) {
  if (!proc) return
  killTree(proc)
  await Promise.race([
    new Promise((resolve) => proc.once('exit', resolve)),
    new Promise((resolve) => setTimeout(resolve, ms)),
  ])
  if (proc.exitCode == null && proc.signalCode == null) {
    try { process.kill(-proc.pid, 'SIGKILL') } catch {
      try { proc.kill('SIGKILL') } catch { /* already gone */ }
    }
  }
}

const bff = start('uv', ['run', '--project', 'frontend', 'python', 'frontend/app-ui/tests/integration/harness.py'], {
  PYTHONPATH: path.join(ROOT, 'frontend'),
  ALIS_ORCH_TOKEN: 'test-only-token',
  ALIS_HARNESS_PORT: String(BFF_PORT),
})
const bffReady = waitFor(bff, /READY /)
// NO_COLOR: Vite colours its banner when CI is set, which splits "Local:" with escape codes.
const ui = start('npx', ['vite', 'preview', '--host', '127.0.0.1', '--port', String(UI_PORT), '--strictPort'], {
  ALIS_UI_API: `http://127.0.0.1:${BFF_PORT}`,
  NO_COLOR: '1',
}, UI)
const uiReady = waitFor(ui, /Local:/)

const LARGE_BYTES = 256 * 1024 * 1024 + 1
const scratch = mkdtempSync(path.join(os.tmpdir(), 'alis-int-'))
const largePdf = path.join(scratch, 'set-large.pdf')
{
  const fd = openSync(largePdf, 'w')
  ftruncateSync(fd, LARGE_BYTES)
  closeSync(fd)
}

async function signIn(page, username) {
  await page.goto(UI_URL, NAV)
  await page.locator('input[autocomplete="username"]').waitFor({ state: 'visible', timeout: 20000 })
  await page.fill('input[autocomplete="username"]', username)
  await page.fill('input[type="password"]', PW)
  await page.getByTestId('sign-in').click()
  await page.getByTestId('sidebar').waitFor({ state: 'visible', timeout: 20000 })
}

async function sendText(page, text) {
  await page.getByTestId('nav-new-conversation').click()
  await page.locator('textarea').fill(text)
  await page.getByRole('button', { name: 'Send' }).click()
}

async function reloadThread(page, recentsName, visibleText) {
  await page.reload(NAV)
  await page.getByTestId('sidebar').waitFor({ state: 'visible', timeout: 20000 })
  if (await page.getByText(visibleText).count() === 0) {
    await page.getByRole('listitem', { name: recentsName }).click()
  }
  await page.getByText(visibleText).waitFor({ timeout: 15000 })
}

async function reloadPending(page, recentsName) {
  await page.reload(NAV)
  await page.getByTestId('sidebar').waitFor({ state: 'visible', timeout: 20000 })
  if (await page.getByTestId('job-cancel').count() === 0) {
    await page.getByRole('listitem', { name: recentsName }).click()
  }
  await page.waitForSelector('[data-testid=job-cancel]', { timeout: 8000 })
}

const out = { kind: 'INTEGRATION', harnessPort: BFF_PORT, uiPort: UI_PORT }
let browser
try {
  await Promise.all([bffReady, uiReady])
  browser = await chromium.launch()

  out.coldLoginPasses = 0
  for (let i = 0; i < COLD_LOGINS; i++) {
    const ctx = await browser.newContext()
    const cold = await ctx.newPage({ viewport: { width: 1280, height: 900 } })
    if (i === 0) {
      await cold.route('**/api/**', async (route) => {
        await new Promise((resolve) => setTimeout(resolve, 400))
        await route.continue()
      })
    }
    await signIn(cold, 'ann')
    out.coldLoginPasses += 1
    await ctx.close()
  }
  out.coldLoginAllPassed = out.coldLoginPasses === COLD_LOGINS

  const ann = await browser.newPage({ viewport: { width: 1280, height: 900 } })
  await signIn(ann, 'ann')
  out.signedIn = true
  // The status line shows a placeholder until the BFF answers; wait for an answer, not for the element.
  const computeStatus = ann.getByTestId('compute-status')
  const computeStatusText = /Compute available|Compute node unavailable|Compute node starting|Compute node in maintenance|Compute node degraded|Compute status unknown/
  await computeStatus.filter({ hasText: computeStatusText }).waitFor({ timeout: 15000 }).catch(() => {})
  out.computeStatusShown = computeStatusText.test(await computeStatus.innerText())

  await ann.reload(NAV)
  await ann.getByTestId('sidebar').waitFor({ state: 'visible', timeout: 20000 })
  out.sessionRestored = await ann.locator('input[autocomplete="username"]').count() === 0

  await ann.locator('textarea').fill('What is on sheet A1?')
  await ann.getByRole('button', { name: 'Send' }).click()
  await ann.getByText('Heard: What is on sheet A1?').waitFor({ timeout: 15000 })
  out.jobCompletedOnce = (await ann.getByText('Heard: What is on sheet A1?').count()) === 1

  const restartCtx = await browser.newContext()
  const restart = await restartCtx.newPage({ viewport: { width: 1280, height: 900 } })
  await signIn(restart, 'ann')
  // The recents list fills from the BFF after the sidebar renders; wait for the item, not for the element.
  await restart.getByRole('listitem', { name: /sheet A1/ }).waitFor({ timeout: 15000 }).catch(() => {})
  out.browserRestartSeesWork = /sheet A1/.test(await restart.locator('[data-testid=sidebar]').innerText())
  await restart.close()
  await restartCtx.close()

  await reloadThread(ann, /sheet A1/, 'Heard: What is on sheet A1?')
  out.reloadNoDuplicate = (await ann.getByText('Heard: What is on sheet A1?').count()) === 1

  await ann.getByTestId('nav-profile').click()
  await ann.getByTestId('profile-modal').waitFor()
  out.profileShowsAccount = /Ann/.test(await ann.getByTestId('profile-panel').innerText())
  await ann.getByTestId('profile-display-name').fill('Ann Marie')
  await ann.getByTestId('profile-request-name').click()
  await ann.getByText('Name change submitted for approval.').waitFor({ timeout: 8000 })
  out.profileNameRequestPending = true
  await ann.keyboard.press('Escape')
  const annTok = await ann.evaluate(() => localStorage.getItem('alis.token'))
  const memberQueue = await fetch(`http://127.0.0.1:${BFF_PORT}/api/admin/account-requests`, {
    headers: { Authorization: `Bearer ${annTok}` },
  })
  out.memberAdminQueue404 = memberQueue.status === 404
  const adminLogin = await fetch(`http://127.0.0.1:${BFF_PORT}/api/auth/login`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ username: 'admin', password: PW }),
  }).then((r) => r.json())
  const pending = await fetch(`http://127.0.0.1:${BFF_PORT}/api/admin/account-requests?state=pending`, {
    headers: { Authorization: `Bearer ${adminLogin.token}` },
  }).then((r) => r.json())
  const nameReq = (pending.requests || []).find((r) => r.kind === 'display_name')
  out.adminSeesMemberRequest = !!nameReq
  const resolved = await fetch(`http://127.0.0.1:${BFF_PORT}/api/admin/account-requests/${nameReq.id}/resolve`, {
    method: 'POST',
    headers: { Authorization: `Bearer ${adminLogin.token}`, 'Content-Type': 'application/json' },
    body: JSON.stringify({ state: 'approved', note: 'ok' }),
  })
  out.adminApprovedName = resolved.status === 200
  await ann.reload(NAV)
  await ann.getByTestId('sidebar').waitFor({ state: 'visible', timeout: 20000 })
  out.approvedNameOnSidebar = /Ann Marie/.test(await ann.getByTestId('nav-profile').innerText())
  await ann.getByRole('listitem', { name: /sheet A1/ }).waitFor({ timeout: 8000 })
  out.ownedWorkStillListed = true

  await sendText(ann, 'FAIL_BUSY please')
  await ann.getByText('The shared model capacity is busy. Try again shortly.').waitFor({ timeout: 15000 })
  out.structuredFailureShown = true
  await reloadThread(ann, /FAIL_BUSY/, 'The shared model capacity is busy. Try again shortly.')
  out.structuredFailureSurvivesReload = true
  out.retryHint = /You can try this again/.test(await ann.locator('main').innerText())
  await ann.getByTestId('job-retry').waitFor()
  out.retryControlShown = true

  await sendText(ann, 'FAIL_ORCH please')
  await ann.getByText(/orchestrator is unavailable|orchestrator unavailable/i).waitFor({ timeout: 15000 })
  out.orchestratorDownShown = true
  out.orchestratorDownNotSpinning = await ann.getByTestId('job-cancel').count() === 0

  await sendText(ann, 'HOLD status-outage')
  await ann.waitForSelector('[data-testid=job-cancel]', { timeout: 8000 })
  let statusFails = 0
  await ann.route(/\/api\/jobs\/[^/]+\/status$/, async (route) => {
    if (statusFails < 3 && route.request().method() === 'GET') {
      statusFails += 1
      await route.fulfill({
        status: 502, contentType: 'application/json',
        body: JSON.stringify({ detail: 'The orchestrator is unavailable.' }),
      })
      return
    }
    await route.continue()
  })
  await ann.getByText(/compute node is unavailable|orchestrator is unavailable/i).waitFor({ timeout: 12000 })
  out.statusOutageShown = true
  out.statusOutageNotCompleted = !/Heard: HOLD status-outage/.test(await ann.locator('main').innerText())
  await ann.unroute(/\/api\/jobs\/[^/]+\/status$/)
  await ann.waitForSelector('[data-testid=job-cancel]', { timeout: 15000 })
  out.statusOutageRecovered = true
  await ann.locator('[data-testid=job-cancel]').click()
  await ann.getByText(/cancelled before it finished|Cancellation was requested/i).waitFor({ timeout: 8000 })

  await sendText(ann, 'HOLD this')
  await ann.waitForSelector('[data-testid=job-cancel]', { timeout: 8000 })
  await ann.getByTestId('nav-new-conversation').click()
  out.navigatedDuringPending = true
  await ann.getByRole('listitem', { name: /HOLD this/ }).click()
  await ann.waitForSelector('[data-testid=job-cancel]', { timeout: 8000 })
  await ann.locator('[data-testid=job-cancel]').click()
  await ann.getByText(/cancelled before it finished|Cancellation was requested|may still finish/i).waitFor({ timeout: 8000 })
  await ann.reload(NAV)
  await ann.getByTestId('sidebar').waitFor({ state: 'visible', timeout: 20000 })
  if (await ann.getByText(/cancelled before it finished|Cancellation was requested|may still finish/i).count() === 0) {
    await ann.getByRole('listitem', { name: /HOLD this/ }).click()
  }
  await ann.getByText(/cancelled before it finished|Cancellation was requested|may still finish/i).waitFor({ timeout: 8000 })
  out.cancelStoppedJob = true
  out.cancelSurvivesReload = true

  await sendText(ann, 'HOLD_OCR the scans')
  await ann.waitForSelector('[data-testid=job-cancel]', { timeout: 8000 })
  await ann.getByTestId('task-progress').waitFor({ timeout: 8000 })
  const ocrText = await ann.locator('main').innerText()
  const ocrTask = await ann.getByTestId('task-progress').innerText()
  out.ocrStageShown = /reading scanned sheets/i.test(ocrText)
  out.ocrTaskStructured = /Extract text from scans|OCR · running/.test(ocrTask)
  await ann.locator('[data-testid=job-cancel]').click()
  await ann.getByText(/cancelled before it finished|Cancellation was requested/).waitFor({ timeout: 8000 })

  await sendText(ann, 'HOLD_LIMITED only a stage')
  await ann.waitForSelector('[data-testid=job-cancel]', { timeout: 8000 })
  await ann.getByTestId('task-progress-limited').waitFor({ timeout: 8000 })
  out.limitedProgressHonest = /did not publish step-by-step/i.test(await ann.getByTestId('task-progress-limited').innerText())
  await ann.locator('[data-testid=job-cancel]').click()
  await ann.getByText(/cancelled before it finished|Cancellation was requested/).waitFor({ timeout: 8000 })

  await sendText(ann, 'HOLD_LIFECYCLE the real stages')
  await ann.waitForSelector('[data-testid=job-cancel]', { timeout: 8000 })
  await ann.getByTestId('task-progress-events').waitFor({ timeout: 8000 })
  const lifeText = await ann.getByTestId('task-progress').innerText()
  out.lifecycleEventsShown = /Selecting the task and model/.test(lifeText) && /Running knowledge_qa/.test(lifeText)
  out.lifecycleNotFakeAgentStep = !/job · executing/i.test(lifeText)
  out.lifecycleHonestLimited = /not a step-by-step agent plan/i.test(await ann.getByTestId('task-progress-limited').innerText())
  await ann.locator('[data-testid=job-cancel]').click()
  await ann.getByText(/cancelled before it finished|Cancellation was requested/).waitFor({ timeout: 8000 })

  await sendText(ann, 'HOLD_WORKFLOW the research steps')
  await ann.waitForSelector('[data-testid=job-cancel]', { timeout: 8000 })
  await ann.getByTestId('task-progress-steps').waitFor({ timeout: 8000 })
  const wfText = await ann.getByTestId('task-progress').innerText()
  out.workflowStepsShown = /Plan research questions/.test(wfText) && /Retrieve and assess source evidence/.test(wfText)
  out.workflowNotControlPlane = !/job · executing/i.test(wfText)
  out.workflowNotLimited = (await ann.getByTestId('task-progress-limited').count()) === 0
  out.workflowToolRan = /corpus_search/.test(wfText)
  out.workflowPendingToolHidden = !/source_compare/.test(wfText)
  out.workflowNoInventedPercent = !/%/.test(wfText) && !/47/.test(wfText)
  out.workflowNoPrivateBlob = !/should never appear/.test(wfText) && !/a1b2c3d4e5f6/.test(wfText)
  out.workflowApprovalShown = /approval required: confirm the second source/.test(wfText)
  out.workflowRetryShown = /retry 2/.test(wfText)
  await ann.locator('[data-testid=job-cancel]').click()
  await ann.getByText(/cancelled before it finished|Cancellation was requested/).waitFor({ timeout: 8000 })

  await ann.getByTestId('model-button').click()
  await ann.getByTestId('model-more').click()
  const qwen = ann.getByTestId('engine-qwen3:30b-a3b-instruct-2507-q8_0')
  const nemo = ann.getByTestId('engine-nemotron-120b')
  await qwen.waitFor()
  await nemo.waitFor()
  out.idleOllamaInstalled = (await qwen.getAttribute('data-runtime-state')) === 'available_to_serve'
    && /Installed, not loaded/.test(await qwen.innerText())
  out.nemotronNotServing = (await nemo.getAttribute('data-runtime-state')) === 'configured'
    && /Configured, not serving/.test(await nemo.innerText())
  out.idleOllamaNotBroken = !/uninstalled|broken|faulted/i.test(await qwen.innerText())
  out.nemotronNotResident = (await nemo.getAttribute('data-runtime-state')) !== 'resident'
  out.heavyFallbackDisclosed = /heavy model.*not serving/i.test(await ann.getByTestId('model-fallback').innerText())
  await ann.keyboard.press('Escape')

  await sendText(ann, 'HOLD one')
  await ann.waitForSelector('[data-testid=job-cancel]', { timeout: 8000 })
  await ann.getByTestId('task-progress').waitFor({ timeout: 8000 })
  out.agentTaskShown = /Answer from the uploaded set/.test(await ann.getByTestId('task-progress').innerText())
  out.agentWaitingOnCapacity = /Shared model capacity/.test(await ann.getByTestId('task-progress').innerText())
  await sendText(ann, 'HOLD two')
  await ann.waitForSelector('[data-testid=job-cancel]', { timeout: 8000 })
  await ann.getByRole('listitem', { name: /HOLD one/ }).click()
  await ann.waitForSelector('[data-testid=job-cancel]', { timeout: 8000 })
  out.concurrentJobsRecovered = true

  await reloadPending(ann, /HOLD one/)
  // After the reload the progress panel fills from its own status poll, which lands after the page
  // first shows the recovered job. Wait for the held job's own progress text to render — an
  // observable state that proves the poll arrived and was applied — rather than assuming it has.
  await ann.getByTestId('task-progress').getByText('Answer from the uploaded set').waitFor({ timeout: 20000 })
  out.workerRecoveryReload = /Answer from the uploaded set/.test(await ann.getByTestId('task-progress').innerText())

  await sendText(ann, 'RACE_FINISH now')
  await ann.waitForSelector('[data-testid=job-cancel]', { timeout: 8000 })
  await ann.locator('[data-testid=job-cancel]').click()
  await ann.getByText('Finished despite cancellation.').waitFor({ timeout: 15000 })
  const raceText = await ann.locator('main').innerText()
  out.cancelRaceCompletionWins = /Finished despite cancellation/.test(raceText)
  out.cancelRaceNotDeclaredStopped = !/cancelled before it finished/.test(raceText)

  await sendText(ann, 'PLAN_REVIEW the 45-sheet set')
  await ann.getByTestId('plan-review-coverage-summary').waitFor({ timeout: 15000 })
  const coverage = await ann.getByTestId('plan-review-coverage-summary').innerText()
  out.planReviewIncomplete = /Reviewed 40 of 45 sheets/.test(coverage) && /not a complete review/.test(coverage)
  out.planReviewNoObsoleteCap = !/the cap is|sheets_total/.test(await ann.locator('main').innerText())
  out.planReviewDrawingSet = /set\.pdf/.test(await ann.getByTestId('plan-review-files').innerText())
  out.planReviewSheetGroups = (await ann.getByTestId('plan-review-sheet').count()) >= 2
  await ann.getByTestId('finding-F1').locator('a').first().click()
  out.findingNavigation = await ann.evaluate(() => location.hash === '#finding-F1')
  await ann.getByTestId('review-approve').waitFor({ timeout: 8000 })
  await ann.getByTestId('review-approve').click()
  await ann.getByTestId('review-state').waitFor({ timeout: 8000 })
  out.humanSignoff = /approved/i.test(await ann.getByTestId('review-flag').innerText())
  await ann.getByTestId('nav-review').click()
  await ann.getByTestId('review-queue-item').waitFor({ timeout: 8000 })
  out.reviewQueueShowsSignedOff = /approved/i.test(await ann.getByTestId('review-queue').innerText())
  await ann.getByTestId('review-queue-item').click()
  await ann.getByTestId('review-flag').waitFor({ timeout: 8000 })
  out.reviewQueueReopensConversation = /approved/i.test(await ann.getByTestId('review-flag').innerText())

  await sendText(ann, 'CITE_SOURCES please')
  // provenance is a collapsed "Sources" disclosure on its answer; open it to read the labels
  await ann.getByTestId('answer-sources-toggle').last().click({ timeout: 15000 })
  await ann.getByTestId('citations-session').waitFor({ timeout: 15000 })
  await ann.getByTestId('citations-curated').waitFor()
  out.sessionCitation = /set\.pdf.*sheet A1/.test(await ann.getByTestId('citations-session').innerText())
  out.curatedCitation = /office-notes|Organization record/.test(await ann.getByTestId('citations-curated').innerText())
  out.noFabricatedCitationLinks = await ann.locator('[data-testid=citations-session] a[href^="http"]').count() === 0

  await ann.getByTestId('nav-search').click()
  await ann.getByTestId('search-modal').waitFor()
  await ann.getByPlaceholder('Find across your work…').fill('sheet A1')
  await ann.getByTestId('search-hit').first().waitFor({ timeout: 8000 })
  out.searchAcrossWork = true
  await ann.keyboard.press('Escape')

  await sendText(ann, 'FAIL_EXPIRED result')
  await ann.getByText(/result is temporarily unavailable|output is unavailable/).waitFor({ timeout: 20000 })
  out.expiredResultHonest = true

  await sendText(ann, 'HOLD recover-me')
  await ann.waitForSelector('[data-testid=job-cancel]', { timeout: 8000 })
  await reloadPending(ann, /HOLD recover-me/)
  out.activeJobAfterReload = true

  await ann.getByTestId('nav-new-conversation').click()
  await ann.getByTestId('composer-file').setInputFiles({
    name: 'notes.exe', mimeType: 'application/x-msdownload', buffer: Buffer.from('MZ'),
  })
  await ann.locator('textarea').fill('read this')
  await ann.getByRole('button', { name: 'Send' }).click()
  await ann.getByText(/Only .* files can be read/i).waitFor({ timeout: 8000 })
  out.invalidTypeRefused = true

  let dropOnce = true
  await ann.route('**/api/jobs', async (route) => {
    if (dropOnce && route.request().method() === 'POST') {
      dropOnce = false
      await route.abort('connectionrefused')
      return
    }
    await route.continue()
  })
  await sendText(ann, 'after a dropped submit')
  await ann.getByText(/Could not reach the orchestrator|orchestrator is unavailable/i).waitFor({ timeout: 15000 })
  out.submitOutageShown = true
  await sendText(ann, 'after the node recovered')
  await ann.getByText('Heard: after the node recovered').waitFor({ timeout: 15000 })
  out.submitRecoveredAfterOutage = true
  await ann.unroute('**/api/jobs')

  let abortFirstPut = true
  await ann.route(/\/api\/uploads\/resumable\/[^/?]+(?:\?.*)?$/, async (route) => {
    if (route.request().method() === 'PUT' && abortFirstPut) {
      abortFirstPut = false
      await route.abort('connectionreset')
      return
    }
    await route.continue()
  })
  await ann.getByTestId('nav-new-conversation').click()
  await ann.getByTestId('composer-file').setInputFiles(largePdf)
  await ann.getByRole('button', { name: 'Send' }).click()
  await ann.getByTestId('upload-card').waitFor({ timeout: 30000 })
  out.largeUploadStarted = true
  await ann.getByText(/%/).waitFor({ timeout: 60000 })
  const beforeReload = await ann.getByTestId('upload-card').innerText()
  out.largeUploadInterrupted = /Reconnecting|Sending to the compute node/.test(beforeReload)
  await ann.reload(NAV)
  await ann.getByTestId('composer-file').setInputFiles(largePdf)
  await ann.getByRole('button', { name: 'Send' }).click()
  await ann.getByText('Heard: Uploaded set-large.pdf').waitFor({ timeout: 180000 })
  out.largeUploadResumedAfterReload = (await ann.getByText('Heard: Uploaded set-large.pdf').count()) === 1
    && (await ann.getByText('Uploaded set-large.pdf', { exact: true }).count()) === 1

  await ann.evaluate(() => localStorage.setItem('alis.token', 'expired-token'))
  await sendText(ann, 'after the session ended')
  await ann.waitForSelector('input[autocomplete="username"]', { timeout: 8000 })
  out.sessionExpirationReturnsToLogin = true
  await ann.getByTestId('need-help').click()
  await ann.fill('input[autocomplete="username"]', 'nobody@example.com')
  await ann.getByTestId('recovery-submit').click()
  await ann.getByTestId('recovery-note').waitFor()
  const recoveryCopy = await ann.getByTestId('recovery-note').innerText()
  out.recoveryNoEmailClaim = /no email is sent/i.test(recoveryCopy) && !/email was sent|we've sent/i.test(recoveryCopy)
  await ann.goto(UI_URL, NAV)
  out.loggedOutCannotSeeWork = await ann.locator('[data-testid=sidebar]').count() === 0
  out.loggedOut = true

  const benCtx = await browser.newContext()
  const ben = await benCtx.newPage({ viewport: { width: 1280, height: 900 } })
  await signIn(ben, 'ben')
  const benSide = await ben.locator('[data-testid=sidebar]').innerText()
  out.benDoesNotSeeAnn = !/sheet A1|FAIL_BUSY|Heard:|PLAN_REVIEW|set-large/.test(benSide)
  await ben.close()
  await benCtx.close()
  await ann.close()
} finally {
  try { rmSync(scratch, { recursive: true, force: true }) } catch { /* disposable */ }
  if (browser) await browser.close()
  await reap(ui)
  await reap(bff)
}

console.log(JSON.stringify(out, null, 2))
for (const key of [
  'coldLoginAllPassed', 'computeStatusShown',
  'signedIn', 'sessionRestored', 'jobCompletedOnce', 'browserRestartSeesWork', 'reloadNoDuplicate',
  'profileShowsAccount', 'profileNameRequestPending', 'memberAdminQueue404', 'adminSeesMemberRequest',
  'adminApprovedName', 'approvedNameOnSidebar', 'ownedWorkStillListed',
  'structuredFailureShown', 'structuredFailureSurvivesReload', 'retryHint', 'retryControlShown',
  'orchestratorDownShown', 'orchestratorDownNotSpinning',
  'statusOutageShown', 'statusOutageNotCompleted', 'statusOutageRecovered',
  'navigatedDuringPending', 'cancelStoppedJob', 'cancelSurvivesReload',
  'ocrStageShown', 'ocrTaskStructured', 'limitedProgressHonest',
  'lifecycleEventsShown', 'lifecycleNotFakeAgentStep', 'lifecycleHonestLimited',
  'workflowStepsShown', 'workflowNotControlPlane', 'workflowNotLimited',
  'workflowToolRan', 'workflowPendingToolHidden', 'workflowNoInventedPercent',
  'workflowNoPrivateBlob', 'workflowApprovalShown', 'workflowRetryShown',
  'idleOllamaInstalled', 'nemotronNotServing', 'idleOllamaNotBroken', 'nemotronNotResident',
  'heavyFallbackDisclosed',
  'agentTaskShown', 'agentWaitingOnCapacity', 'concurrentJobsRecovered', 'workerRecoveryReload',
  'cancelRaceCompletionWins', 'cancelRaceNotDeclaredStopped',
  'planReviewIncomplete', 'planReviewNoObsoleteCap', 'planReviewDrawingSet', 'planReviewSheetGroups', 'findingNavigation', 'humanSignoff',
  'reviewQueueShowsSignedOff', 'reviewQueueReopensConversation',
  'sessionCitation', 'curatedCitation', 'noFabricatedCitationLinks', 'searchAcrossWork',
  'expiredResultHonest', 'activeJobAfterReload',
  'invalidTypeRefused', 'submitOutageShown', 'submitRecoveredAfterOutage',
  'largeUploadStarted', 'largeUploadInterrupted', 'largeUploadResumedAfterReload',
  'sessionExpirationReturnsToLogin', 'recoveryNoEmailClaim', 'loggedOut', 'loggedOutCannotSeeWork', 'benDoesNotSeeAnn',
]) {
  assert.equal(out[key], true, key)
}
console.log('INTEGRATION browser-to-BFF: ok')
