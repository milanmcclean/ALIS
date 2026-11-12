// The conversation — a calm reading column. With no messages it yields to the
// personalized Landing (greeting + capability cards + ambient light).
import { useEffect, useRef, useState } from 'react'
import { useChat } from '../state/chat'
import { Message } from './Message'
import { ArchBackground } from './ArchBackground'
import { UploadCard } from './UploadCard'
import { CapabilityHome, ChecklistEntry, PlanReviewEntry } from './CapabilityHome'
import { CHECKLIST_MODE, PLAN_REVIEW_MODE } from '../lib/checklists'

const PAGE = 80

function prefersReducedMotion() {
  return typeof window !== 'undefined' && window.matchMedia?.('(prefers-reduced-motion: reduce)').matches
}

export function Conversation() {
  const { messages, uploads, currentId, mode } = useChat()
  // uploads belong to their conversation; one still sending has no conversation yet
  const shown = uploads.filter((u) => !u.conversationId || u.conversationId === currentId)
  const endRef = useRef<HTMLDivElement>(null)
  const [windowSize, setWindowSize] = useState(PAGE)

  useEffect(() => {
    setWindowSize(PAGE)
  }, [currentId])

  useEffect(() => {
    endRef.current?.scrollIntoView({ behavior: prefersReducedMotion() ? 'auto' : 'smooth' })
  }, [messages, shown.length])

  if (messages.length === 0 && shown.length === 0) {
    return <CapabilityHome />
  }

  const hidden = Math.max(0, messages.length - windowSize)
  const visible = hidden > 0 ? messages.slice(hidden) : messages

  return (
    <div className="relative flex-1 overflow-y-auto">
      <ArchBackground />
      <div className="relative z-10 max-w-reading mx-auto px-8 py-12 flex flex-col gap-10">
        {hidden > 0 && (
          <button
            type="button"
            data-testid="show-earlier-messages"
            onClick={() => setWindowSize((n) => n + PAGE)}
            className="self-start label-caps text-ink-3 hover:text-ink focus-quiet"
          >
            Show earlier messages ({hidden})
          </button>
        )}
        {visible.map((m) => (
          <div key={m.id} className="animate-fade-up">
            <Message message={m} />
          </div>
        ))}
        {shown.map((u) => (
          <UploadCard key={u.key} upload={u} />
        ))}
        {mode?.id === CHECKLIST_MODE && <ChecklistEntry collapsible />}
        {mode?.id === PLAN_REVIEW_MODE && <PlanReviewEntry collapsible />}
        <div ref={endRef} />
      </div>
    </div>
  )
}
