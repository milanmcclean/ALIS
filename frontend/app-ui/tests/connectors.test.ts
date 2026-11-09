// Connector config the UI will send and show. Run with: node --test tests/*.test.ts
import assert from 'node:assert/strict'
import { test } from 'node:test'
import {
  configForSave, connectorStateLabel, droppedSecretKeys, isAllowedConnectorUrl, looksLikeSecretKey,
  normalizeConnectors, publicConnectorConfig, publicStatusDetail,
} from '../src/lib/connectors.ts'

test('ordinary config keeps url, workstation, and scopes', () => {
  const pub = publicConnectorConfig({
    url: 'http://ann-pc:9000',
    workstation: 'Ann PC',
    scopes: ['read', 'markup'],
    token: 'should-not-appear',
  })
  assert.deepEqual(pub, { url: 'http://ann-pc:9000', workstation: 'Ann PC', scopes: ['read', 'markup'] })
})

test('scopes may arrive as a comma-separated string', () => {
  assert.deepEqual(publicConnectorConfig({ scopes: ' read, markup , ' }).scopes, ['read', 'markup'])
})

test('secret-looking keys are recognized and dropped from what the UI shows', () => {
  for (const k of ['token', 'password', 'api_key', 'api-key', 'authorization', 'secret', 'bearer', 'credential']) {
    assert.ok(looksLikeSecretKey(k), k)
  }
  assert.ok(!looksLikeSecretKey('url'))
  assert.ok(!looksLikeSecretKey('workstation'))
  const dropped = droppedSecretKeys({ url: 'http://x', token: 'abc', password: 'x', extra: 1 })
  assert.deepEqual(dropped.sort(), ['extra', 'password', 'token'])
})

test('save payload never includes secret fields even if the form is later extended', () => {
  const saved = configForSave({ url: 'https://desk:9000/mcp', workstation: 'desk', scopes: 'read' })
  assert.deepEqual(saved, { url: 'https://desk:9000/mcp', workstation: 'desk', scopes: ['read'] })
  assert.ok(!('token' in saved) && !('password' in saved))
})

test('only http(s) workstation addresses are accepted', () => {
  assert.ok(isAllowedConnectorUrl('http://ann-pc:9000'))
  assert.ok(isAllowedConnectorUrl('https://desk.local/mcp'))
  assert.ok(!isAllowedConnectorUrl('javascript:alert(1)'))
  assert.ok(!isAllowedConnectorUrl('file:///etc/passwd'))
  assert.ok(!isAllowedConnectorUrl('not a url'))
  assert.ok(!isAllowedConnectorUrl(''))
})

test('literal loopback, credentials, and fragments are refused, matching the BFF', () => {
  assert.ok(!isAllowedConnectorUrl('http://127.0.0.1:9000'))
  assert.ok(!isAllowedConnectorUrl('http://localhost:9000'))
  assert.ok(!isAllowedConnectorUrl('http://[::1]:9000'))
  assert.ok(!isAllowedConnectorUrl('http://169.254.1.1:9000'))
  assert.ok(!isAllowedConnectorUrl('http://user:pass@ann-pc:9000'))
  assert.ok(!isAllowedConnectorUrl('http://ann-pc:9000/mcp#frag'))
})

test('enabled records are Recorded unless the backend reports live evidence', () => {
  assert.equal(connectorStateLabel({ enabled: true }), 'Recorded')
  assert.equal(connectorStateLabel({ enabled: true, status: 'recorded' }), 'Recorded')
  assert.equal(connectorStateLabel({ enabled: true, status: 'online' }), 'Recorded', 'unknown status is not Connected')
})

test('disabled records are Disabled even if a live status is also present', () => {
  assert.equal(connectorStateLabel({ enabled: false }), 'Disabled')
  assert.equal(connectorStateLabel({ enabled: false, status: 'session' }), 'Disabled')
})

test('Connected and Unreachable require an explicit backend status on an enabled record', () => {
  assert.equal(connectorStateLabel({ enabled: true, status: 'session' }), 'Connected')
  assert.equal(connectorStateLabel({ enabled: true, status: 'unreachable' }), 'Unreachable')
})

test('lifecycle statuses are shown only when the backend reports them', () => {
  assert.equal(connectorStateLabel({ enabled: true, status: 'pending_approval' }), 'Pending approval')
  assert.equal(connectorStateLabel({ enabled: true, status: 'auth_required' }), 'Authentication required')
  assert.equal(connectorStateLabel({ enabled: true, status: 'authenticated' }), 'Authenticated')
  assert.equal(connectorStateLabel({ enabled: true, status: 'disconnected' }), 'Disconnected')
  assert.equal(connectorStateLabel({ enabled: true, status: 'credential_expired' }), 'Credential expired')
  assert.equal(connectorStateLabel({ enabled: true, status: 'unsupported' }), 'Unsupported')
  assert.equal(connectorStateLabel({ enabled: true, status: 'configured' }), 'Recorded', 'configured is not Connected')
})

test('a row that cannot be unsealed is Unreadable, not Unreachable', () => {
  assert.equal(connectorStateLabel({ enabled: true, readable: false }), 'Unreadable')
  assert.equal(connectorStateLabel({ enabled: true, status: 'unreadable' }), 'Unreadable')
})

test('an unreadable stub is shown without config, workstation, scopes, or leftover secret keys', () => {
  const [view] = normalizeConnectors([{
    id: 'conn-sealed', type_id: 'revit', name: 'Sealed', enabled: true,
    config: null, workstation: 'should-not-appear', scopes: ['read'],
    token: 'leak', status: 'recorded',
  }])
  assert.equal(view.status, 'unreadable')
  assert.equal(view.readable, false)
  assert.deepEqual(view.config, {})
  assert.equal(JSON.stringify(view).includes('leak'), false)
  assert.equal(JSON.stringify(view).includes('should-not-appear'), false)
})

test('unreadable stub: status unreadable, config null, public status_detail kept', () => {
  const [view] = normalizeConnectors([{
    id: 'conn-sealed', type_id: 'revit', name: 'Sealed', enabled: true,
    disabled_by: null, created_at: 0,
    config: null, workstation: null, scopes: [],
    status: 'unreadable',
    status_detail: 'configuration could not be decrypted; remove and recreate it',
    last_seen_at: null,
  }])
  assert.equal(view.status, 'unreadable')
  assert.equal(view.readable, false)
  assert.deepEqual(view.config, {})
  assert.equal(view.status_detail, 'configuration could not be decrypted; remove and recreate it')
  assert.equal(JSON.stringify(view).includes('v1:'), false)
})

test('ciphertext in config or status_detail is never copied onto the view', () => {
  const [view] = normalizeConnectors([{
    id: 'conn-blob', type_id: 'revit', name: 'Blob', enabled: true,
    config: 'v1:AAAAAAAAAAAAAAAA',
    status: 'recorded',
    status_detail: 'v1:secret-blob',
  }])
  assert.equal(view.status, 'unreadable')
  assert.equal(view.readable, false)
  assert.deepEqual(view.config, {})
  assert.equal(view.status_detail, undefined)
  const dumped = JSON.stringify(view)
  assert.equal(dumped.includes('v1:'), false)
  assert.equal(dumped.includes('secret-blob'), false)
  assert.equal(publicStatusDetail('configuration is invalid; remove and recreate it'), 'configuration is invalid; remove and recreate it')
  assert.equal(publicStatusDetail('v1:abc'), undefined)
})

test('null or incomplete list entries from encrypted storage are dropped, not rendered', () => {
  const views = normalizeConnectors([
    null,
    { id: 'conn-1', type_id: 'revit', name: 'Mine', enabled: true, config: { url: 'http://ann-pc:9000', workstation: 'Ann PC' } },
    { id: 'conn-2', type_id: 'revit', name: 'Broken', enabled: true, config: null },
    { not_a_connector: true },
  ])
  assert.equal(views.length, 2)
  assert.equal(views[0].status, 'recorded')
  assert.equal(views[0].config.workstation, 'Ann PC')
  assert.equal(views[1].readable, false)
  assert.equal(views[1].status, 'unreadable')
})

test('first-class workstation and scopes win over config, matching the agreed contract', () => {
  const [view] = normalizeConnectors([{
    id: 'conn-1', type_id: 'mcp', name: 'Desk', enabled: true,
    workstation: 'Front desk', scopes: ['read'],
    config: { url: 'http://desk:9000', workstation: 'old', scopes: ['write'] },
  }])
  assert.equal(view.config.workstation, 'Front desk')
  assert.deepEqual(view.config.scopes, ['read'])
  assert.equal(view.config.url, 'http://desk:9000')
})
