// AUD-023 product contract: control-plane job stages are not an agent plan.
// Payloads match orchestrator.Orchestrator._publish_progress (see fixtures/).
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { test } from 'node:test'
import { fileURLToPath } from 'node:url'
import { parseTaskProgress, pendingJobNote } from '../src/lib/jobs.ts'

const fixture = JSON.parse(readFileSync(
  join(dirname(fileURLToPath(import.meta.url)), 'fixtures/orchestrator-lifecycle-progress.json'),
  'utf8',
)) as { stage: string; note: string; events: unknown[]; steps: unknown[] }

test('real orchestrator lifecycle progress is displayed without inventing tools or artifacts', () => {
  const real = {
    stage: 'complete', note: 'The job finished; review status is preserved.',
    steps: [{ label: 'job', state: 'complete' }],
    events: [{ stage: 'routing' }, { stage: 'executing' }, { stage: 'persisting' }, { stage: 'complete' }],
  }
  const view = parseTaskProgress(real)
  assert.ok(view)
  assert.equal(view.goal, undefined)
  assert.equal(view.planning, undefined)
  assert.deepEqual(view.tools, [])
  assert.deepEqual(view.artifacts, [])
  assert.equal(view.steps.length, 0)
  assert.equal(view.limited, true)
  assert.ok((view.events || []).length >= 1)
  assert.equal(pendingJobNote({ status: 'completed', progress: real }), 'The job finished; review status is preserved.')
})

test('lifecycle events stay limited and do not keep a fake job step', () => {
  const view = parseTaskProgress({
    stage: 'complete', note: 'The job finished; review status is preserved.',
    steps: [{ label: 'job', state: 'complete' }],
    events: [
      { stage: 'routing', note: 'Selecting the task and model.' },
      { stage: 'executing', note: 'Running knowledge_qa.' },
      { stage: 'persisting', note: 'Saving the result and provenance.' },
      { stage: 'complete', note: 'The job finished; review status is preserved.' },
    ],
  })
  assert.equal(view?.limited, true)
  assert.equal(view?.goal, undefined)
  assert.equal(view?.planning, undefined)
  assert.deepEqual(view?.tools, [])
  assert.deepEqual(view?.artifacts, [])
  assert.equal(view?.steps.length, 0)
  assert.equal(view?.events.length, 4)
  assert.equal(pendingJobNote({ status: 'completed', progress: { stage: 'complete' } }), 'Done')
})

test('serialized _publish_progress from the task-agent path is limited control-plane', () => {
  const view = parseTaskProgress(fixture)
  assert.ok(view)
  assert.equal(view.limited, true)
  assert.equal(view.steps.length, 0)
  assert.deepEqual(view.tools, [])
  assert.deepEqual(view.artifacts, [])
  assert.equal(view.waiting, 'Running knowledge_qa.')
  assert.ok((view.events || []).length >= 2)
})

test('plan_review stage/note payloads do not fabricate a tool timeline', () => {
  const sparse = { stage: 'reviewing', note: 'Reading sheet 3 of 12' }
  const view = parseTaskProgress(sparse)
  assert.ok(view)
  assert.equal(view.limited, true)
  assert.deepEqual(view.tools, [])
  assert.deepEqual(view.artifacts, [])
  assert.equal(view.steps.length, 0)
  assert.equal(view.waiting, 'Reading sheet 3 of 12')
  assert.equal(pendingJobNote({ status: 'running', progress: sparse }), 'Reading sheet 3 of 12')
})

test('a sparse plan-review note is limited progress, not a fabricated plan', () => {
  const sparse = { stage: 'reviewing', note: 'Reading sheet 3 of 12' }
  const view = parseTaskProgress(sparse)
  assert.equal(view?.limited, true)
  assert.equal(view?.waiting, 'Reading sheet 3 of 12')
  assert.equal(view?.steps.length, 0)
  assert.equal(pendingJobNote({ status: 'running', progress: sparse }), 'Reading sheet 3 of 12')
})

test('model and dependencies appear only when the backend published them', () => {
  const view = parseTaskProgress({ goal: 'Review the set', model: 'qwen3:30b-a3b-instruct-2507-q8_0', dependencies: ['extract-sheets'] })
  assert.equal(view?.limited, undefined)
  assert.equal(view?.model, 'qwen3:30b-a3b-instruct-2507-q8_0')
  assert.deepEqual(view?.dependencies, ['extract-sheets'])
  const lifecycle = parseTaskProgress({ stage: 'executing', note: 'Running knowledge_qa.', steps: [{ label: 'job', state: 'executing' }] })
  assert.equal(lifecycle?.model, undefined)
  assert.deepEqual(lifecycle?.dependencies, [])
})

test('a completed job without a note shows Done, not a fabricated tool plan', () => {
  const view = parseTaskProgress({
    stage: 'complete',
    steps: [{ label: 'job', state: 'complete' }],
  })
  assert.equal(view?.limited, true)
  assert.equal(view?.steps.length, 0)
  assert.equal(pendingJobNote({ status: 'completed', progress: { stage: 'complete' } }), 'Done')
})

test('serialized researcher workflow checkpoints are the plan, not control-plane job steps', () => {
  const workflowFixture = JSON.parse(readFileSync(
    join(dirname(fileURLToPath(import.meta.url)), 'fixtures/research-workflow-progress.json'),
    'utf8',
  )) as Record<string, unknown>
  const view = parseTaskProgress(workflowFixture)
  assert.ok(view)
  assert.equal(view.limited, undefined)
  assert.equal(view.steps.length, 4)
  assert.equal(view.steps[0]?.label, 'Plan research questions')
  assert.equal(view.steps[0]?.state, 'completed')
  assert.equal(view.steps[0]?.outcome, '3 research step(s) planned')
  assert.deepEqual(view.steps[1]?.dependsOn, ['Plan research questions'])
  assert.equal(view.steps[2]?.state, 'waiting_approval')
  assert.equal(view.steps[2]?.attempts, 2)
  assert.equal(view.humanInput, 'approval required: confirm the second source')
  assert.deepEqual(view.tools, ['corpus_search'])
  assert.equal(view.planning, 'What is the stair rise? · How tall is the guardrail?')
  assert.ok(view.steps.every((step) => step.label !== 'job'))
  assert.ok((view.events || []).every((event) => event.stage !== 'workflow' && event.note !== 'workflow'))
  const asText = JSON.stringify(view)
  assert.doesNotMatch(asText, /should never appear/)
  assert.doesNotMatch(asText, /a1b2c3d4e5f6/)
  assert.equal((view as { percent?: unknown }).percent, undefined)
})

test('re-parsing a workflow view keeps the published plan', () => {
  const workflowFixture = JSON.parse(readFileSync(
    join(dirname(fileURLToPath(import.meta.url)), 'fixtures/research-workflow-progress.json'),
    'utf8',
  )) as Record<string, unknown>
  const first = parseTaskProgress(workflowFixture)
  const again = parseTaskProgress(first)
  assert.equal(again?.steps.length, first?.steps.length)
  assert.equal(again?.humanInput, first?.humanInput)
  assert.deepEqual(again?.tools, first?.tools)
  assert.equal(again?.steps[2]?.attempts, 2)
  assert.deepEqual(again?.steps[1]?.dependsOn, ['Plan research questions'])
})

test('a control-plane overwrite still keeps the durable workflow plan', () => {
  const view = parseTaskProgress({
    status: 'running',
    progress: {
      stage: 'executing',
      note: 'Running researcher.',
      steps: [{ label: 'job', state: 'executing' }],
      events: [{ stage: 'workflow', workflow: 'research:j1', state: 'running' }],
      workflow: {
        id: 'research:j1',
        state: 'running',
        steps: [
          { id: 'plan', label: 'Plan research questions', depends_on: [], state: 'running', attempts: 1 },
        ],
        data: { tools: [{ name: 'corpus_search', state: 'running' }] },
      },
    },
  })
  assert.equal(view?.limited, undefined)
  assert.equal(view?.steps.length, 1)
  assert.equal(view?.steps[0]?.label, 'Plan research questions')
  assert.deepEqual(view?.tools, ['corpus_search'])
  assert.equal(view?.events.length, 0)
})

test('tools and artifacts appear only when the payload actually contains them', () => {
  const withTools = { stage: 'running', steps: [{ label: 'search', state: 'complete' }], tools: ['hybrid_search'], artifacts: ['report.pdf'], goal: 'Find the roof area' }
  const view = parseTaskProgress(withTools)
  assert.ok(view)
  assert.deepEqual(view.tools, ['hybrid_search'])
  assert.deepEqual(view.artifacts, ['report.pdf'])
  assert.equal(view.goal, 'Find the roof area')
  assert.equal(view.limited, undefined)
  assert.equal(view.steps[0]?.label, 'search')
})
