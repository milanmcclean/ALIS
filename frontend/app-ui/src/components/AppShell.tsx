// The main interface — a calm, editorial two-column layout: a restrained
// sidebar (history + modes) and a centered conversation with the composer.
// The header capability label cross-fades when the mode changes.
import { BRAND_NAME } from '../brand'
import { useChat } from '../state/chat'
import { CHECKLIST_MODE } from '../lib/checklists'
import { Sidebar } from './Sidebar'
import { Conversation } from './Conversation'
import { CapabilitySetup } from './CapabilityHome'
import { Composer } from './Composer'
import { SearchModal } from './SearchModal'
import { ConnectorsModal } from './Connectors'
import { ReviewQueueModal } from './ReviewQueue'
import { ProfileModal } from './Profile'
import { DropZone } from './DropZone'
import { ErrorBoundary } from './ErrorBoundary'

export function AppShell() {
  const { mode, currentId, newConversation } = useChat()
  return (
    <div className="h-full flex">
      <Sidebar />
      <main className="relative flex-1 flex flex-col min-w-0 min-h-0">
        {/* top bar — neutral on the home; shows the capability of the workspace on screen, and, in a
            conversation of a capability that has a setup, the compact control that reopens it */}
        <header data-testid="capability-header" className="h-16 shrink-0 border-b border-line-soft flex items-center gap-4 px-5 md:px-10 min-w-0">
          {mode ? (
            <div key={mode.id} className="flex flex-col min-w-0 animate-fade-up">
              <span data-testid="capability-label" className="label-caps truncate">{mode.label}</span>
              <span className="text-caption text-ink-3 mt-1 truncate">{mode.blurb}</span>
            </div>
          ) : (
            <span className="label-caps text-ink-3">{BRAND_NAME}</span>
          )}
          <CapabilitySetup />
        </header>

        <ErrorBoundary resetKey={currentId} onLeave={newConversation}>
          <Conversation />
          {/* a checklist starts from its picker, not typed text; once in a conversation this asks about the documents */}
          {!(mode?.id === CHECKLIST_MODE && !currentId) && <Composer />}
        </ErrorBoundary>
      </main>
      {/* on-demand find-your-work search (sidebar Search / ⌘K) — not on the landing */}
      <SearchModal />
      <ConnectorsModal />
      <ReviewQueueModal />
      <ProfileModal />
      {/* drag-a-document-anywhere — window-level drop overlay → upload→parser flow */}
      <DropZone />
    </div>
  )
}
