// Recents: conversations grouped by date (Starred pinned on top,
// then Today / Yesterday / Previous 7 Days / Previous 30 Days / Older), each row
// with a "⋯" menu → Star / Rename / Delete, all persisted per-user via the BFF.
import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { useChat } from '../state/chat'
import { MoreIcon, PencilIcon, StarIcon, TrashIcon } from './icons'
import type { Conversation } from '../types'

const DAY = 86400

function startOfTodayEpoch(): number {
  const d = new Date()
  d.setHours(0, 0, 0, 0)
  return d.getTime() / 1000
}

function groupByDate(convs: Conversation[]): [string, Conversation[]][] {
  const sot = startOfTodayEpoch()
  const buckets: Record<string, Conversation[]> = {
    Today: [], Yesterday: [], 'Previous 7 Days': [], 'Previous 30 Days': [], Older: [],
  }
  const starred: Conversation[] = []
  for (const c of convs) {
    if (c.starred) { starred.push(c); continue }
    const t = c.updated_at
    if (t >= sot) buckets.Today.push(c)
    else if (t >= sot - DAY) buckets.Yesterday.push(c)
    else if (t >= sot - 7 * DAY) buckets['Previous 7 Days'].push(c)
    else if (t >= sot - 30 * DAY) buckets['Previous 30 Days'].push(c)
    else buckets.Older.push(c)
  }
  const out: [string, Conversation[]][] = []
  if (starred.length) out.push(['Starred', starred])
  for (const k of ['Today', 'Yesterday', 'Previous 7 Days', 'Previous 30 Days', 'Older']) {
    if (buckets[k].length) out.push([k, buckets[k]])
  }
  return out
}

export function Recents() {
  const { conversations, clearConversations } = useChat()
  const [confirmClear, setConfirmClear] = useState(false)
  if (conversations.length === 0) {
    return <div className="text-caption text-ink-3 px-2 py-1">No conversations yet.</div>
  }
  const groups = groupByDate(conversations)
  return (
    <div className="flex-1 min-h-0 overflow-y-auto -mx-1 px-1 flex flex-col gap-3 recents-scroll" role="list">
      {groups.map(([label, items]) => (
        <div key={label}>
          <div className="label-caps px-2 mb-1">{label}</div>
          {items.map((conv) => (
            <RecentItem key={conv.id} conv={conv} />
          ))}
        </div>
      ))}
      <div className="px-2 pt-2 pb-4">
        {confirmClear ? (
          <div className="flex items-center gap-2">
            <button
              type="button"
              data-testid="recents-clear-confirm"
              onClick={() => { void clearConversations(); setConfirmClear(false) }}
              className="label-caps text-[#e6a8a8] hover:text-ink focus-quiet"
            >
              Delete all conversations
            </button>
            <button type="button" onClick={() => setConfirmClear(false)} className="label-caps text-ink-3 hover:text-ink focus-quiet">
              Cancel
            </button>
          </div>
        ) : (
          <button
            type="button"
            data-testid="recents-clear"
            onClick={() => setConfirmClear(true)}
            className="label-caps text-ink-3 hover:text-ink focus-quiet"
          >
            Clear all
          </button>
        )}
      </div>
    </div>
  )
}

function RecentItem({ conv }: { conv: Conversation }) {
  const { currentId, openConversation, starConversation, renameConversation, deleteConversation } = useChat()
  const active = conv.id === currentId
  const [menuOpen, setMenuOpen] = useState(false)
  const [editing, setEditing] = useState(false)
  const [confirmDel, setConfirmDel] = useState(false)
  const [title, setTitle] = useState(conv.title)
  const triggerRef = useRef<HTMLButtonElement>(null)
  const inputRef = useRef<HTMLInputElement>(null)

  // (outside-click / Escape / keyboard nav now live in the portal ConvMenu)

  useEffect(() => {
    if (editing) requestAnimationFrame(() => inputRef.current?.select())
  }, [editing])

  function closeMenu() {
    setMenuOpen(false)
    setConfirmDel(false)
  }

  async function commitRename() {
    const t = title.trim()
    setEditing(false)
    if (t && t !== conv.title) await renameConversation(conv.id, t)
    else setTitle(conv.title)
  }

  if (editing) {
    return (
      <div className="px-1.5 py-1">
        <input
          ref={inputRef}
          value={title}
          onChange={(e) => setTitle(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter') commitRename()
            if (e.key === 'Escape') { setEditing(false); setTitle(conv.title) }
          }}
          onBlur={commitRename}
          aria-label="Rename conversation"
          className="w-full px-2 py-1.5 rounded-md bg-paper border border-ink text-[0.85rem] text-ink outline-none"
        />
      </div>
    )
  }

  return (
    <div className="relative group/item">
      <button
        onClick={() => openConversation(conv.id)}
        role="listitem"
        className={`w-full text-left pl-2.5 pr-8 py-2 rounded-md truncate text-[0.85rem] flex items-center gap-2 transition-colors duration-250 ease-glide
          ${active ? 'text-ink bg-surface' : 'text-ink-2 hover:text-ink hover:bg-surface/60'}`}
        title={conv.title}
      >
        {conv.starred ? <span className="text-ink-3 shrink-0"><StarIcon size={12} filled /></span> : null}
        <span className="truncate">{conv.title}</span>
      </button>

      {/* ⋯ menu trigger */}
      <button
        ref={triggerRef}
        onClick={(e) => { e.stopPropagation(); setMenuOpen((o) => !o) }}
        title="More"
        aria-label="Conversation actions"
        aria-haspopup="menu"
        aria-expanded={menuOpen}
        className={`absolute top-1.5 right-1 w-6 h-6 rounded-md flex items-center justify-center text-ink-3
                    hover:text-ink hover:bg-surface/80 transition-all duration-200 ease-glide focus-quiet
                    ${menuOpen ? 'opacity-100' : 'opacity-0 group-hover/item:opacity-100 focus:opacity-100'}`}
      >
        <MoreIcon size={15} />
      </button>

      {menuOpen && (
        <ConvMenu triggerRef={triggerRef} onClose={closeMenu}>
          {!confirmDel ? (
            <>
              <MenuItem
                onClick={async () => { await starConversation(conv.id, !conv.starred); closeMenu() }}
                icon={<StarIcon size={15} filled={!!conv.starred} />}
                label={conv.starred ? 'Unstar' : 'Star'}
              />
              <MenuItem
                onClick={() => { setMenuOpen(false); setTitle(conv.title); setEditing(true) }}
                icon={<PencilIcon size={15} />}
                label="Rename"
              />
              <MenuItem
                onClick={() => setConfirmDel(true)}
                icon={<TrashIcon size={15} />}
                label="Delete"
                danger
              />
            </>
          ) : (
            <div className="px-3 py-2 w-52">
              <div className="text-caption text-ink-2 mb-2">Delete this conversation?</div>
              <div className="flex gap-2">
                <button
                  onClick={() => setConfirmDel(false)}
                  className="flex-1 h-7 rounded-md border border-line text-caption text-ink-2 hover:text-ink focus-quiet"
                >
                  Cancel
                </button>
                <button
                  onClick={async () => { await deleteConversation(conv.id); closeMenu() }}
                  className="flex-1 h-7 rounded-md bg-ink text-paper text-caption focus-quiet"
                >
                  Delete
                </button>
              </div>
            </div>
          )}
        </ConvMenu>
      )}
    </div>
  )
}

// A floating, content-sized popover rendered in a portal on document.body, so it
// escapes the sidebar's overflow/scroll clipping. Positions adjacent to the ⋯
// trigger (right-aligned, opening down), flips up / shifts in to stay on screen,
// and owns its own outside-click / Escape / arrow-key behaviour + focus.
function ConvMenu({
  triggerRef, onClose, children,
}: {
  triggerRef: React.RefObject<HTMLButtonElement>
  onClose: () => void
  children: React.ReactNode
}) {
  const menuRef = useRef<HTMLDivElement>(null)
  const [pos, setPos] = useState<{ top: number; left: number } | null>(null)

  const reposition = useCallback(() => {
    const t = triggerRef.current
    const m = menuRef.current
    if (!t || !m) return
    const r = t.getBoundingClientRect()
    const mw = m.offsetWidth
    const mh = m.offsetHeight
    const M = 8 // viewport margin
    const gap = 6
    // right edge of the menu aligns to the right edge of the trigger, opening down
    let left = r.right - mw
    let top = r.bottom + gap
    // keep within the viewport horizontally
    if (left < M) left = M
    if (left + mw > window.innerWidth - M) left = window.innerWidth - mw - M
    // flip up if it would overflow the bottom
    if (top + mh > window.innerHeight - M) {
      const up = r.top - gap - mh
      top = up >= M ? up : Math.max(M, window.innerHeight - mh - M)
    }
    setPos({ top, left })
  }, [triggerRef])

  // position once mounted (sync, no flash), re-measure on content/size changes
  useLayoutEffect(() => {
    reposition()
    const first = menuRef.current?.querySelector<HTMLElement>('[role="menuitem"]')
    first?.focus()
    const ro = new ResizeObserver(reposition)
    if (menuRef.current) ro.observe(menuRef.current)
    window.addEventListener('resize', reposition)
    return () => {
      ro.disconnect()
      window.removeEventListener('resize', reposition)
    }
  }, [reposition])

  // outside-click / scroll / Escape + roving focus over the menu items
  useEffect(() => {
    function onDown(e: MouseEvent) {
      const target = e.target as Node
      if (menuRef.current?.contains(target)) return
      if (triggerRef.current?.contains(target)) return
      onClose()
    }
    function onScroll(e: Event) {
      // a scroll anywhere but inside the menu invalidates the anchor → close
      if (menuRef.current?.contains(e.target as Node)) return
      onClose()
    }
    function onKey(e: KeyboardEvent) {
      if (e.key === 'Escape') {
        e.preventDefault()
        onClose()
        triggerRef.current?.focus()
        return
      }
      const items = Array.from(menuRef.current?.querySelectorAll<HTMLElement>('[role="menuitem"]') ?? [])
      if (!items.length) return
      const idx = items.indexOf(document.activeElement as HTMLElement)
      if (e.key === 'ArrowDown') { e.preventDefault(); items[(idx + 1) % items.length].focus() }
      else if (e.key === 'ArrowUp') { e.preventDefault(); items[(idx - 1 + items.length) % items.length].focus() }
      else if (e.key === 'Home') { e.preventDefault(); items[0].focus() }
      else if (e.key === 'End') { e.preventDefault(); items[items.length - 1].focus() }
      else if (e.key === 'Tab') { onClose() }
    }
    window.addEventListener('mousedown', onDown)
    window.addEventListener('scroll', onScroll, true)
    window.addEventListener('keydown', onKey)
    return () => {
      window.removeEventListener('mousedown', onDown)
      window.removeEventListener('scroll', onScroll, true)
      window.removeEventListener('keydown', onKey)
    }
  }, [onClose, triggerRef])

  return createPortal(
    <div
      ref={menuRef}
      role="menu"
      style={{
        position: 'fixed',
        top: pos?.top ?? 0,
        left: pos?.left ?? 0,
        visibility: pos ? 'visible' : 'hidden',
      }}
      className="z-50 min-w-[11rem] rounded-lg border border-line bg-paper-2 shadow-lift py-1.5 animate-fade-in"
    >
      {children}
    </div>,
    document.body,
  )
}

function MenuItem({
  onClick, icon, label, danger,
}: {
  onClick: () => void
  icon: React.ReactNode
  label: string
  danger?: boolean
}) {
  return (
    <button
      role="menuitem"
      tabIndex={-1}
      onClick={onClick}
      className={`group/mi w-full flex items-center gap-2.5 px-3 py-2 text-[0.83rem] transition-colors duration-200 ease-glide focus-quiet
        ${danger
          ? 'text-ink-3 hover:text-[#e6a8a8] hover:bg-[rgba(180,70,70,0.12)]'
          : 'text-ink-2 hover:text-ink hover:bg-surface/70'}`}
    >
      <span className={`shrink-0 ${danger ? 'text-ink-3 group-hover/mi:text-[#e6a8a8]' : 'text-ink-3'}`}>{icon}</span>
      {label}
    </button>
  )
}
