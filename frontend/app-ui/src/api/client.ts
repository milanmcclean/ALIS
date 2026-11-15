// Typed client for the ALIS UI API (BFF). Same-origin in dev via Vite proxy
// (/api → :8250). The session token is injected on every call.

import type {
  AccountRequest, ChecklistListing, ChecklistRun, Connector, ConnectorType, Conversation, Engine, EngineRouting, JobResult, Message, Mode, PlanReviewRun, RefinementRun, ReviewItem,
  SearchResponse, UploadAck, UploadProgress, User,
} from '../types'
import { sendResumable, sendUpload, uploadUrl, usesChunks, xhrResumableTransport } from '../lib/uploads'
import type { PublicConnectorConfig } from '../lib/connectors'
import type { ComputeStatusResponse } from '../lib/status'

export const TOKEN_KEY = 'alis.token'

export function getToken(): string | null {
  return localStorage.getItem(TOKEN_KEY)
}
export function setToken(t: string | null) {
  if (t) localStorage.setItem(TOKEN_KEY, t)
  else localStorage.removeItem(TOKEN_KEY)
}

async function req<T>(method: string, path: string, body?: unknown, signal?: AbortSignal): Promise<T> {
  const headers: Record<string, string> = { 'Content-Type': 'application/json' }
  const token = getToken()
  if (token) headers['Authorization'] = `Bearer ${token}`
  const res = await fetch(`/api${path}`, {
    method,
    headers,
    body: body === undefined ? undefined : JSON.stringify(body),
    signal,
  })
  if (!res.ok) {
    let detail = res.statusText
    try {
      detail = (await res.json()).detail ?? detail
    } catch {
      /* ignore */
    }
    if (res.status === 401 && !path.startsWith('/auth/') && /invalid or expired session/i.test(String(detail))) {
      setToken(null)
      if (typeof window !== 'undefined') window.dispatchEvent(new Event('alis:session-ended'))
    }
    throw new ApiError(res.status, String(detail))
  }
  return res.json() as Promise<T>
}

export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message)
  }
}

// A source image for refinement, sent on to the compute node. Documents use uploadDocument below.
async function upload(file: File): Promise<{ filename: string; path: string }> {
  const fd = new FormData()
  fd.append('file', file)
  const headers: Record<string, string> = {}
  const token = getToken()
  if (token) headers['Authorization'] = `Bearer ${token}`
  const res = await fetch('/api/upload', { method: 'POST', headers, body: fd })
  if (!res.ok) throw new ApiError(res.status, 'upload failed')
  return res.json()
}

export const api = {
  // auth
  login: (username: string, password: string) =>
    req<{ token: string; user: User }>('POST', '/auth/login', { username, password }),
  // roster-gated self-registration (the user sets their own password)
  register: (email: string, password: string, display_name?: string) =>
    req<{ token: string; user: User }>('POST', '/auth/register', { email, password, display_name }),
  me: () => req<{ user: User }>('GET', '/auth/me'),
  logout: () => req<{ ok: boolean }>('POST', '/auth/logout'),
  recoveryRequest: (identifier: string) =>
    req<{ ok: boolean; message: string }>('POST', '/auth/recovery-request', { identifier }),
  changePassword: (current: string, new_password: string) =>
    req<{ ok: boolean; other_sessions_revoked: boolean }>('POST', '/me/password', { current, new_password }),
  accountRequests: () => req<{ requests: AccountRequest[] }>('GET', '/me/account-requests'),
  createAccountRequest: (kind: string, proposed?: string, note?: string) =>
    req<{ request: AccountRequest }>('POST', '/me/account-requests', { kind, proposed, note }),

  // meta
  modes: () => req<{ modes: Mode[] }>('GET', '/modes'),
  health: () => req<{ ui_api: string; orchestrator: Record<string, unknown> }>('GET', '/health'),
  status: () => req<ComputeStatusResponse>('GET', '/status'),
  checklists: () => req<ChecklistListing>('GET', '/checklists'),

  // conversations
  conversations: () => req<{ conversations: Conversation[] }>('GET', '/conversations'),
  conversation: (cid: string) =>
    req<{
      conversation: Conversation
      messages: Message[]
      active_uploads?: { upload_id: string; job_id: string; filename: string; size: number }[]
      active_jobs?: { job_id: string; mode: string }[]
    }>('GET', `/conversations/${cid}`),
  // Recents actions
  patchConversation: (cid: string, patch: { title?: string; starred?: boolean }) =>
    req<{ conversation: Conversation }>('PATCH', `/conversations/${cid}`, patch),
  deleteConversation: (cid: string) => req<{ deleted: string }>('DELETE', `/conversations/${cid}`),
  clearConversations: () => req<{ cleared: number }>('POST', '/conversations/clear'),
  upload,
  // A document file, streamed through to the compute node. Returns once it's safely spooled there;
  // the job id then reports per-sheet progress through jobStatus. A large file goes in chunks, and
  // continues if the same file is selected again after a reload or a dropped connection.
  uploadDocument: (
    file: File,
    conversationId: string | null | undefined,
    onProgress: (fraction: number) => void,
    onReconnecting?: (reconnecting: boolean) => void,
    // the capability the upload is started under; recorded by the server when the upload creates the conversation
    capability?: string | null,
  ) =>
    usesChunks(file.size)
      ? sendResumable<UploadAck>({
          conversationId,
          file, onProgress, onReconnecting,
          transport: xhrResumableTransport<UploadAck>({ token: getToken(), conversationId, capability }),
        })
      : sendUpload<UploadAck>({ url: uploadUrl(file.name, conversationId, capability), file, token: getToken(), onProgress }),

  settings: () => req<{ settings: Record<string, unknown> }>('GET', '/me/settings'),
  setSetting: (key: string, value: unknown) =>
    req<{ settings: Record<string, unknown> }>('PUT', `/me/settings/${encodeURIComponent(key)}`, { value }),

  // Personal connectors: the signed-in user's own records only. Config is non-secret
  // (workstation URL and labels). Secrets use /me/secrets, never these fields.
  connectors: () => req<{ connectors: Array<Connector | null>; types: ConnectorType[] }>('GET', '/me/connectors'),
  addConnector: (body: { type: string; name: string; config: PublicConnectorConfig }) =>
    req<{ connector: Connector }>('POST', '/me/connectors', body),
  // Personal external AI providers: user-owned API keys against an OpenAI-compatible endpoint.
  aiProviders: () =>
    req<{ enabled: boolean; providers: Array<{ id: string; name: string; base_url: string; kind: string; external: boolean }>; disclosure: string }>('GET', '/me/ai-providers'),
  addAiProvider: (body: { name: string; base_url: string; api_key: string; kind?: string }) =>
    req<{ provider: { id: string; name: string; base_url: string; kind: string; external: boolean };
         verification: { status: string; models?: string[]; error?: string } }>('POST', '/me/ai-providers', body),
  verifyAiProvider: (id: string) =>
    req<{ status: string; external: boolean; models?: string[]; error?: string }>('POST', `/me/ai-providers/${encodeURIComponent(id)}/verify`),
  removeAiProvider: (id: string) =>
    req<{ deleted: string }>('DELETE', `/me/ai-providers/${encodeURIComponent(id)}`),
  deleteConnector: (id: string) =>
    req<{ deleted: string }>('DELETE', `/me/connectors/${encodeURIComponent(id)}`),
  secrets: () => req<{ secrets: Array<{ name: string; created_at: number; updated_at: number }> }>('GET', '/me/secrets'),
  putSecret: (name: string, value: string) =>
    req<{ secrets: Array<{ name: string; created_at: number; updated_at: number }> }>('PUT', `/me/secrets/${encodeURIComponent(name)}`, { value }),
  deleteSecret: (name: string) =>
    req<{ secrets: Array<{ name: string; created_at: number; updated_at: number }> }>('DELETE', `/me/secrets/${encodeURIComponent(name)}`),

  // jobs
  engines: () => req<{ engines: Engine[]; selected: string | null; available: boolean; routing?: Record<string, EngineRouting> }>('GET', '/engines'),
  setEngine: (engine: string) => req<{ engine: string; seconds: number; already_loaded: boolean }>('PUT', '/me/engine', { engine }),
  jobImage: async (jobId: string) => {
    const res = await fetch(`/api/jobs/${encodeURIComponent(jobId)}/image`, {
      headers: { Authorization: `Bearer ${getToken()}` },
    })
    if (!res.ok) throw new ApiError(res.status, res.statusText)
    return res.blob()
  },
  reviewQueue: (state?: string) =>
    req<{ queue: ReviewItem[] }>('GET', `/review/queue${state ? `?state=${encodeURIComponent(state)}` : ''}`),
  reviewItem: (messageId: string) =>
    req<{ item: ReviewItem }>('GET', `/review/${encodeURIComponent(messageId)}`),
  signoff: (messageId: string, decision: 'approved' | 'rejected', artifact_hash: string, note?: string) =>
    req<{ ok: boolean; item: ReviewItem }>('POST', `/review/${encodeURIComponent(messageId)}/signoff`, { decision, artifact_hash, note }),
  annotatedPlan: async (jobId: string) => {
    const res = await fetch(`/api/jobs/${encodeURIComponent(jobId)}/annotated`, {
      headers: { Authorization: `Bearer ${getToken()}` },
    })
    if (!res.ok) throw new ApiError(res.status, res.statusText)
    return res.blob()
  },
  // A job that creates its conversation declares the capability it belongs to (always its own mode); the
  // server records it once and from then on refuses a job of another capability in that conversation (409).
  submitJob: (mode: string, instruction: string, conversation_id?: string, files?: string[], run?: ChecklistRun | RefinementRun | PlanReviewRun) =>
    req<{ job_id: string; conversation_id: string }>('POST', '/jobs', {
      mode,
      instruction,
      conversation_id,
      files,
      ...(conversation_id ? {} : { capability: mode }),
      ...run,
    }),
  jobStatus: (jobId: string) =>
    req<{
      job_id: string
      status: string
      requires_human_review: boolean
      cancel_requested?: boolean
      progress?: UploadProgress & { note?: string; stage?: string; goal?: string; documents?: string[]; steps?: unknown[]; tools?: string[]; artifacts?: string[]; waiting?: string; uncertain?: unknown; events?: unknown[] }
    }>(
      'GET',
      `/jobs/${jobId}/status`,
    ),
  jobResult: (jobId: string) => req<JobResult>('GET', `/jobs/${jobId}/result`),
  cancelJob: (jobId: string) =>
    req<{ job_id?: string; state: string; failure?: JobResult['failure']; interruptible?: boolean; message?: string }>(
      'POST',
      `/jobs/${jobId}/cancel`,
    ),

  // search across the signed-in user's work
  search: (q: string, signal?: AbortSignal) => req<SearchResponse>('GET', `/search?q=${encodeURIComponent(q)}`, undefined, signal),

  // user-initiated WEB search (confined airlock, off by default). Returns a cited
  // UNTRUSTED summary or a disabled/refused state — never organization-authoritative.
  websearch: (query: string) =>
    req<{
      enabled: boolean
      reason?: string
      error?: string
      detail?: string
      untrusted?: boolean
      summary?: string
      citations?: { url: string; title?: string | null }[]
    }>('POST', '/websearch', { query }),
}
