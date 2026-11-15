// The console's calls. They live in this bundle, so the main UI's code names none of these routes.
import type { AccountRequest, AccountRequestCounts, AccountRequestQuery, AdminAiProviders, AdminConnector, AdminConnectorType, AdminHealth, AdminUser, AuditArchive, AuditEntry, AuditFilters, AuditPage, ModelPolicy, NodeService, RejectedCandidates, RosterEntry, SystemState, UserActivity } from './types'

let getToken: () => string | null = () => null

export function setTokenSource(source: () => string | null) {
  getToken = source
}

export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message)
  }
}

async function req<T>(method: string, path: string, body?: unknown): Promise<T> {
  const headers: Record<string, string> = { 'Content-Type': 'application/json' }
  const token = getToken()
  if (token) headers['Authorization'] = `Bearer ${token}`
  const res = await fetch(`/api${path}`, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) })
  if (!res.ok) {
    let detail = res.statusText
    try {
      detail = (await res.json()).detail ?? detail
    } catch {
      /* ignore */
    }
    throw new ApiError(res.status, String(detail))
  }
  return res.json() as Promise<T>
}

function query(params: Record<string, string | number | undefined>) {
  const q = Object.entries(params).filter(([, v]) => v !== undefined && v !== '')
    .map(([k, v]) => `${k}=${encodeURIComponent(String(v))}`).join('&')
  return q ? `?${q}` : ''
}

async function download(path: string, fallback: string) {
  const token = getToken()
  const res = await fetch(`/api${path}`, { headers: token ? { Authorization: `Bearer ${token}` } : {} })
  if (!res.ok) throw new ApiError(res.status, res.statusText)
  const match = /filename="?([^"]+)"?/.exec(res.headers.get('content-disposition') ?? '')
  const url = URL.createObjectURL(await res.blob())
  const link = document.createElement('a')
  link.href = url
  link.download = match?.[1] ?? fallback
  document.body.appendChild(link)
  link.click()
  link.remove()
  URL.revokeObjectURL(url)
}

const user = (id: string) => `/admin/users/${encodeURIComponent(id)}`

export const api = {
  users: () => req<{ users: AdminUser[] }>('GET', '/admin/users'),
  createUser: (body: { username: string; password: string; email?: string; display_name?: string }) =>
    req<{ ok: boolean }>('POST', '/admin/users', body),
  editUser: (id: string, body: { username?: string; email?: string; display_name?: string }) =>
    req<{ ok: boolean; user: AdminUser }>('PATCH', user(id), body),
  deleteUser: (id: string) => req<{ ok: boolean }>('DELETE', user(id)),
  unlock: (id: string) => req<{ ok: boolean }>('POST', `${user(id)}/unlock`),
  signOut: (id: string) => req<{ ok: boolean; sessions_ended: number }>('POST', `${user(id)}/sign-out`),
  activity: (id: string, before?: number) => req<UserActivity>('GET', `${user(id)}/activity${query({ limit: 25, before })}`),
  accountRequests: (filters: AccountRequestQuery = {}) =>
    req<{ requests: AccountRequest[]; counts?: AccountRequestCounts }>('GET', `/admin/account-requests${query({ ...filters })}`),
  archiveAccountRequest: (id: string) =>
    req<{ ok: boolean; request: AccountRequest }>('POST', `/admin/account-requests/${encodeURIComponent(id)}/archive`),
  unarchiveAccountRequest: (id: string) =>
    req<{ ok: boolean; request: AccountRequest }>('POST', `/admin/account-requests/${encodeURIComponent(id)}/unarchive`),
  rejectedCandidates: (id: string) =>
    req<RejectedCandidates>('GET', `/admin/review/rejected-candidates${query(id.startsWith('msg-') ? { message_id: id } : { job_id: id })}`),
  aiProviders: () => req<AdminAiProviders>('GET', '/admin/ai-providers'),
  resolveAccountRequest: (id: string, state: 'approved' | 'rejected', note?: string) =>
    req<{ ok: boolean; request: AccountRequest }>('POST', `/admin/account-requests/${encodeURIComponent(id)}/resolve`, { state, note }),
  roster: () => req<{ roster: RosterEntry[] }>('GET', '/admin/roster'),
  rosterAdd: (email: string, display_name?: string) =>
    req<{ ok: boolean; added: number; roster: RosterEntry[] }>('POST', '/admin/roster', { email, display_name }),
  rosterRemove: (email: string) =>
    req<{ ok: boolean; roster: RosterEntry[] }>('POST', '/admin/roster/remove', { email }),
  setDisabled: (identifier: string, disabled: boolean) =>
    req<{ ok: boolean; user: AdminUser }>('POST', '/admin/users/disable', { identifier, disabled }),
  reset: (identifier: string, new_password: string) =>
    req<{ ok: boolean; sessions_revoked: boolean }>('POST', '/auth/admin/reset', { identifier, new_password }),
  health: () => req<AdminHealth>('GET', '/admin/ops/health'),
  audit: (filters: AuditFilters, before?: number, limit = 50) =>
    req<AuditPage>('GET', `/admin/audit${query({ limit, before, ...filters })}`),
  exportAudit: (format: 'csv' | 'jsonl', filters: AuditFilters) =>
    download(`/admin/audit/export${query({ format, ...filters })}`, `audit.${format}`),
  clearAudit: (confirm: string) => req<{ ok: boolean; archive: string; sha256: string; entries: number }>('POST', '/admin/audit/clear', { confirm }),
  archives: () => req<{ archives: AuditArchive[] }>('GET', '/admin/audit/archives'),
  downloadArchive: (name: string) => download(`/admin/audit/archives/${encodeURIComponent(name)}`, name),
  models: () => req<ModelPolicy>('GET', '/admin/models'),
  setModels: (body: { default: string; allowed: string[] }) => req<{ ok: boolean }>('PUT', '/admin/models', body),
  loadModel: (name: string) =>
    req<{ ok: boolean; name: string; resident: boolean; status: string; detail: string }>('POST', '/admin/models/load', { name }),
  unloadModel: (name: string) =>
    req<{ ok: boolean; name: string; resident: boolean; status: string; detail: string }>('POST', '/admin/models/unload', { name }),
  errors: () => req<{ errors: AuditEntry[] }>('GET', '/admin/ops/errors'),
  lockouts: () => req<{ lockouts: { scope: string; who: string; failures: number; wait: number }[] }>('GET', '/admin/ops/lockouts'),
  clearLockouts: () => req<{ ok: boolean }>('POST', '/admin/ops/lockouts/clear'),
  state: () => req<{ state: SystemState; restartable: string[]; node: NodeService[] }>('GET', '/admin/debug/state'),
  logs: (service: string, lines = 100) =>
    req<{ service: string; unit: string; lines: string[]; note?: string }>(
      'GET', `/admin/debug/logs?service=${encodeURIComponent(service)}&lines=${lines}`),
  restart: (service: string) =>
    req<{ service: string; unit: string; ok: boolean; detail: string }>('POST', '/admin/debug/restart', { service }),
  connectors: () => req<{ connectors: AdminConnector[]; types: AdminConnectorType[] }>('GET', '/admin/connectors'),
  setConnectorEnabled: (id: string, enabled: boolean) =>
    req<{ ok: boolean }>('POST', `/admin/connectors/${encodeURIComponent(id)}/enabled`, { enabled }),
  setConnectorTypeApproved: (typeId: string, enabled: boolean) =>
    req<{ ok: boolean }>('POST', `/admin/connector-types/${encodeURIComponent(typeId)}/approved`, { enabled }),
}
