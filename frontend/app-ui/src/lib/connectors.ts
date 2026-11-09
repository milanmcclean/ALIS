// Connector configuration the UI is allowed to send and show. Tokens, passwords, and
// similar values are stripped here so they never sit in ordinary config fields.
//
// A connector record is stored configuration, not a live MCP session. Encryption at rest
// is a BFF concern: GET returns decrypted public JSON to the owner, or a
// stub with config: null and status: "unreadable". enabled=true is never Connected.

const PUBLIC_KEYS = new Set(['url', 'workstation', 'scopes'])
const SECRET_KEY = /^(secret|token|password|passwd|pwd|api[_-]?key|authorization|auth|credential|private|bearer)/i
const REPORTED_STATUS = new Set([
  'session',
  'unreachable',
  'pending_approval',
  'auth_required',
  'authenticated',
  'disconnected',
  'credential_expired',
  'unsupported',
])

export type ConnectorStatus =
  | 'recorded'
  | 'disabled'
  | 'unreachable'
  | 'session'
  | 'unreadable'
  | 'pending_approval'
  | 'auth_required'
  | 'authenticated'
  | 'disconnected'
  | 'credential_expired'
  | 'unsupported'

export interface PublicConnectorConfig {
  url?: string
  workstation?: string
  scopes?: string[]
}

export interface ConnectorView {
  id: string
  type_id: string
  name: string
  enabled: boolean
  disabled_by?: string | null
  created_at?: number
  config: PublicConnectorConfig
  readable: boolean
  status: ConnectorStatus
  status_detail?: string
}

export function looksLikeSecretKey(key: string): boolean {
  return SECRET_KEY.test(key.trim())
}

function asString(value: unknown): string {
  return typeof value === 'string' ? value.trim() : ''
}

// Operator-facing notes only. Ciphertext, tokens, and secret-looking blobs stay off the page.
export function publicStatusDetail(value: unknown): string | undefined {
  const s = asString(value)
  if (!s) return undefined
  if (/^v1:/i.test(s) || looksLikeSecretKey(s) || /password|token|ciphertext|private[_-]?key/i.test(s)) return undefined
  return s
}

function asScopes(value: unknown): string[] {
  if (Array.isArray(value)) return value.map(asString).filter(Boolean)
  if (typeof value === 'string') return value.split(',').map((s) => s.trim()).filter(Boolean)
  return []
}

export function publicConnectorConfig(raw: Record<string, unknown> | undefined | null): PublicConnectorConfig {
  const out: PublicConnectorConfig = {}
  if (!raw || typeof raw !== 'object') return out
  const url = asString(raw.url)
  const workstation = asString(raw.workstation)
  const scopes = asScopes(raw.scopes)
  if (url) out.url = url
  if (workstation) out.workstation = workstation
  if (scopes.length) out.scopes = scopes
  return out
}

export function configForSave(input: { url: string; workstation?: string; scopes?: string }): PublicConnectorConfig {
  return publicConnectorConfig({ url: input.url, workstation: input.workstation, scopes: input.scopes })
}

function isSpecialUseLiteralHost(host: string): boolean {
  const h = host.replace(/^\[|]$/g, '').toLowerCase()
  if (h === 'localhost' || h === '0.0.0.0' || h === '::' || h === '::1') return true
  if (/^127(\.\d{1,3}){3}$/.test(h)) return true
  if (/^169\.254(\.\d{1,3}){2}$/.test(h)) return true
  if (/^22[4-9]\.|^23\d\./.test(h)) return true
  if (h.startsWith('fe80:') || h.startsWith('ff')) return true
  return false
}

export function isAllowedConnectorUrl(url: string): boolean {
  try {
    const parsed = new URL(url)
    if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') return false
    if (!parsed.hostname) return false
    if (parsed.username || parsed.password || parsed.hash) return false
    // Literal special-use addresses are refused at the record boundary.
    // Hostnames are allowed; a future request path must resolve and pin before connecting.
    if (isSpecialUseLiteralHost(parsed.hostname)) return false
    return true
  } catch {
    return false
  }
}

export function droppedSecretKeys(raw: Record<string, unknown> | undefined | null): string[] {
  if (!raw || typeof raw !== 'object') return []
  return Object.keys(raw).filter((k) => looksLikeSecretKey(k) || !PUBLIC_KEYS.has(k))
}

export function normalizeConnectors(raw: unknown): ConnectorView[] {
  if (!Array.isArray(raw)) return []
  const out: ConnectorView[] = []
  for (const row of raw) {
    const view = normalizeConnector(row)
    if (view) out.push(view)
  }
  return out
}

export function normalizeConnector(row: unknown): ConnectorView | null {
  if (!row || typeof row !== 'object') return null
  const c = row as Record<string, unknown>
  const id = asString(c.id)
  if (!id) return null
  const configRaw = c.config
  const hasObjectConfig = !!configRaw && typeof configRaw === 'object' && !Array.isArray(configRaw)
  const enabled = c.enabled === true || c.enabled === 1
  const readable = hasObjectConfig && asString(c.status) !== 'unreadable'
  if (!readable) {
    // An unreadable stub must still be removable. Never project config, workstation, or scopes:
    // those fields are absent because unseal failed, not because they are empty.
    const status_detail = publicStatusDetail(c.status_detail)
    return {
      id,
      type_id: asString(c.type_id),
      name: asString(c.name) || id,
      enabled,
      disabled_by: asString(c.disabled_by) || null,
      created_at: typeof c.created_at === 'number' ? c.created_at : undefined,
      config: {},
      readable: false,
      status: 'unreadable',
      ...(status_detail ? { status_detail } : {}),
    }
  }
  const fromConfig = publicConnectorConfig(configRaw as Record<string, unknown>)
  const workstation = asString(c.workstation) || fromConfig.workstation
  const scopes = asScopes(c.scopes).length ? asScopes(c.scopes) : fromConfig.scopes
  const config: PublicConnectorConfig = { ...fromConfig }
  if (workstation) config.workstation = workstation
  if (scopes?.length) config.scopes = scopes
  return {
    id,
    type_id: asString(c.type_id),
    name: asString(c.name) || id,
    enabled,
    disabled_by: asString(c.disabled_by) || null,
    created_at: typeof c.created_at === 'number' ? c.created_at : undefined,
    config,
    readable: true,
    status: deriveStatus({ enabled, readable: true, status: asString(c.status) }),
  }
}

export function deriveStatus(input: { enabled: boolean; readable?: boolean; status?: string | null }): ConnectorStatus {
  if (input.readable === false || input.status === 'unreadable') return 'unreadable'
  if (!input.enabled) return 'disabled'
  if (input.status && REPORTED_STATUS.has(input.status)) return input.status as ConnectorStatus
  return 'recorded'
}

const STATUS_LABEL: Record<ConnectorStatus, string> = {
  recorded: 'Recorded',
  disabled: 'Disabled',
  unreachable: 'Unreachable',
  session: 'Connected',
  unreadable: 'Unreadable',
  pending_approval: 'Pending approval',
  auth_required: 'Authentication required',
  authenticated: 'Authenticated',
  disconnected: 'Disconnected',
  credential_expired: 'Credential expired',
  unsupported: 'Unsupported',
}

export function connectorStateLabel(input: {
  enabled: boolean
  disabledBy?: string | null
  disabled_by?: string | null
  readable?: boolean
  status?: string | null
}): string {
  return STATUS_LABEL[deriveStatus(input)]
}
