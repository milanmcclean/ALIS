// Shared types for the ALIS front-end. Mirrors the BFF (app-ui/server) shapes.

export interface User {
  id: string
  username: string
  email?: string | null
  display_name: string
  role: string
  console?: string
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
}

export interface Mode {
  id: string
  label: string
  application: string
  parameters: Record<string, unknown>
  blurb: string
  input: 'text' | 'file'
  // hidden modes (general_assist) are routing targets, not sidebar capabilities
  hidden?: boolean
}

export interface Conversation {
  id: string
  user_id: string
  title: string
  mode: string
  // the capability recorded when the conversation was created; null/absent on older conversations and servers
  capability?: string | null
  starred?: number
  created_at: number
  updated_at: number
}

// The uploaded document and the organization's records stay distinguishable through to the screen.
export interface Citation {
  scope: 'session' | 'curated' | string
  filename?: string | null
  page?: number | null
  sheet?: string | null
  relpath?: string | null
  note?: string | null
  score?: number
  missing?: boolean
  expired?: boolean
  unverified?: boolean
  conflicting?: boolean
  outside_session?: boolean
  status?: string | null
}

export interface UploadSheet {
  page: number
  sheet_number: string
  sheet_title?: string | null
  sheet_type?: string
  method?: string
  chars?: number
  chunks?: number
  state: 'indexed' | 'unread' | 'deferred' | 'failed'
  note?: string | null
  // newer compute nodes only; absent on older results, which render as before
  identified?: boolean
  page_kind?: string                              // "drawing" | "text" | "unknown"
  flags?: { code?: string; message?: string }[]   // why the sheet counts as flagged
  limitations?: string[]
}

export interface UploadProgress {
  stage?: string
  sheets_total?: number | null
  sheets_done?: number
  sheets_indexed?: number
  first_sheet_seconds?: number | null
  finished_seconds?: number | null
  summary?: string
  filename?: string
  sheets?: UploadSheet[]
}

export interface UploadAck {
  job_id: string
  upload_id: string
  conversation_id: string
  filename: string
  size: number
  sha256: string
}

export interface ActiveUpload {
  key: string
  filename: string
  size: number
  phase: 'sending' | 'processing' | 'failed' | 'done'
  fraction: number
  reconnecting?: boolean
  jobId?: string
  conversationId?: string
  startedIn?: string | null
  workspace?: number   // client-only: the workspace it was started in, until it has a conversation
  uploadId?: string
  progress?: UploadProgress
  error?: string
}

export interface ChecklistSummary {
  checklist_id: string
  title: string
  description?: string | null
  example: boolean
  version?: string | null
  requirements: number
  source: string
}

export interface ChecklistListing {
  checklists: ChecklistSummary[]
  errors?: { file: string; error: string }[]
}

export interface ChecklistRun {
  checklist_id: string
  draft_narrative?: boolean
}

export interface RefinementRun {
  refinement_type: string
}

export interface ReviewItem {
  message_id: string
  state: 'pending' | 'approved' | 'rejected'
  artifact_hash: string
  stale: boolean
  conversation_id?: string
  conversation_title?: string
  job_id?: string | null
  mode?: string
  created_at?: number
  decision: { state: string; reviewer_name: string; note: string | null; updated_at: number } | null
}

export interface PlanReviewRun {
  run_review: true
}

export interface MessageMeta {
  image_job?: string
  review_job?: string
  citations?: Citation[] | null
  mode?: string
  upload_id?: string
  checklist_id?: string
  files?: string[]
  job_id?: string
  status?: string
  requires_human_review?: boolean
  provenance_summary?: string | null
  sources?: unknown[] | null
  raw?: unknown
  failure?: {
    category: string
    code: string
    message: string
    retryable?: boolean
  } | null
}

export interface Message {
  id: string
  conversation_id: string
  role: 'user' | 'assistant'
  content: string
  meta: MessageMeta
  created_at: number
  // client-only: set while a job is in flight
  pending?: boolean
  status?: string
  note?: string  // what a long job is doing now
  cancelUnsupported?: boolean
  cancelRequested?: boolean
  task?: unknown
}

export interface JobResult {
  job_id: string
  status: string
  requires_human_review: boolean
  provenance_summary?: string | null
  failure?: {
    category: string
    code: string
    message: string
    retryable?: boolean
  } | null
  result?: {
    output: unknown
    detail?: string | null
    log?: string[]
  } | null
}

// ── Search ("find across my work") ──────────────────────────────────────────
export interface SearchHit {
  id: string
  conversation_id?: string
  title: string
  mode?: string
  snippet?: string
  provenance?: string | null
  requires_human_review?: boolean
  kind?: 'upload' | 'archive'
}

export interface SearchGroup {
  status: 'ok' | 'empty' | 'not_loaded'
  items: SearchHit[]
  note?: string
}

export interface SearchResponse {
  query: string
  groups: Record<string, SearchGroup>
}

export interface EngineRouting {
  tier?: string
  model?: string
  service?: string
  installed?: boolean | null
  available?: boolean
  resident?: boolean
  state?: string
}

export interface Engine {
  id: string
  name: string
  kind: string
  where: string
  shared: boolean
  parameters?: string | null
  size_gb?: number | null
  loaded: boolean
  fits_now: boolean
  fits_ever?: boolean
  needs_gb?: number
  family?: string
  quantization?: string
  runtime_state?: string | null
  resident?: boolean
  serving?: boolean
  disabled?: boolean
  vision: boolean
  last_load_seconds?: number | null
  is_default: boolean
}

export interface ConnectorType {
  id: string
  label: string
  description: string
  approved?: number | boolean
  approved_by?: string | null
  approved_at?: number | null
}

export interface Connector {
  id: string
  user_id?: string
  type_id: string
  name: string
  config?: Record<string, unknown> | null
  workstation?: string | null
  scopes?: string[] | string | null
  status?: string | null
  status_detail?: string | null
  last_seen_at?: number | null
  enabled: boolean
  disabled_by?: string | null
  created_at: number
}
