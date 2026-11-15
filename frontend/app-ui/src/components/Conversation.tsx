// The conversation — the primary reading surface. Messages run in time order inside their own scroll
// region; the composer (rendered by AppShell) stays anchored beneath it. Nothing is appended after the
// newest turn: an upload's progress sits with the upload it belongs to, and a capability's setup lives in
// the header. With no messages it yields to the capability's entry view (or the personalized Landing).
import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { useChat } from '../state/chat'
import { Message } from './Message'
import { ArchBackground } from './ArchBackground'
import { UploadCard } from './UploadCard'
import { CapabilityHome } from './CapabilityHome'
import { placeUploads } from '../lib/workspace'

const PAGE = 80
const NEAR_END = 140 // px from the end that still counts as "following the conversation"

function prefersReducedMotion() {
  return typeof window !== 'undefined' && window.matchMedia?.('(prefers-reduced-motion: reduce)').matches
}

export function Conversation() {
  const { messages, workspaceUploads, currentId } = useChat()
  const scroller = useRef<HTMLDivElement>(null)
  const [windowSize, setWindowSize] = useState(PAGE)
  // The reader is following the newest turn until they scroll away from it to read something earlier.
  const following = useRef(true)
  const steering = useRef(0) // until when a scroll is our own animation, not the reader's
  const column = useRef<HTMLDivElement>(null)
  // where the last move put the reader, re-applied while late content (a review record loading) settles
  const settle = useRef<{ until: number; place: () => void }>({ until: 0, place: () => {} })
  const seen = useRef<{ conversation: string | null; last: string | null; settled: boolean; count: number }>(
    { conversation: null, last: null, settled: true, count: 0 })

  useEffect(() => {
    setWindowSize(PAGE)
  }, [currentId])

  const hidden = Math.max(0, messages.length - windowSize)
  const visible = hidden > 0 ? messages.slice(hidden) : messages
  const placed = useMemo(() => placeUploads(visible, workspaceUploads), [visible, workspaceUploads])
  const empty = messages.length === 0 && workspaceUploads.length === 0

  // Keep the newest turn in view. Opening a conversation jumps straight to it. Sending scrolls to the end.
  // When an answer arrives, a short one is shown whole; one taller than the region is shown from its first
  // line, so reading starts at the top instead of the bottom. A reader who has scrolled back is left alone.
  useLayoutEffect(() => {
    const el = scroller.current
    const last = messages[messages.length - 1]
    const now = { conversation: currentId, last: last?.id ?? null, settled: !last?.pending, count: messages.length + placed.loose.length }
    const before = seen.current
    seen.current = now
    if (!el || empty) return
    // a different conversation came on screen (not this workspace's first send receiving its id)
    const opened = before.conversation !== now.conversation && !(before.conversation === null && before.count > 0)
    const sent = now.count > before.count && last?.role === 'assistant' && Boolean(last.pending)
    const answered = now.settled && (!before.settled || before.last !== now.last) && last?.role === 'assistant'
    if (opened || sent) following.current = true
    if (!following.current) return
    const fromTop = opened || answered
    const place = (smooth: boolean) => {
      const turns = el.querySelectorAll<HTMLElement>('[data-testid="turn"]')
      const turn = turns.length ? turns[turns.length - 1] : null
      const tall = turn ? turn.offsetHeight > el.clientHeight - 24 : false
      const top = fromTop && turn && tall
        ? turn.offsetTop - 16                    // a long answer: start at its first line
        : el.scrollHeight - el.clientHeight      // otherwise the end of the conversation
      steering.current = Date.now() + (smooth ? 900 : 100)
      el.scrollTo({ top: Math.max(0, top), behavior: smooth ? 'smooth' : 'auto' })
    }
    place(!opened && !prefersReducedMotion())
    settle.current = { until: Date.now() + 2500, place: () => place(false) }
  }, [messages, placed.loose.length, currentId, empty])

  // Parts of a turn arrive a moment after it (its review record, an image). While that settles, hold the
  // position just chosen. After that the reader's own actions (opening a detail) never move the view.
  useEffect(() => {
    const col = column.current
    if (!col || typeof ResizeObserver === 'undefined') return
    const ro = new ResizeObserver(() => {
      if (following.current && Date.now() < settle.current.until) settle.current.place()
    })
    ro.observe(col)
    return () => ro.disconnect()
  }, [empty])

  if (empty) {
    return <CapabilityHome />
  }

  return (
    <div className="relative flex-1 min-h-0 flex flex-col">
      <ArchBackground />
      <div
        ref={scroller}
        data-testid="conversation-scroll"
        role="log"
        aria-label="Conversation"
        tabIndex={-1}
        onScroll={(e) => {
          const el = e.currentTarget
          if (Date.now() < steering.current) return
          following.current = el.scrollHeight - el.clientHeight - el.scrollTop < NEAR_END
        }}
        className="relative z-10 flex-1 min-h-0 overflow-y-auto overflow-x-hidden outline-none"
      >
        <div ref={column} className="relative max-w-reading mx-auto px-5 md:px-8 pt-10 pb-8 flex flex-col gap-9">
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
            <div key={m.id} data-testid="turn" className="animate-fade-up min-w-0">
              <Message message={m} />
              {/* an upload still being read reports its progress here, with the upload it belongs to */}
              {placed.byMessage.get(m.id)?.map((u) => (
                <div key={u.key} className="mt-3"><UploadCard upload={u} /></div>
              ))}
            </div>
          ))}
          {/* an upload with no message yet: still sending, or refused before the server kept it */}
          {placed.loose.map((u) => (
            <div key={u.key} data-testid="turn" className="min-w-0"><UploadCard upload={u} /></div>
          ))}
        </div>
      </div>
    </div>
  )
}
