import assert from 'node:assert/strict'
import { test } from 'node:test'
import {
  assistantDisplayContent, cancelFeedback, failureRetryHint, fetchJobResult, isGenericJobFailure,
  isStatusOutage, isTransientResultUnavailable, parseJobFailure, parseTaskProgress, pendingJobNote, publicFailureText,
} from '../src/lib/jobs.ts'

class FakeApiError extends Error {
  status: number
  constructor(status: number, message: string) {
    super(message)
    this.status = status
  }
}

const ADMISSION = {
  job_id: 'job-1',
  status: 'failed',
  requires_human_review: false,
  provenance_summary: null,
  result: {
    output: null,
    detail: null,
    log: ['running', "error: AdmissionTimeout('shared model capacity is busy')"],
  },
}

test('failed envelope yields the admission string, not Job failed.', () => {
  assert.equal(isGenericJobFailure('Job failed.'), true)
  assert.equal(publicFailureText(ADMISSION), 'shared model capacity is busy')
  assert.equal(assistantDisplayContent({
    content: 'Job failed.',
    meta: { status: 'failed', raw: ADMISSION },
  }), 'shared model capacity is busy')
})

test('ModelUnavailable provenance is used when detail is empty', () => {
  const env = {
    status: 'failed',
    provenance_summary: "qwen needs about 40 GB, and this node doesn't have that free right now.",
    result: { output: null, detail: null, log: ["error: qwen needs about 40 GB, and this node doesn't have that free right now."] },
  }
  assert.equal(publicFailureText(env), "qwen needs about 40 GB, and this node doesn't have that free right now.")
})

test('stack traces and secret-looking log lines stay off the page', () => {
  assert.equal(publicFailureText({
    result: { log: ['error: Traceback (most recent call last):', 'File "app.py", line 12'] },
  }), undefined)
  assert.equal(publicFailureText({
    result: { detail: 'v1:AAAAAAAAAAAAAAAA' },
  }), undefined)
})

test('a successful answer is left alone', () => {
  assert.equal(assistantDisplayContent({ content: '2 possible issue(s) on 3 sheet(s).', meta: { status: 'needs_review' } }), '2 possible issue(s) on 3 sheet(s).')
})

test('structured failure message and retryable hint win over log parsing', () => {
  const failure = {
    category: 'temporary_resource_contention',
    code: 'model_capacity_busy',
    message: 'The shared model capacity is busy. Try again shortly.',
    retryable: true,
  }
  const env = { status: 'failed', failure, result: { output: null, detail: null, log: ["error: AdmissionTimeout('busy')"] } }
  assert.deepEqual(parseJobFailure(failure), { ...failure, retryable: true })
  assert.equal(assistantDisplayContent({ content: 'Job failed.', meta: { status: 'failed', failure, raw: env } }), failure.message)
  assert.equal(failureRetryHint({ meta: { failure } }), 'You can try this again.')
  assert.equal(failureRetryHint({ meta: { failure: { ...failure, retryable: false, category: 'request_rejected', code: 'request_rejected' } } }), null)
})

test('every structured failure category yields public copy without a traceback', () => {
  const cases = [
    ['temporary_resource_contention', 'model_capacity_busy', 'The shared model capacity is busy. Try again shortly.', true],
    ['model_unavailable', 'model_unavailable', 'That model is not available on this node.', false],
    ['request_rejected', 'request_rejected', 'This request was not accepted.', false],
    ['job_timed_out', 'job_timed_out', 'The job ran out of time.', true],
    ['dependency_unavailable', 'dependency_unavailable', 'A required service is not available.', true],
    ['job_cancelled', 'job_cancelled', 'The job was cancelled before it finished.', false],
    ['internal_execution_failure', 'internal_failure', 'The job could not be completed.', false],
    ['result_expired_or_unavailable', 'result_expired', 'The result is no longer available.', true],
  ] as const
  for (const [category, code, message, retryable] of cases) {
    const failure = { category, code, message, retryable }
    assert.equal(assistantDisplayContent({ content: 'Job failed.', meta: { status: 'failed', failure } }), message)
    assert.equal(failureRetryHint({ meta: { failure } }), retryable && category !== 'job_cancelled' ? 'You can try this again.' : null)
  }
  assert.equal(publicFailureText({ result: { detail: 'Traceback (most recent call last):' } }), undefined)
})

test('pending copy uses stage and never treats cancel-requested as finished', () => {
  assert.equal(pendingJobNote({ status: 'queued' }), 'Waiting its turn')
  assert.equal(pendingJobNote({ status: 'running', progress: { stage: 'admission' } }), 'Waiting for model capacity')
  assert.match(pendingJobNote({ status: 'running', cancel_requested: true, progress: { note: 'Calling the model' } }), /may still finish/)
  const task = parseTaskProgress({
    goal: 'Review the set',
    planning: 'Read sheets, then compare',
    documents: ['a.pdf'],
    steps: [{ label: 'Extract', state: 'done' }, { label: 'Compare', state: 'failed' }],
    tools: ['plan_review'],
    human_input: 'Confirm the riser count',
    uncertain: true,
  })
  assert.equal(task?.goal, 'Review the set')
  assert.equal(task?.planning, 'Read sheets, then compare')
  assert.equal(task?.humanInput, 'Confirm the riser count')
  assert.equal(task?.steps[1]?.state, 'failed')
  const withModel = parseTaskProgress({
    goal: 'Review the set',
    model: 'qwen3:30b-a3b-instruct-2507-q8_0',
    dependencies: ['extract-sheets', 'index'],
  })
  assert.equal(withModel?.model, 'qwen3:30b-a3b-instruct-2507-q8_0')
  assert.deepEqual(withModel?.dependencies, ['extract-sheets', 'index'])
  assert.equal(withModel?.limited, undefined)
  assert.equal(parseTaskProgress({ status: 'running' }), null)
  const limited = parseTaskProgress({ stage: 'running', note: 'Calling the model' })
  assert.equal(limited?.limited, true)
  assert.equal(limited?.waiting, 'Calling the model')
  assert.equal(limited?.steps.length, 0)
  assert.equal(limited?.events.length, 0)
  assert.equal(parseTaskProgress(limited)?.limited, true)
})

test('lifecycle events are stages, not a fake agent plan', () => {
  const lifecycle = parseTaskProgress({
    stage: 'executing',
    note: 'Running knowledge_qa.',
    events: [
      { stage: 'routing', note: 'Selecting the task and model.' },
      { stage: 'executing', note: 'Running knowledge_qa.' },
    ],
    steps: [{ label: 'job', state: 'executing' }],
  })
  assert.equal(lifecycle?.limited, true)
  assert.equal(lifecycle?.steps.length, 0)
  assert.equal(lifecycle?.events.length, 2)
  assert.equal(lifecycle?.events[0]?.note, 'Selecting the task and model.')
  assert.equal(lifecycle?.waiting, 'Running knowledge_qa.')
  assert.equal(parseTaskProgress({
    stage: 'routing',
    note: 'Selecting the task and model.',
    steps: [{ label: 'job', state: 'routing' }],
  })?.limited, true)
  const fromEnvelope = parseTaskProgress({
    status: 'running',
    progress: {
      stage: 'persisting',
      note: 'Saving the result and provenance.',
      events: [
        { stage: 'routing', note: 'Selecting the task and model.' },
        { stage: 'executing', note: 'Running knowledge_qa.' },
        { stage: 'persisting', note: 'Saving the result and provenance.' },
      ],
      steps: [{ label: 'job', state: 'persisting' }],
    },
  })
  assert.equal(fromEnvelope?.limited, true)
  assert.equal(fromEnvelope?.events.length, 3)
  assert.equal(fromEnvelope?.waiting, 'Saving the result and provenance.')
})

test('cancel acknowledgements stay truthful', () => {
  assert.match(cancelFeedback({ state: 'stopped', failure: { category: 'job_cancelled', code: 'job_cancelled', message: 'The queued job was cancelled before execution.', retryable: false } }), /cancelled before execution/)
  assert.match(cancelFeedback({ state: 'requested', interruptible: false, message: 'Cancellation was requested. The current operation cannot be interrupted safely; completion may win.' }), /may still finish|cannot be interrupted/)
  assert.equal(cancelFeedback({ state: 'completed' }), 'The job already finished.')
})

test('status 502/503/0 is an orchestrator outage, not a finished job', () => {
  assert.equal(isStatusOutage(new FakeApiError(502, 'The orchestrator is unavailable.')), true)
  assert.equal(isStatusOutage(new FakeApiError(503, 'The orchestrator is unavailable.')), true)
  assert.equal(isStatusOutage(new FakeApiError(0, 'Failed to fetch')), true)
  assert.equal(isStatusOutage(new FakeApiError(401, 'invalid or expired session')), false)
  assert.equal(isStatusOutage(new FakeApiError(409, 'that job ID is already in use')), false)
})

test('a missing completed artifact is retried, not treated as a refusal', async () => {
  const unavailable = new FakeApiError(503, 'The job completed, but its result is temporarily unavailable. Retry or rerun it.')
  assert.equal(isTransientResultUnavailable(unavailable), true)
  assert.equal(isTransientResultUnavailable(new FakeApiError(503, 'shared model capacity is busy')), false)
  let tries = 0
  const got = await fetchJobResult(async () => {
    tries += 1
    if (tries < 3) throw unavailable
    return { status: 'completed' }
  }, 'job-1', async () => {})
  assert.equal(tries, 3)
  assert.equal(got.status, 'completed')
})
