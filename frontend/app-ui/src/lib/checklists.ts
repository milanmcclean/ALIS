// Checklist flow logic with no React in it, so it can be tested on its own (tests/uploads.test.ts).
import type { ActiveUpload, ChecklistSummary, Message } from '../types'

export const CHECKLIST_MODE = 'checklist_draft'
export const PLAN_REVIEW_MODE = 'plan_review'
// Capabilities that run over the conversation's documents rather than answer typed text
const DOCUMENT_RUNS = [CHECKLIST_MODE, PLAN_REVIEW_MODE]

// A conversation's documents are the set a checklist runs against. Each upload leaves a message saying so.
export function conversationHasDocuments(messages: Pick<Message, 'role' | 'meta'>[]): boolean {
  return messages.some((m) => m.role === 'user' && Boolean(m.meta?.upload_id))
}

export function readingDocuments(uploads: ActiveUpload[], conversationId: string | null): boolean {
  // One still sending has no conversation yet, so it counts where it started.
  return uploads.some((u) => u.phase !== 'failed' && u.phase !== 'done' && (u.conversationId ?? u.startedIn ?? null) === conversationId)
}

// A conversation that ran a checklist or a plan review reopens on that capability, wherever its first upload came from.
export function restoredModeId(conversationMode: string, messages: Pick<Message, 'meta'>[]): string {
  const ran = DOCUMENT_RUNS.find((id) => messages.some((m) => m.meta?.mode === id))
  return ran ?? conversationMode
}

// Choosing Checklist Drafting or Plan Review from a conversation with documents uses those, instead of starting over.
export function keepsConversation(modeId: string, messages: Pick<Message, 'role' | 'meta'>[]): boolean {
  return DOCUMENT_RUNS.includes(modeId) && conversationHasDocuments(messages)
}

// A remembered choice stands only while it's still on the list. With one REAL org checklist it's already
// chosen; a lone EXAMPLE is never force-selected — it must be chosen explicitly (or dismissed), so a user can
// start without one. Selecting an example by id still works (it's an explicit choice, not a default).
export function chosenChecklist(list: ChecklistSummary[], remembered: string | null): ChecklistSummary | null {
  const byId = list.find((c) => c.checklist_id === remembered)
  if (byId) return byId
  return list.length === 1 && !list[0].example ? list[0] : null
}

// ── Example dismissal ───────────────────────────────────────────────────────
// A user can dismiss optional EXAMPLE checklists; the choice is user-specific and persists on the device.
// A real org-created checklist is NEVER hidden by this. Keyed by username so one account's dismissals never
// affect another's (role isolation). localStorage is wrapped so a private window / blocked storage degrades to
// "nothing dismissed" instead of throwing.
const dismissKey = (username: string) => `alis.checklist.dismissedExamples.${username}`

export function loadDismissedExamples(username: string | null | undefined): string[] {
  if (!username) return []
  try {
    const raw = localStorage.getItem(dismissKey(username))
    const v = raw ? JSON.parse(raw) : []
    return Array.isArray(v) ? v.filter((x) => typeof x === 'string') : []
  } catch {
    return []
  }
}

export function saveDismissedExamples(username: string | null | undefined, ids: string[]): void {
  if (!username) return
  try {
    localStorage.setItem(dismissKey(username), JSON.stringify(Array.from(new Set(ids))))
  } catch {
    /* storage unavailable (private window / blocked) — dismissal is a convenience, not critical state */
  }
}

// The list a user actually sees: dismissed EXAMPLES removed; every real org checklist kept, always.
export function visibleChecklists(list: ChecklistSummary[], dismissed: string[]): ChecklistSummary[] {
  const d = new Set(dismissed)
  return list.filter((c) => !(c.example && d.has(c.checklist_id)))
}

// Only examples remain (so the "start without an example" affordance applies). Empty list is not "only examples".
export function onlyExamples(list: ChecklistSummary[]): boolean {
  return list.length > 0 && list.every((c) => c.example)
}

export function checklistInstruction(checklist: Pick<ChecklistSummary, 'title'>): string {
  return `Check this conversation's documents against: ${checklist.title}.`
}

// Why Run isn't available yet, or null when it is. The orchestrator makes the same checks on its own.
export function checklistBlocker(state: {
  checklist: ChecklistSummary | null
  hasDocuments: boolean
  reading: boolean
}): string | null {
  if (!state.checklist) return 'Choose a checklist.'
  if (state.reading) return 'Waiting until the documents have been read.'
  if (!state.hasDocuments) return 'Upload the documents to check.'
  return null
}
