import assert from 'node:assert/strict'
import { test } from 'node:test'
import { requestErrorMessage, sessionAwareError } from '../src/lib/request.ts'

class FakeApiError extends Error {
  status: number
  constructor(status: number, message: string) {
    super(message)
    this.status = status
  }
}

test('structured 4xx and 5xx keep the server message', () => {
  assert.equal(requestErrorMessage(new FakeApiError(409, 'that job ID is already in use')), 'that job ID is already in use')
  assert.equal(requestErrorMessage(new FakeApiError(400, 'That capability is not available.')), 'That capability is not available.')
  assert.equal(
    requestErrorMessage(new FakeApiError(503, 'shared model capacity is busy')),
    'shared model capacity is busy',
  )
  assert.equal(
    requestErrorMessage(new FakeApiError(503, "The compute node can't list its models right now.")),
    "The compute node can't list its models right now.",
  )
  assert.equal(
    requestErrorMessage(new FakeApiError(429, 'too many jobs — try again shortly')),
    'too many jobs — try again shortly',
  )
})

test('a network failure is an outage, not a busy model', () => {
  assert.equal(requestErrorMessage(new FakeApiError(0, 'Failed to fetch')), 'Could not reach the orchestrator.')
  assert.equal(requestErrorMessage(new TypeError('Failed to fetch')), 'Could not reach the orchestrator.')
})

test('a 401 on a user action is a ended session, not a missing connector', () => {
  assert.equal(sessionAwareError(new FakeApiError(401, 'invalid or expired session'), 'That connector could not be removed.'), 'Your session has ended. Sign in again.')
  assert.equal(sessionAwareError(new FakeApiError(500, 'Could not remove that connector.'), 'That connector could not be removed.'), 'Could not remove that connector.')
})
