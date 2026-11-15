export interface AdminUser {
  id: string
  username: string
  email?: string | null
  display_name?: string
  role: string
  disabled: number | boolean
  created_at?: number
  last_login?: number | null
  conversations?: number
  sessions?: number
  locked?: boolean
}

export interface UserActivity {
  audit: AuditEntry[]
  next: number | null
  jobs: Record<string, number>
  uploads: number
  conversations: { id: string; title: string; mode: string; updated_at: number }[]
}

export interface AuditPage {
  audit: AuditEntry[]
  next: number | null
  total: number
  facets: { actions: string[]; families: string[]; actors: string[] }
}

export interface AuditFilters {
  action?: string
  level?: string
  user?: string
  start?: number
  end?: number
  text?: string
}

export interface AuditArchive {
  name: string
  sha256: string
  entries: number
  first_ts: number | null
  last_ts: number | null
  cleared_by: string
  cleared_at: number
  intact: boolean
}

export interface NodeService {
  key: string
  unit: string
  state: string
}

export interface AccountRequest {
  id: string
  kind: string
  state: string
  proposed: string
  requester_note: string
  admin_note: string
  resolved_by: string
  created_at: number
  resolved_at: number | null
  expires_at: number
  user_id?: string
  username?: string
  display_name?: string
  email?: string
  // The admin's archive: a flag on a completed request. Its state and values never change with it.
  previous?: string
  resolved_by_name?: string
  archived?: boolean
  archived_at?: number | null
  archived_by?: string
  archived_by_name?: string
}

export interface AccountRequestCounts {
  pending: number
  approved: number
  rejected: number
  expired: number
  archived: number
}

export interface AccountRequestQuery {
  state?: string
  archived?: 'exclude' | 'only' | 'include'
  kind?: string
  user?: string
  start?: number
  end?: number
}

// What the deployment allows for external AI providers. Read-only: the switch is server configuration.
export interface AdminAiProviders {
  enabled: boolean
  default_inference: string
  managed_by: string
  runtime_toggle: boolean
  restart_required: boolean
  setting: { name: string; on_value: string; present: boolean; service: string }
  kinds: { id: string; label: string; description: string }[]
  private_hosts: string[]
  disclosure: string
  usage: { users: { username: string; providers: number }[]; providers: number; stored_keys: number }
}

export interface RosterEntry {
  email: string
  display_name?: string
  role: string
  registered: number | boolean
  added_at?: number
}

export interface AuditEntry {
  id: string
  ts: number
  actor?: string
  action: string
  target?: string
  detail?: string
  level: string
}

export interface SystemState {
  services: Record<string, string>
  ports_listening: Record<string, boolean>
}

export interface ServiceState {
  state: string
  detail?: string
}

export interface AdminHealth {
  bff: string
  orchestrator: Record<string, unknown>
  system: SystemState
}

export interface ModelRow {
  name: string
  parameters?: string | null
  size_gb: number
  needs_gb?: number
  vision: boolean
  loaded: boolean
  fits_ever: boolean
  fits_now: boolean
  last_load_seconds?: number | null
  runtime_state?: string | null
  resident?: boolean
  serving?: boolean
  disabled?: boolean
}

export interface ModelPolicy {
  models: ModelRow[]
  default: string | null
  allowed: string[]
  memory_total_gb: number
  memory_available_gb: number
}

export interface AdminConnectorType {
  id: string
  label: string
  description: string
  approved: number | boolean
  approved_by?: string | null
  approved_at?: number | null
}

export interface AdminConnector {
  id: string
  type_id: string
  name: string
  enabled: boolean
  disabled_by?: string | null
  created_at: number
  username: string
}

// A possible issue a plan review's vision read raised and the review did not keep. Unconfirmed; never a finding.
export interface RejectedCandidate {
  candidate_id: string
  file: string
  page: number
  sheet?: string | null
  claim: string
  quote?: string | null
  second_quote?: string | null
  reason: string
  reason_text: string
  verifier_note?: string | null
}

export interface RejectedCandidates {
  job_id: string | null
  message_id: string
  conversation_id: string
  owner: string
  vision: Record<string, unknown>
  count: number
  rejected_candidates: RejectedCandidate[]
}
