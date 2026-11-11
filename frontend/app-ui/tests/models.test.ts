import assert from 'node:assert/strict'
import { test } from 'node:test'
import { engineChoiceBlocked, engineIsSelectable, engineRuntimeLabel, engineRuntimeState, engineUnavailableChoice } from '../src/lib/models.ts'

test('an idle Ollama model is installed, not broken', () => {
  const idle = { loaded: false, fits_now: true, fits_ever: true }
  assert.equal(engineRuntimeState(idle), 'available_to_serve')
  assert.equal(engineRuntimeLabel(idle), 'Installed, not loaded')
  assert.equal(engineIsSelectable(idle), true)
  assert.doesNotMatch(engineRuntimeLabel(idle), /uninstalled|broken|faulted/i)
})

test('Ollama ps residency is loaded, not merely configured', () => {
  assert.equal(engineRuntimeState({ loaded: true, fits_now: true }), 'resident')
  // The affirmative label says what is loaded now, the plain counterpart of "Installed, not loaded".
  assert.equal(engineRuntimeLabel({ loaded: true, fits_now: true }), 'Loaded')
})

test('Nemotron is not serving unless runtime evidence says so', () => {
  const cached = {
    loaded: false,
    fits_now: true,
    fits_ever: true,
    runtime_state: 'not_running',
    resident: false,
    serving: false,
  }
  assert.equal(engineRuntimeState(cached), 'configured')
  assert.equal(engineRuntimeLabel(cached), 'Configured, not serving')
  assert.equal(engineIsSelectable(cached), false)
  assert.notEqual(engineRuntimeState(cached), 'resident')
})

test('routing states stay distinct and never invent residency', () => {
  assert.equal(engineRuntimeState({ runtime_state: 'available', loaded: false }), 'available_to_serve')
  assert.equal(engineRuntimeState({ runtime_state: 'not_running', resident: false, serving: false }), 'configured')
  assert.equal(engineRuntimeState({ runtime_state: 'timeout', resident: false }), 'unreachable')
  assert.equal(engineRuntimeState({ runtime_state: 'unreachable', resident: false }), 'unreachable')
  assert.equal(engineRuntimeState({ runtime_state: 'unconfigured' }), 'unavailable')
})

test('capacity, loading, busy, faulted, and disabled stay distinct', () => {
  assert.equal(engineRuntimeState({ loaded: false, fits_now: false, fits_ever: true }), 'capacity_constrained')
  assert.equal(engineRuntimeState({ loaded: false, fits_now: true, runtime_state: 'starting' }), 'loading')
  assert.equal(engineRuntimeState({ loaded: true, runtime_state: 'busy' }), 'busy')
  assert.equal(engineRuntimeState({ loaded: false, runtime_state: 'error' }), 'faulted')
  assert.equal(engineRuntimeState({ loaded: true, disabled: true }), 'disabled')
  assert.equal(engineRuntimeState({ loaded: false, fits_ever: false }), 'unavailable')
  assert.equal(engineRuntimeLabel({ loaded: false, fits_now: false, fits_ever: true }), 'Waiting for capacity')
  assert.equal(engineRuntimeLabel({ loaded: true, disabled: true }), 'Disabled by admin')
  assert.equal(engineRuntimeState({ runtime_state: 'unsupported' }), 'unsupported')
  assert.equal(engineRuntimeState({ runtime_state: 'not_installed' }), 'not_installed')
  assert.equal(engineChoiceBlocked({ runtime_state: 'disabled' }), true)
  assert.equal(engineChoiceBlocked({ loaded: false, fits_now: false, fits_ever: true }), false)
  assert.match(engineUnavailableChoice({ name: 'qwen3:30b' }, 'capacity_constrained'), /waiting for capacity/i)
  assert.match(engineUnavailableChoice({ name: 'nemotron' }, 'configured'), /not serving/)
})
