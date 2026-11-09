import assert from 'node:assert/strict'
import { test } from 'node:test'
import { registerErrorMessage, signInErrorMessage } from '../src/lib/auth.ts'

test('a wrong password and an unknown name fail with the same sign-in copy', () => {
  const wrong = signInErrorMessage(new Error('invalid credentials'))
  const unknown = signInErrorMessage(new Error('no such user'))
  assert.equal(wrong, 'Those credentials were not recognised.')
  assert.equal(unknown, wrong)
})

test('lockout copy from the server is shown, because it is not an existence leak', () => {
  assert.match(signInErrorMessage(new Error('Too many attempts. Try again in 15 minutes.')), /attempts/i)
})

test('registration still surfaces the server reason', () => {
  assert.equal(registerErrorMessage(new Error('That email is not on the roster.')), 'That email is not on the roster.')
  assert.equal(registerErrorMessage({}), 'Could not create the account.')
})
