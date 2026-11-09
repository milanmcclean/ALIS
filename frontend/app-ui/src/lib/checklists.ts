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

// With one choice it's already chosen. A remembered choice stands only while it's still on the list.
export function chosenChecklist(list: ChecklistSummary[], remembered: string | null): ChecklistSummary | null {
  return list.find((c) => c.checklist_id === remembered) ?? (list.length === 1 ? list[0] : null)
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
