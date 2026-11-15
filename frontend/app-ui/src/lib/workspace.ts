// Workspace identity with no React in it (tests/workspace.test.ts): which capability a conversation belongs to,
// where the browser is (so refresh and back/forward land on the same workspace), and what a capability's
// starter suggestions are. A workspace is either the neutral home, a capability's empty entry view, or one
// conversation. A conversation belongs to one capability for its whole life.
import { restoredModeId } from './checklists.ts'
import type { ActiveUpload, Message } from '../types'

// the tab's last conversation, for a reload at an address that names no workspace
export const CURRENT_CONVERSATION_KEY = 'alis.currentConversation'

// ── Where the browser is ─────────────────────────────────────────────────────
export type Route =
  | { kind: 'home' }
  | { kind: 'capability'; id: string }
  | { kind: 'conversation'; id: string }

const SAFE_ID = /^[A-Za-z0-9_.:-]{1,80}$/

// A conversation id as the server mints it: "conv-" and a token (store.py `_uid`: 16 hex characters). Nothing
// else is a conversation address: no dots, no separators, no other prefix. The token's length is not pinned to
// 16, so an id from another build of the server still opens; its alphabet and the prefix are what is checked.
const CONVERSATION_ID = /^conv-[A-Za-z0-9]{1,32}$/

// The capabilities this build knows (server modes.py). An address can only name one of these.
export const KNOWN_CAPABILITIES: readonly string[] = [
  'general_assist', 'knowledge_qa', 'research', 'checklist_draft', 'plan_review', 'document_read', 'rendering_refinement',
]

export const isConversationId = (id: unknown): id is string => typeof id === 'string' && CONVERSATION_ID.test(id)
export const isKnownCapability = (id: unknown): id is string => typeof id === 'string' && KNOWN_CAPABILITIES.includes(id)

export function parseRoute(search: string): Route {
  const q = new URLSearchParams(search)
  const conversation = q.get('c')
  if (isConversationId(conversation)) return { kind: 'conversation', id: conversation }
  const capability = q.get('capability')
  if (isKnownCapability(capability)) return { kind: 'capability', id: capability }
  return { kind: 'home' }
}

// The address with any `c` or `capability` that names no workspace taken out (a malformed id, an unknown
// capability, or a capability beside a conversation that already wins). Null when the address is already clean,
// so the caller rewrites it only when something was dropped.
export function cleanedSearch(search: string): string | null {
  const q = new URLSearchParams(search)
  const route = parseRoute(search)
  let dropped = false
  if (q.has('c') && !(route.kind === 'conversation' && q.getAll('c').length === 1)) { q.delete('c'); dropped = true }
  if (q.has('capability') && !(route.kind === 'capability' && q.getAll('capability').length === 1)) { q.delete('capability'); dropped = true }
  if (!dropped) return null
  if (route.kind === 'conversation') q.set('c', route.id)
  if (route.kind === 'capability') q.set('capability', route.id)
  const s = q.toString()
  return s ? `?${s}` : ''
}

// The query string for a route. Parameters that aren't ours are kept as they were.
export function routeSearch(route: Route, search = ''): string {
  const q = new URLSearchParams(search)
  q.delete('c')
  q.delete('capability')
  if (route.kind === 'conversation') q.set('c', route.id)
  if (route.kind === 'capability') q.set('capability', route.id)
  const s = q.toString()
  return s ? `?${s}` : ''
}

export function sameRoute(a: Route, b: Route): boolean {
  return a.kind === b.kind && (a.kind === 'home' || a.id === (b as { id: string }).id)
}

// ── Which capability a conversation belongs to ───────────────────────────────
// The server records a mode on each conversation when it is created, and the mode of every run in its
// messages. One gap: a conversation created by an upload is always stored as document_read, whichever
// capability the upload was started from. Until the server records that, this browser remembers it
// (`recorded`), and it is consulted only for that one ambiguous case. A newer server returns the capability
// itself (`serverCapability`); every conversation older than that has none and resolves as described here. A checklist or plan-review run in the
// messages is the server's own evidence and always wins.
const UPLOAD_CREATED = 'document_read'

export function conversationCapability(
  conversationMode: string,
  messages: Pick<Message, 'meta'>[],
  recorded?: string | null,
  serverCapability?: string | null,
): string {
  // A server that records the capability is the authority: it also refuses any job of another capability there.
  if (serverCapability && SAFE_ID.test(serverCapability)) return serverCapability
  const ran = restoredModeId(conversationMode, messages)
  if (ran !== conversationMode) return ran
  if (conversationMode === UPLOAD_CREATED && recorded && SAFE_ID.test(recorded)) return recorded
  return conversationMode
}

// The checklist a conversation last ran, so reopening it restores its own configuration.
export function conversationChecklistId(messages: Pick<Message, 'role' | 'meta'>[]): string | null {
  for (let i = messages.length - 1; i >= 0; i--) {
    const id = messages[i].meta?.checklist_id
    if (messages[i].role === 'user' && typeof id === 'string' && id) return id
  }
  return null
}

// Choosing a capability keeps the open conversation only when it already belongs to that capability.
// Anything else opens that capability's own fresh workspace. Nothing is carried across.
export function staysInConversation(currentId: string | null, currentCapability: string | null, chosen: string): boolean {
  return Boolean(currentId) && currentCapability === chosen
}

// ── What this browser remembers per conversation (per account) ───────────────
export interface WorkspaceRecord {
  capability?: string
  checklistId?: string | null
}

type KeyValue = Pick<Storage, 'getItem' | 'setItem'>
const MAX_RECORDS = 300
const recordsKey = (username: string) => `alis.workspaces.${username}`

function browserStorage(): KeyValue | null {
  try { return typeof localStorage === 'undefined' ? null : localStorage } catch { return null }
}

export function loadWorkspaceRecords(username: string | null | undefined, store: KeyValue | null = browserStorage()): Record<string, WorkspaceRecord> {
  if (!username || !store) return {}
  try {
    const v = JSON.parse(store.getItem(recordsKey(username)) || '{}')
    return v && typeof v === 'object' && !Array.isArray(v) ? v as Record<string, WorkspaceRecord> : {}
  } catch {
    return {}
  }
}

export function workspaceRecord(username: string | null | undefined, cid: string, store: KeyValue | null = browserStorage()): WorkspaceRecord | null {
  const rec = loadWorkspaceRecords(username, store)[cid]
  return rec && typeof rec === 'object' ? rec : null
}

function writeRecords(username: string, all: Record<string, WorkspaceRecord>, store: KeyValue) {
  const ids = Object.keys(all)
  const kept = ids.slice(Math.max(0, ids.length - MAX_RECORDS)) // newest last; the oldest fall off
  try {
    store.setItem(recordsKey(username), JSON.stringify(Object.fromEntries(kept.map((id) => [id, all[id]]))))
  } catch {
    /* storage unavailable: the server's own record still restores every conversation that has run */
  }
}

export function rememberWorkspace(username: string | null | undefined, cid: string, patch: WorkspaceRecord, store: KeyValue | null = browserStorage()): void {
  if (!username || !store || !SAFE_ID.test(cid)) return
  const all = loadWorkspaceRecords(username, store)
  const next = { ...all[cid], ...patch }
  delete all[cid] // re-insert so it counts as the newest
  all[cid] = next
  writeRecords(username, all, store)
}

export function forgetWorkspace(username: string | null | undefined, cid: string | '*', store: KeyValue | null = browserStorage()): void {
  if (!username || !store) return
  if (cid === '*') return writeRecords(username, {}, store)
  const all = loadWorkspaceRecords(username, store)
  if (!(cid in all)) return
  delete all[cid]
  writeRecords(username, all, store)
}

// ── Starter suggestions ──────────────────────────────────────────────────────
// One list for every surface that offers starters. The id carries a version suffix: a dismissal is stored by
// this exact id (per user, on the server), so revising a suggestion and bumping its suffix makes the new one
// appear while unrelated dismissals stand. `opens` starts a capability's own entry view instead of a prompt.
export interface StarterSuggestion {
  id: string
  title: string
  prompt: string
  opens?: string
}

export const HOME_SURFACE = 'home'

export const STARTERS: Record<string, StarterSuggestion[]> = {
  [HOME_SURFACE]: [
    { id: 'checklist.v1', title: 'Check against a checklist', opens: 'checklist_draft', prompt: '' },
    { id: 'extract.v1', title: 'Extract from a document set', opens: 'document_read', prompt: '' },
    { id: 'knowledge.v1', title: 'Ask the private corpus', prompt: 'What does the corpus say about revision control? Cite the sources.' },
    { id: 'plan.v1', title: 'Review a plan', opens: 'plan_review', prompt: '' },
  ],
  knowledge_qa: [
    { id: 'knowledge_qa.revision.v1', title: 'What does the corpus say about revision control?', prompt: 'What does the corpus say about revision control?' },
    { id: 'knowledge_qa.past-projects.v1', title: 'Summarize how past projects handled this requirement.', prompt: 'Summarize how past projects handled this requirement.' },
    { id: 'knowledge_qa.retention.v1', title: 'Which documents mention the retention schedule?', prompt: 'Which documents mention the retention schedule?' },
  ],
  research: [
    { id: 'research.compare.v1', title: 'Compare the approaches taken across the corpus on a single topic.', prompt: 'Compare the approaches taken across the corpus on a single topic.' },
    { id: 'research.trace.v1', title: 'Trace how a requirement changed across document revisions.', prompt: 'Trace how a requirement changed across document revisions.' },
    { id: 'research.open-questions.v1', title: 'List open questions the corpus does not answer.', prompt: 'List open questions the corpus does not answer.' },
  ],
}

// Starters belong to an EMPTY workspace only. They go as soon as real work begins: a conversation exists, a
// message or an upload is on screen, or the user has started typing. They are never part of a conversation.
export function startersShown(state: {
  ready: boolean          // the user's saved dismissals are known, so a dismissed card never flashes back
  conversationId: string | null
  messages: number
  uploads: number
  draft: string
}): boolean {
  return state.ready && !state.conversationId && state.messages === 0 && state.uploads === 0 && state.draft.trim() === ''
}

export function visibleStarters(surface: string, dismissed: string[]): StarterSuggestion[] {
  const hidden = new Set(dismissed)
  return (STARTERS[surface] ?? []).filter((s) => !hidden.has(s.id))
}

// ── Where an upload's card belongs in the conversation ───────────────────────
// An upload's progress is shown with the "Uploaded …" message it belongs to, in time order, never appended
// after the newest answer. Once its result is in the conversation, the result's own compact summary takes
// over and the card goes. A card with no message yet (still sending, or refused) follows the last turn: it is
// then the newest thing in the conversation.
export function placeUploads<M extends Pick<Message, 'id' | 'role' | 'meta'>, U extends Pick<ActiveUpload, 'phase' | 'jobId' | 'uploadId'>>(
  messages: M[],
  uploads: U[],
): { byMessage: Map<string, U[]>; loose: U[] } {
  const byMessage = new Map<string, U[]>()
  const loose: U[] = []
  for (const u of uploads) {
    const result = u.jobId ? messages.find((m) => m.role === 'assistant' && m.meta?.job_id === u.jobId) : undefined
    if (result && u.phase === 'done') continue // its result message now says what was read
    const anchor = (u.uploadId ? messages.find((m) => m.role === 'user' && m.meta?.upload_id === u.uploadId) : undefined) ?? result
    if (!anchor) { loose.push(u); continue }
    byMessage.set(anchor.id, [...(byMessage.get(anchor.id) ?? []), u])
  }
  return { byMessage, loose }
}
