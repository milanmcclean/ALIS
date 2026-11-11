import assert from 'node:assert/strict'
import { test } from 'node:test'
import { COMPUTE_STATUS_TEXT, computeStatusText } from '../src/lib/status.ts'

const idle = { orchestrator: 'ok', queue: { queued: 0, running: 0 }, pending: 0 }

test('a down orchestrator reads unavailable, whatever the gate says', () => {
  assert.equal(computeStatusText({ orchestrator: 'down', queue: null, gate: null }), 'Compute node unavailable')
  assert.equal(
    computeStatusText({ orchestrator: 'down', queue: null, gate: { admitting: false, phase: 'starting', maintenance: null } }),
    'Compute node unavailable',
  )
})

test('maintenance shows the operator reason', () => {
  const text = computeStatusText({
    ...idle, gate: { admitting: false, phase: 'ready', maintenance: { reason: 'swapping the model', until: null } },
  })
  assert.equal(text, 'Compute node in maintenance · swapping the model')
})

test('starting is named while the node still refuses, and not once it admits', () => {
  assert.equal(
    computeStatusText({ ...idle, gate: { admitting: false, phase: 'starting', maintenance: null } }),
    'Compute node starting…',
  )
  assert.equal(
    computeStatusText({ ...idle, gate: { admitting: true, phase: 'open_after_timeout', maintenance: null } }),
    'Compute available',
  )
})

test('queue counts read as before, with or without a gate', () => {
  assert.equal(computeStatusText({ orchestrator: 'ok', queue: { queued: 1, running: 1 } }), 'Compute available · 2 jobs on the node')
  assert.equal(computeStatusText({ orchestrator: 'ok', queue: null, pending: 1, gate: null }), 'Compute available · 1 job on the node')
  assert.equal(computeStatusText({ orchestrator: 'degraded', queue: null, pending: 0, gate: { admitting: true, phase: 'ready', maintenance: null } }), 'Compute available')
})

test('an active alert reads degraded and names the dependency in plain words', () => {
  assert.equal(
    computeStatusText({ ...idle, alerts: { active: ['redis'], queue: { state: 'down', downForS: 42 } } }),
    'Compute node degraded · queue store unavailable',
  )
  assert.equal(computeStatusText({ ...idle, alerts: { active: ['ocr'], queue: null } }), 'Compute node degraded · ocr unavailable')
  assert.equal(computeStatusText({ ...idle, alerts: { active: [], queue: { state: 'up', downForS: null } } }), 'Compute available')
  // Maintenance and starting take precedence: the operator's word over a dependency's.
  assert.equal(
    computeStatusText({ ...idle, alerts: { active: ['redis'], queue: null }, gate: { admitting: false, phase: 'ready', maintenance: { reason: 'planned', until: null } } }),
    'Compute node in maintenance · planned',
  )
})

test('every text the line can show is one the browser test waits for', () => {
  for (const r of [
    { orchestrator: 'down', queue: null },
    { ...idle, gate: { admitting: false, phase: 'starting', maintenance: null } },
    { ...idle, gate: { admitting: false, phase: 'ready', maintenance: { reason: 'x', until: null } } },
    { ...idle, alerts: { active: ['redis'], queue: null } },
    idle,
  ]) assert.match(computeStatusText(r), COMPUTE_STATUS_TEXT)
  assert.match('Compute status unknown', COMPUTE_STATUS_TEXT)
})
