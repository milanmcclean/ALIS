// MOCKED Playwright coverage of auth, session restore, member isolation, layout,
// model unavailability, search, citations, and plan-review sign-off.
// Does not start the BFF. Live path remains verify-*.mjs once :5174 is reachable
// on the office LAN. Labeled MOCKED: this is not production verification.
import { readFileSync } from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { chromium } from 'playwright'
import assert from 'node:assert/strict'

const workflowProgress = JSON.parse(readFileSync(
  path.join(path.dirname(fileURLToPath(import.meta.url)), 'fixtures/research-workflow-progress.json'),
))
delete workflowProgress.comment

const URL = process.env.ALIS_UI_URL || 'http://127.0.0.1:4174'

function json(route, status, body) {
  return route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) })
}

function userRecord(name, extra = {}) {
  return { id: `${name}-id`, username: name, display_name: name, role: extra.role || 'member', ...extra }
}

const NOW = Math.floor(Date.now() / 1000)

const PDF = Buffer.from('%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF')

async function mockApi(page, { who, password = 'correct', token, user, engines, conversations = [], conversation, engineSwitch, jobSubmitError, jobFlow, searchError } = {}) {
  const enginePayload = engines ?? { engines: [], selected: null, available: false }
  await page.route('**/api/**', async (route) => {
    const req = route.request()
    const path = req.url().replace(/^https?:\/\/[^/]+/, '').split('?')[0]
    const method = req.method()
    const auth = req.headers().authorization || ''
    const signedIn = token && auth === `Bearer ${token}`

    if (path === '/api/auth/login' && method === 'POST') {
      const body = req.postDataJSON()
      if (body.username === who && body.password === password) return json(route, 200, { token, user })
      if (body.username === 'locked') return json(route, 429, { detail: 'Too many attempts. Try again in 15 minutes.' })
      return json(route, 401, { detail: 'invalid credentials' })
    }
    if (path === '/api/auth/me') {
      if (!signedIn) return json(route, 401, { detail: 'expired' })
      return json(route, 200, { user })
    }
    if (path === '/api/auth/logout') return json(route, 200, { ok: true })
    if (path === '/api/auth/recovery-request' && method === 'POST') {
      return json(route, 200, { ok: true, message: 'If an account exists, whoever looks after this system can help. No email is sent from here.' })
    }
    if (!signedIn) return json(route, 401, { detail: 'Not Found' })
    if (path === '/api/modes') {
      return json(route, 200, { modes: [
        { id: 'plan_review', label: 'Plan Review', application: 'plan_review', parameters: {}, blurb: 'Review a plan', input: 'file' },
        { id: 'knowledge_qa', label: 'Grounded Q&A', application: 'knowledge_qa', parameters: {}, blurb: 'Ask the corpus', input: 'text' },
        { id: 'research', label: 'Research', application: 'research', parameters: {}, blurb: 'Compare past work in the archive. Web search is not enabled here.', input: 'text' },
      ] })
    }
    if (path === '/api/conversations') return json(route, 200, { conversations })
    if (jobFlow && path === `/api/conversations/${jobFlow.conversation_id}`) {
      return json(route, 200, jobFlow.conversation)
    }
    if (path === '/api/conversations/conv-1') {
      return json(route, 200, {
        conversation: conversation || conversations[0],
        messages: [{
          id: 'msg-1', conversation_id: 'conv-1', role: 'assistant',
          content: '2 possible issue(s) on 40 sheet(s). Each is marked on the annotated plan; check each one.',
          meta: {
            requires_human_review: true,
            review_job: 'job-1',
            citations: [
              { scope: 'session', filename: 'plan.pdf', sheet: 'A1' },
              { scope: 'curated', filename: 'spec.pdf' },
            ],
            raw: { result: { output: {
              files: ['plan.pdf'],
              sheets_reviewed: 40,
              findings: [
                { finding_id: 'F1', file: 'plan.pdf', page: 1, sheet: 'A1', placed: true, issue: 'Riser count may not add up.' },
                { finding_id: 'F2', file: 'plan.pdf', page: 3, sheet: 'A3', placed: false, issue: 'Scanned stair note should be checked.' },
              ],
              limits: [
                "Only the first 40 sheets were reviewed; 12 more weren't.",
                '2 sheet(s) are scans. Rules and vision ran on their OCR text and rendered sheet; findings there are marked on the sheet but not at a precise spot.',
                'Nothing here was checked against building codes.',
              ],
            } } },
          },
          created_at: NOW,
        }],
      })
    }
    if (path === '/api/me/account-requests' && method === 'GET') return json(route, 200, { requests: [] })
    if (path === '/api/me/account-requests' && method === 'POST') {
      const body = req.postDataJSON()
      return json(route, 200, { request: {
        id: 'req-1', kind: body.kind, state: 'pending', proposed: body.proposed || '',
        requester_note: body.note || '', admin_note: '', resolved_by: '',
        created_at: NOW, resolved_at: null, expires_at: NOW + 1000,
      } })
    }
    if (path === '/api/me/password' && method === 'POST') return json(route, 200, { ok: true, other_sessions_revoked: true })
    if (path === '/api/me/settings') return json(route, 200, { settings: {} })
    if (path.startsWith('/api/me/settings/')) return json(route, 200, { settings: { sidebar_collapsed: true } })
    if (path === '/api/engines') return json(route, 200, enginePayload)
    if (path === '/api/me/engine' && method === 'PUT') {
      if (engineSwitch?.error) return json(route, engineSwitch.status || 503, { detail: engineSwitch.error })
      return json(route, 200, { engine: 'local:qwen', seconds: 12, already_loaded: false })
    }
    if (path === '/api/jobs' && method === 'POST') {
      if (jobSubmitError) return json(route, jobSubmitError.status || 503, { detail: jobSubmitError.detail })
      if (jobFlow) return json(route, 200, { job_id: jobFlow.job_id, conversation_id: jobFlow.conversation_id })
      return json(route, 200, { job_id: 'job-new', conversation_id: 'conv-new' })
    }
    if (jobFlow && path === `/api/jobs/${jobFlow.job_id}/status`) {
      return json(route, 200, {
        job_id: jobFlow.job_id,
        status: jobFlow.status,
        requires_human_review: false,
        ...(jobFlow.progress ? { progress: jobFlow.progress } : {}),
      })
    }
    if (jobFlow && path === `/api/jobs/${jobFlow.job_id}/result`) {
      jobFlow._resultTries = (jobFlow._resultTries || 0) + 1
      if ((jobFlow.resultUnavailableTimes || 0) >= jobFlow._resultTries) {
        return json(route, 503, { detail: 'The job completed, but its result is temporarily unavailable. Retry or rerun it.' })
      }
      return json(route, 200, jobFlow.result)
    }
    if (path === '/api/status') return json(route, 200, { orchestrator: 'ok', queue: { queued: 0, running: 0 } })
    if (path === '/api/me/connectors') return json(route, 200, { connectors: [], types: [] })
    if (path === '/api/me/secrets') return json(route, 200, { secrets: [] })
    if (path === '/api/search') {
      if (searchError) return json(route, 500, { detail: 'search failed' })
      return json(route, 200, { query: 'x', groups: {
        conversations: { status: 'ok', items: [] },
        documents: { status: 'ok', items: [] },
        knowledge: { status: 'empty', items: [], note: 'The archive is not loaded.' },
        results: { status: 'ok', items: [] },
        reviews: { status: 'ok', items: [] },
      } })
    }
    if (path === '/api/review/queue') {
      return json(route, 200, { queue: conversation ? [{
        message_id: 'msg-1', conversation_id: conversation.id, conversation_title: conversation.title,
        state: 'pending', artifact_hash: 'abc', stale: false, mode: 'plan_review', decision: null,
      }] : [] })
    }
    if (path === '/api/review/msg-1') {
      return json(route, 200, { item: { message_id: 'msg-1', state: 'pending', artifact_hash: 'abc', stale: false, decision: null } })
    }
    if (path === '/api/review/msg-1/signoff' && method === 'POST') {
      const body = req.postDataJSON()
      return json(route, 200, { ok: true, item: {
        message_id: 'msg-1', state: body.decision, artifact_hash: 'abc', stale: false,
        decision: { state: body.decision, reviewer_name: user.display_name, note: body.note || null, updated_at: NOW },
      } })
    }
    if (path === '/api/jobs/job-1/annotated') {
      return route.fulfill({ status: 200, contentType: 'application/pdf', body: PDF })
    }
    if (path.startsWith('/api/admin')) return json(route, 404, { detail: 'Not Found' })
    return json(route, 404, { detail: 'Not Found' })
  })
}

const browser = await chromium.launch()
const out = {}

try {
  const loginPage = await browser.newPage({ viewport: { width: 1280, height: 900 } })
  await mockApi(loginPage, { who: 'ann', token: 'ann-token', user: userRecord('ann') })
  await loginPage.goto(URL, { waitUntil: 'networkidle' })
  await loginPage.fill('input[autocomplete="username"]', 'nobody')
  await loginPage.fill('input[type="password"]', 'wrong')
  await loginPage.click('button:has-text("Sign in")')
  await loginPage.getByText('Those credentials were not recognised.').waitFor()
  out.unknownNameCopy = await loginPage.locator('form').innerText()
  assert.doesNotMatch(out.unknownNameCopy, /no such user|doesn't exist|not found/i)

  await loginPage.fill('input[autocomplete="username"]', 'locked')
  await loginPage.fill('input[type="password"]', 'x')
  await loginPage.click('button:has-text("Sign in")')
  await loginPage.getByText(/attempts/i).waitFor()
  out.lockoutCopy = await loginPage.locator('form').innerText()
  await loginPage.getByTestId('need-help').click()
  await loginPage.fill('input[autocomplete="username"]', 'nobody@example.com')
  await loginPage.getByTestId('recovery-submit').click()
  await loginPage.getByTestId('recovery-note').waitFor()
  out.recoveryCopy = await loginPage.getByTestId('recovery-note').innerText()
  assert.match(out.recoveryCopy, /no email is sent/i)
  assert.doesNotMatch(out.recoveryCopy, /email was sent|we've sent|check your inbox/i)
  await loginPage.close()

  const resume = await browser.newPage({ viewport: { width: 1280, height: 900 } })
  await resume.addInitScript(() => localStorage.setItem('alis.token', 'ann-token'))
  await mockApi(resume, { who: 'ann', token: 'ann-token', user: userRecord('ann') })
  await resume.goto(URL, { waitUntil: 'networkidle' })
  await resume.waitForSelector('[data-testid=nav-connectors]')
  out.sessionRestored = await resume.locator('input[autocomplete="username"]').count() === 0
  out.memberHasNoConsole = await resume.locator('[title="Admin · Dev console"]').count() === 0
  out.sidebarPresent = await resume.locator('[data-testid=sidebar]').count() === 1
  const visual = await resume.evaluate(() => {
    const body = getComputedStyle(document.body)
    const sidebar = document.querySelector('[data-testid=sidebar]')
    const box = sidebar ? sidebar.getBoundingClientRect() : { left: -1 }
    return {
      bodyBg: body.backgroundColor,
      bodyColor: body.color,
      font: body.fontFamily,
      sidebarLeft: Math.round(box.left),
      overflowX: document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1,
    }
  })
  out.visualBlackGround = visual.bodyBg === 'rgb(0, 0, 0)'
  out.visualInkText = /245,\s*245,\s*245/.test(visual.bodyColor)
  out.visualSans = /Helvetica Neue|Inter|system-ui/i.test(visual.font)
  out.visualSidebarLeft = visual.sidebarLeft === 0
  out.visualNoHorizontalScroll = visual.overflowX === true
  await resume.evaluate(() => { document.documentElement.style.zoom = '1.25' })
  out.visualZoomStable = await resume.evaluate(() => (
    document.documentElement.scrollWidth <= document.documentElement.clientWidth + 2
  ))
  await resume.evaluate(() => { document.documentElement.style.zoom = '' })
  await resume.screenshot({ path: '/tmp/alis-visual-landing.png' })
  await resume.locator('[title="Collapse sidebar"]').click()
  await resume.waitForTimeout(400)
  const collapsedWidth = await resume.locator('[data-testid=sidebar]').evaluate((el) => el.getBoundingClientRect().width)
  out.sidebarCollapses = collapsedWidth <= 70
  await resume.locator('[title="Expand sidebar"]').click()
  await resume.waitForTimeout(400)
  await resume.keyboard.press('Control+k')
  await resume.waitForSelector('[data-testid=search-modal]')
  out.searchOpens = true
  await resume.getByText('The archive is not loaded.').waitFor()
  const findText = await resume.locator('[data-testid=find-your-work]').innerText()
  out.archiveEmptyHonest = /archive is not loaded/i.test(findText) && /Nothing here yet/i.test(findText)
  out.reviewsScopePresent = /Reviews/.test(findText)
  await resume.keyboard.press('Escape')
  await resume.getByTestId('nav-review').click()
  await resume.getByText('Nothing flagged right now.').waitFor()
  out.emptyReviewQueue = true
  await resume.keyboard.press('Escape')
  await resume.getByRole('button', { name: 'Research' }).click()
  await resume.getByTestId('research-web-disabled').waitFor()
  out.researchWebDisabled = /Web search is not enabled here/.test(await resume.getByTestId('research-web-disabled').innerText())
  out.modelsUnavailable = await resume.locator('[data-testid=model-unavailable]').innerText()
  assert.match(out.modelsUnavailable, /unavailable|not offered/i)
  assert.doesNotMatch(out.modelsUnavailable, /loaded and answering/i)
  out.noImageRefinementOffered = await resume.getByRole('button', { name: 'Image Refinement' }).count() === 0
  await resume.close()

  const expired = await browser.newPage({ viewport: { width: 1280, height: 900 } })
  await expired.addInitScript(() => localStorage.setItem('alis.token', 'dead'))
  await mockApi(expired, { who: 'ann', token: 'ann-token', user: userRecord('ann') })
  await expired.goto(URL, { waitUntil: 'networkidle' })
  await expired.waitForSelector('input[autocomplete="username"]')
  out.expiredSessionShowsLogin = true
  await expired.close()

  const mobile = await browser.newPage({ viewport: { width: 390, height: 844 } })
  await mobile.addInitScript(() => localStorage.setItem('alis.token', 'ann-token'))
  await mockApi(mobile, { who: 'ann', token: 'ann-token', user: userRecord('ann') })
  await mobile.goto(URL, { waitUntil: 'networkidle' })
  await mobile.waitForSelector('[data-testid=sidebar]')
  const railWidth = await mobile.locator('[data-testid=sidebar]').evaluate((el) => el.getBoundingClientRect().width)
  out.narrowStartsAsRail = railWidth <= 70
  await mobile.locator('[title="Expand sidebar"]').click()
  await mobile.waitForSelector('[data-testid=sidebar-scrim]')
  out.narrowOpensOverlay = true
  await mobile.close()

  const reviewConv = {
    id: 'conv-1', user_id: 'ann-id', title: 'Sheet set A1', mode: 'plan_review', created_at: NOW, updated_at: NOW,
  }
  const reviewPage = await browser.newPage({ viewport: { width: 1280, height: 900 } })
  await reviewPage.addInitScript(() => localStorage.setItem('alis.token', 'ann-token'))
  await mockApi(reviewPage, {
    who: 'ann', token: 'ann-token', user: userRecord('ann'),
    conversations: [reviewConv], conversation: reviewConv,
  })
  await reviewPage.goto(URL, { waitUntil: 'networkidle' })
  await reviewPage.getByRole('button', { name: 'Plan Review' }).click()
  await reviewPage.waitForSelector('[data-testid=plan-review-entry]')
  out.planReviewEntry = true
  out.planReviewCapDisclosed = /up to 40 sheets/i.test(await reviewPage.locator('[data-testid=plan-review-entry]').innerText())
  await reviewPage.getByRole('listitem', { name: 'Sheet set A1' }).click()
  await reviewPage.waitForSelector('[data-testid=review-flag]')
  out.reviewFlag = true
  await reviewPage.waitForSelector('[data-testid=plan-review-coverage]')
  const coverageText = await reviewPage.locator('[data-testid=plan-review-coverage]').innerText()
  out.coverageNotComplete = /not a complete review/i.test(coverageText)
  out.coverageSkipped = /12/.test(coverageText)
  out.preciseFinding = /precise spot/i.test(await reviewPage.locator('[data-testid=finding-F1]').innerText())
  out.sheetOnlyFinding = /not at a precise spot/i.test(await reviewPage.locator('[data-testid=finding-F2]').innerText())
  out.noCodeClaim = /building codes/i.test(coverageText)
  out.sessionCitations = await reviewPage.locator('[data-testid=citations-session]').innerText()
  out.curatedCitations = await reviewPage.locator('[data-testid=citations-curated]').innerText()
  assert.match(out.sessionCitations, /from the uploaded document/i)
  assert.match(out.sessionCitations, /plan\.pdf/)
  assert.match(out.curatedCitations, /organization records/i)
  assert.match(out.curatedCitations, /spec\.pdf/)
  out.annotatedPlanButton = await reviewPage.locator('[data-testid=annotated-plan]').innerText()
  const [download] = await Promise.all([
    reviewPage.waitForEvent('download', { timeout: 8000 }).catch(() => null),
    reviewPage.locator('[data-testid=annotated-plan]').click(),
  ])
  out.pdfSuggestedName = download ? download.suggestedFilename() : null
  out.pdfStayedAvailable = await reviewPage.getByText('This annotated plan is no longer available.').count() === 0
  await reviewPage.fill('[data-testid=review-note]', 'Checked sheet A1')
  await reviewPage.locator('[data-testid=review-approve]').click()
  await reviewPage.waitForSelector('[data-testid=review-state]')
  out.signoffPersisted = /reviewed and approved/i.test(await reviewPage.locator('[data-testid=review-flag]').innerText())
  await reviewPage.getByTestId('nav-review').click()
  await reviewPage.getByTestId('review-queue-item').waitFor()
  out.reviewQueueHasItem = /Sheet set A1/.test(await reviewPage.getByTestId('review-queue').innerText())
  await reviewPage.getByTestId('review-queue-item').click()
  await reviewPage.getByTestId('review-flag').waitFor()
  out.reviewQueueOpensConversation = true
  await reviewPage.close()

  const ben = await browser.newPage({ viewport: { width: 1280, height: 900 } })
  await ben.addInitScript(() => localStorage.setItem('alis.token', 'ben-token'))
  await mockApi(ben, { who: 'ben', token: 'ben-token', user: userRecord('ben'), conversations: [] })
  await ben.goto(URL, { waitUntil: 'networkidle' })
  await ben.waitForSelector('[data-testid=sidebar]')
  out.benDoesNotSeeAnnThread = await ben.getByText('Sheet set A1').count() === 0
  out.benEmptyRecents = /No conversations yet/.test(await ben.locator('[data-testid=sidebar]').innerText())
  await ben.close()

  const models = await browser.newPage({ viewport: { width: 1280, height: 900 } })
  await models.addInitScript(() => localStorage.setItem('alis.token', 'ann-token'))
  await mockApi(models, {
    who: 'ann', token: 'ann-token', user: userRecord('ann'),
    engines: { engines: [{
      id: 'local:qwen', name: 'qwen3:8b', kind: 'local', where: 'spark', shared: true,
      size_gb: 8, loaded: false, fits_now: true, vision: false, is_default: true,
    }], selected: 'local:other', available: true },
    engineSwitch: { error: 'shared model capacity is busy', status: 503 },
  })
  await models.goto(URL, { waitUntil: 'networkidle' })
  await models.waitForSelector('[data-testid=model-button]')
  await models.locator('[data-testid=model-button]').click()
  await models.locator('[data-testid=model-more]').click()
  await models.getByTestId('engine-qwen3:8b').click()
  await models.waitForSelector('[data-testid=model-note]')
  out.modelSwitchFailed = /shared model capacity is busy/i.test(await models.locator('[data-testid=model-note]').innerText())
  await models.close()

  const busyJob = await browser.newPage({ viewport: { width: 1280, height: 900 } })
  await busyJob.addInitScript(() => localStorage.setItem('alis.token', 'ann-token'))
  await mockApi(busyJob, {
    who: 'ann', token: 'ann-token', user: userRecord('ann'),
    jobSubmitError: { status: 503, detail: 'shared model capacity is busy' },
  })
  await busyJob.goto(URL, { waitUntil: 'networkidle' })
  await busyJob.locator('textarea').fill('What is on sheet A1?')
  await busyJob.getByRole('button', { name: 'Send' }).click()
  await busyJob.getByText('shared model capacity is busy').waitFor()
  const busyText = await busyJob.locator('main').innerText()
  out.jobBusyIsNotOutage = /shared model capacity is busy/.test(busyText) && !/Could not reach the orchestrator/.test(busyText)
  await busyJob.close()

  const capped = await browser.newPage({ viewport: { width: 1280, height: 900 } })
  await capped.addInitScript(() => localStorage.setItem('alis.token', 'ann-token'))
  await mockApi(capped, {
    who: 'ann', token: 'ann-token', user: userRecord('ann'),
    jobSubmitError: { status: 429, detail: 'too many jobs — try again shortly' },
  })
  await capped.goto(URL, { waitUntil: 'networkidle' })
  await capped.locator('textarea').fill('What is on sheet A1?')
  await capped.getByRole('button', { name: 'Send' }).click()
  await capped.getByText('too many jobs — try again shortly').waitFor()
  out.jobCapIsNotOutage = (await capped.getByText('too many jobs — try again shortly').count()) > 0
    && (await capped.getByText('Could not reach the orchestrator').count()) === 0
    && (await capped.getByText('The orchestrator is unavailable.').count()) === 0
  await capped.close()

  const research = await browser.newPage({ viewport: { width: 1280, height: 900 } })
  await research.addInitScript(() => localStorage.setItem('alis.token', 'ann-token'))
  await mockApi(research, {
    who: 'ann', token: 'ann-token', user: userRecord('ann'),
    jobFlow: {
      job_id: 'job-wf', conversation_id: 'conv-wf', status: 'running',
      progress: workflowProgress,
    },
  })
  await research.goto(URL, { waitUntil: 'networkidle' })
  await research.locator('textarea').fill('Compare the stair rise across the set')
  await research.getByRole('button', { name: 'Send' }).click()
  await research.getByTestId('task-progress-steps').waitFor({ timeout: 8000 })
  const wfText = await research.getByTestId('task-progress').innerText()
  out.workflowStepsShown = /Plan research questions/.test(wfText)
  out.workflowNotJobStep = !/job · executing/i.test(wfText)
  out.workflowToolRan = /corpus_search/.test(wfText)
  out.workflowPendingToolHidden = !/source_compare/.test(wfText)
  out.workflowNoPercent = !/%/.test(wfText) && !/47/.test(wfText)
  out.workflowApproval = /approval required: confirm the second source/.test(wfText)
  out.workflowNotLimited = (await research.getByTestId('task-progress-limited').count()) === 0
  await research.close()

  const failedAdmission = {
    job_id: 'job-fail', status: 'failed', requires_human_review: false, provenance_summary: null,
    result: { output: null, detail: null, log: ['running', "error: AdmissionTimeout('shared model capacity is busy')"] },
  }
  const failedConv = {
    id: 'conv-fail', user_id: 'ann-id', title: 'Busy job', mode: 'general_assist', created_at: NOW, updated_at: NOW,
  }
  const failedMessages = [{
    id: 'msg-fail', conversation_id: 'conv-fail', role: 'assistant', content: 'Job failed.',
    meta: { job_id: 'job-fail', status: 'failed', raw: failedAdmission }, created_at: NOW,
  }]
  const failReload = await browser.newPage({ viewport: { width: 1280, height: 900 } })
  await failReload.addInitScript(() => localStorage.setItem('alis.token', 'ann-token'))
  await mockApi(failReload, {
    who: 'ann', token: 'ann-token', user: userRecord('ann'),
    conversations: [failedConv],
    jobFlow: {
      job_id: 'job-fail', conversation_id: 'conv-fail', status: 'failed',
      result: failedAdmission,
      conversation: { conversation: failedConv, messages: failedMessages },
    },
  })
  await failReload.goto(URL, { waitUntil: 'networkidle' })
  await failReload.getByRole('listitem', { name: 'Busy job' }).click()
  await failReload.getByText('shared model capacity is busy').waitFor()
  const failReloadText = await failReload.locator('main').innerText()
  out.failedJobSurvivesReload = /shared model capacity is busy/.test(failReloadText) && !/Job failed/.test(failReloadText)
  await failReload.close()

  const okConv = { id: 'conv-ok', user_id: 'ann-id', title: 'Retry', mode: 'general_assist', created_at: NOW, updated_at: NOW }
  const missingThenOk = await browser.newPage({ viewport: { width: 1280, height: 900 } })
  await missingThenOk.addInitScript(() => localStorage.setItem('alis.token', 'ann-token'))
  await mockApi(missingThenOk, {
    who: 'ann', token: 'ann-token', user: userRecord('ann'),
    jobFlow: {
      job_id: 'job-ok', conversation_id: 'conv-ok', status: 'completed', resultUnavailableTimes: 2,
      result: { job_id: 'job-ok', status: 'completed', requires_human_review: false, provenance_summary: null, result: { output: 'The answer.', detail: null } },
      conversation: { conversation: okConv, messages: [
        { id: 'u-ok', conversation_id: 'conv-ok', role: 'user', content: 'What is on sheet A1?', meta: {}, created_at: NOW },
        { id: 'a-ok', conversation_id: 'conv-ok', role: 'assistant', content: 'The answer.', meta: { status: 'completed' }, created_at: NOW },
      ] },
    },
  })
  await missingThenOk.goto(URL, { waitUntil: 'networkidle' })
  await missingThenOk.locator('textarea').fill('What is on sheet A1?')
  await missingThenOk.getByRole('button', { name: 'Send' }).click()
  await missingThenOk.getByText('The answer.').waitFor({ timeout: 8000 })
  const retryText = await missingThenOk.locator('main').innerText()
  out.missingOutputRetries = /The answer/.test(retryText) && !/Could not reach the orchestrator/.test(retryText)
  await missingThenOk.close()

  const searchFail = await browser.newPage({ viewport: { width: 1280, height: 900 } })
  await searchFail.addInitScript(() => localStorage.setItem('alis.token', 'ann-token'))
  await mockApi(searchFail, { who: 'ann', token: 'ann-token', user: userRecord('ann'), searchError: true })
  await searchFail.goto(URL, { waitUntil: 'networkidle' })
  await searchFail.keyboard.press('Control+k')
  await searchFail.waitForSelector('[data-testid=search-error]')
  out.searchFailureIsNotSearching = /could not be completed/i.test(await searchFail.locator('[data-testid=search-error]').innerText())
  await searchFail.close()

  const admin = await browser.newPage({ viewport: { width: 1280, height: 900 } })
  await admin.route('**/console.js', (route) => route.fulfill({
    status: 200,
    contentType: 'text/javascript',
    body: `export function mount(el) {
      const b = document.createElement('button');
      b.title = 'Admin · Dev console';
      b.setAttribute('data-testid', 'admin-console-slot');
      el.appendChild(b);
    }`,
  }))
  await admin.addInitScript(() => localStorage.setItem('alis.token', 'ops-token'))
  await mockApi(admin, {
    who: 'ops', token: 'ops-token',
    user: userRecord('ops', { role: 'admin', console: '/console.js' }),
  })
  await admin.goto(URL, { waitUntil: 'networkidle' })
  await admin.waitForSelector('[data-testid=admin-console-slot]', { state: 'attached', timeout: 8000 })
  out.adminSeesConsole = await admin.locator('[title="Admin · Dev console"]').count() === 1
  await admin.close()
} finally {
  await browser.close()
}

const report = {
  unknownNameCopy: /Those credentials were not recognised/.test(out.unknownNameCopy),
  lockoutCopy: /attempts/i.test(out.lockoutCopy),
  sessionRestored: out.sessionRestored,
  expiredSessionShowsLogin: out.expiredSessionShowsLogin,
  memberHasNoConsole: out.memberHasNoConsole,
  sidebarCollapses: out.sidebarCollapses,
  narrowStartsAsRail: out.narrowStartsAsRail,
  narrowOpensOverlay: out.narrowOpensOverlay,
  searchOpens: out.searchOpens,
  archiveEmptyHonest: out.archiveEmptyHonest,
  reviewsScopePresent: out.reviewsScopePresent,
  emptyReviewQueue: out.emptyReviewQueue,
  researchWebDisabled: out.researchWebDisabled,
  modelsUnavailable: out.modelsUnavailable,
  noImageRefinementOffered: out.noImageRefinementOffered,
  planReviewEntry: out.planReviewEntry,
  planReviewCapDisclosed: out.planReviewCapDisclosed,
  coverageNotComplete: out.coverageNotComplete,
  coverageSkipped: out.coverageSkipped,
  preciseFinding: out.preciseFinding,
  sheetOnlyFinding: out.sheetOnlyFinding,
  noCodeClaim: out.noCodeClaim,
  reviewFlag: out.reviewFlag,
  sessionCitations: out.sessionCitations,
  curatedCitations: out.curatedCitations,
  annotatedPlanButton: out.annotatedPlanButton,
  pdfSuggestedName: out.pdfSuggestedName,
  pdfStayedAvailable: out.pdfStayedAvailable,
  signoffPersisted: out.signoffPersisted,
  reviewQueueHasItem: out.reviewQueueHasItem,
  reviewQueueOpensConversation: out.reviewQueueOpensConversation,
  benDoesNotSeeAnnThread: out.benDoesNotSeeAnnThread,
  benEmptyRecents: out.benEmptyRecents,
  adminSeesConsole: out.adminSeesConsole,
  modelSwitchFailed: out.modelSwitchFailed,
  jobBusyIsNotOutage: out.jobBusyIsNotOutage,
  jobCapIsNotOutage: out.jobCapIsNotOutage,
  workflowStepsShown: out.workflowStepsShown,
  workflowNotJobStep: out.workflowNotJobStep,
  workflowToolRan: out.workflowToolRan,
  workflowPendingToolHidden: out.workflowPendingToolHidden,
  workflowNoPercent: out.workflowNoPercent,
  workflowApproval: out.workflowApproval,
  workflowNotLimited: out.workflowNotLimited,
  visualBlackGround: out.visualBlackGround,
  visualInkText: out.visualInkText,
  visualSans: out.visualSans,
  visualSidebarLeft: out.visualSidebarLeft,
  visualNoHorizontalScroll: out.visualNoHorizontalScroll,
  visualZoomStable: out.visualZoomStable,
  failedJobSurvivesReload: out.failedJobSurvivesReload,
  missingOutputRetries: out.missingOutputRetries,
  searchFailureIsNotSearching: out.searchFailureIsNotSearching,
}
console.log(JSON.stringify(report, null, 2))

assert.equal(out.sessionRestored, true)
assert.equal(out.expiredSessionShowsLogin, true)
assert.equal(out.memberHasNoConsole, true)
assert.equal(out.sidebarCollapses, true)
assert.equal(out.narrowStartsAsRail, true)
assert.equal(out.narrowOpensOverlay, true)
assert.equal(out.searchOpens, true)
assert.equal(out.archiveEmptyHonest, true)
assert.equal(out.noImageRefinementOffered, true)
assert.equal(out.planReviewEntry, true)
assert.equal(out.planReviewCapDisclosed, true)
assert.equal(out.coverageNotComplete, true)
assert.equal(out.coverageSkipped, true)
assert.equal(out.preciseFinding, true)
assert.equal(out.sheetOnlyFinding, true)
assert.equal(out.noCodeClaim, true)
assert.equal(out.reviewFlag, true)
assert.equal(out.pdfStayedAvailable, true)
assert.equal(out.signoffPersisted, true)
assert.equal(out.benDoesNotSeeAnnThread, true)
assert.equal(out.benEmptyRecents, true)
assert.equal(out.adminSeesConsole, true)
assert.equal(out.modelSwitchFailed, true)
assert.equal(out.jobBusyIsNotOutage, true)
assert.equal(out.jobCapIsNotOutage, true)
assert.equal(out.workflowStepsShown, true)
assert.equal(out.workflowNotJobStep, true)
assert.equal(out.workflowToolRan, true)
assert.equal(out.workflowPendingToolHidden, true)
assert.equal(out.workflowNoPercent, true)
assert.equal(out.workflowApproval, true)
assert.equal(out.workflowNotLimited, true)
assert.equal(out.visualBlackGround, true)
assert.equal(out.visualInkText, true)
assert.equal(out.visualSans, true)
assert.equal(out.visualSidebarLeft, true)
assert.equal(out.visualNoHorizontalScroll, true)
assert.equal(out.visualZoomStable, true)
assert.equal(out.failedJobSurvivesReload, true)
assert.equal(out.missingOutputRetries, true)
assert.equal(out.searchFailureIsNotSearching, true)
assert.equal(out.reviewsScopePresent, true)
assert.equal(out.emptyReviewQueue, true)
assert.equal(out.researchWebDisabled, true)
assert.equal(out.reviewQueueHasItem, true)
assert.equal(out.reviewQueueOpensConversation, true)
assert.match(out.recoveryCopy, /no email is sent/i)
console.log('MOCKED workflows browser path: ok')
