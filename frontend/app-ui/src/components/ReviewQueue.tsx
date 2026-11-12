import { useEffect, useRef, useState } from 'react'
import { api } from '../api/client'
import { sessionAwareError } from '../lib/request'
import { useChat } from '../state/chat'
import { useUi } from '../state/ui'
import type { ReviewItem } from '../types'
import { Modal } from './Modal'

const FOCUSABLE = 'button, [href], input, textarea, select, [tabindex]:not([tabindex="-1"])'

export function ReviewQueueModal() {
  const { reviewOpen, closeReview } = useUi()
  const box = useRef<HTMLDivElement>(null)

  useEffect(() => {
    function onKey(e: KeyboardEvent) {
      if (e.key === 'Escape') {
        closeReview()
        return
      }
      if (e.key !== 'Tab' || !box.current) return
      const nodes = [...box.current.querySelectorAll<HTMLElement>(FOCUSABLE)]
        .filter((el) => !el.hasAttribute('disabled') && el.tabIndex !== -1)
      if (nodes.length === 0) return
      const first = nodes[0]
      const last = nodes[nodes.length - 1]
      if (e.shiftKey && document.activeElement === first) {
        e.preventDefault()
        last.focus()
      } else if (!e.shiftKey && document.activeElement === last) {
        e.preventDefault()
        first.focus()
      }
    }
    if (reviewOpen) window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [reviewOpen, closeReview])

  useEffect(() => {
    if (!reviewOpen) return
    const id = window.requestAnimationFrame(() => {
      box.current?.querySelector<HTMLElement>(FOCUSABLE)?.focus()
    })
    return () => window.cancelAnimationFrame(id)
  }, [reviewOpen])

  if (!reviewOpen) return null

  return (
    <Modal boxRef={box} testid="review-queue-modal" label="Review queue" maxW="max-w-[660px]" closeLabel="Close review queue" onClose={closeReview}>
      <ReviewQueuePanel />
    </Modal>
  )
}

function ReviewQueuePanel() {
  const { openConversation } = useChat()
  const { closeReview } = useUi()
  const [items, setItems] = useState<ReviewItem[]>([])
  const [error, setError] = useState<string | null>(null)
  const [loading, setLoading] = useState(true)

  useEffect(() => {
    let alive = true
    api.reviewQueue().then((r) => {
      if (!alive) return
      setItems(r.queue)
      setError(null)
    }).catch((e) => {
      if (!alive) return
      setItems([])
      setError(sessionAwareError(e, 'The review queue could not be loaded.'))
    }).finally(() => { if (alive) setLoading(false) })
    return () => { alive = false }
  }, [])

  function openItem(item: ReviewItem) {
    if (!item.conversation_id) return
    closeReview()
    void openConversation(item.conversation_id)
  }

  return (
    <div data-testid="review-queue" className="relative rounded-xl border border-line bg-paper overflow-hidden">
      <div className="p-7">
        <div className="label-caps">Needs review</div>
        <p className="mt-1 text-caption text-ink-3">Your flagged results. Opening one returns to that conversation. Nothing here is certified until you sign it off.</p>
        {error && <p role="alert" className="mt-4 text-caption text-[#e6a8a8]">{error}</p>}
        {loading && <p className="mt-4 text-caption text-ink-3" aria-live="polite">Loading…</p>}
        {!loading && !error && items.length === 0 && (
          <p className="mt-4 text-caption text-ink-3">Nothing flagged right now.</p>
        )}
        <ul className="mt-4 flex flex-col gap-1 max-h-[46vh] overflow-y-auto">
          {items.map((item) => (
            <li key={item.message_id}>
              <button
                type="button"
                data-testid="review-queue-item"
                data-review-state={item.state}
                onClick={() => openItem(item)}
                className="w-full text-left px-3 py-2.5 rounded-md flex items-start justify-between gap-4
                           text-ink-2 hover:text-ink hover:bg-surface/60 transition-colors focus-quiet"
              >
                <span className="min-w-0">
                  <span className="block truncate text-[0.92rem] text-ink">{item.conversation_title || 'Conversation'}</span>
                  <span className="block truncate text-caption text-ink-3 mt-0.5">
                    {item.stale ? 'Needs review again' : item.state}
                    {item.decision?.reviewer_name ? ` · ${item.decision.reviewer_name}` : ''}
                  </span>
                </span>
                <span className="label-caps shrink-0 mt-0.5">{(item.mode || '').replace(/_/g, ' ')}</span>
              </button>
            </li>
          ))}
        </ul>
      </div>
    </div>
  )
}
