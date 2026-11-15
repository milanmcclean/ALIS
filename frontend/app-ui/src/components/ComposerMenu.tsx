// The composer "+" action menu. The "+" used to open the file picker straight away; now it opens a
// small, keyboard-navigable menu of the actions that are actually available here: add files, and
// switch capability. Only real actions appear — nothing decorative. Drag-a-document still works
// (DropZone), and the hidden file input is unchanged, so uploads keep their existing path.
import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { CapabilityIcon, PlusIcon } from './icons'

// Every row's icon sits in the same box, so the icons share a centre line and the labels a left edge.
const ICON_BOX = 'shrink-0 w-[26px] h-[26px] flex items-center justify-center'

type MenuMode = { id: string; label: string; hidden?: boolean }

export function ComposerMenu<M extends MenuMode>({
  modes,
  activeModeId,
  onSelectMode,
  onAddFiles,
  rendering,
}: {
  modes: M[]
  activeModeId: string | null
  onSelectMode: (m: M) => void
  onAddFiles: () => void
  rendering: boolean
}) {
  const [open, setOpen] = useState(false)
  const rootRef = useRef<HTMLDivElement>(null)
  const triggerRef = useRef<HTMLButtonElement>(null)
  const itemsRef = useRef<Array<HTMLButtonElement | null>>([])
  const [focusIndex, setFocusIndex] = useState(0)

  // The actions, in order. The capability switches are real; the general home is the neutral
  // (hidden) mode and is not offered as a switch target.
  const capabilities = modes.filter((m) => !m.hidden)
  const actions: Array<{ key: string; label: string; onRun: () => void; kind: 'file' | 'mode'; modeId?: string }> = [
    {
      key: 'add-files',
      label: rendering ? 'Add an image' : 'Add files',
      kind: 'file',
      onRun: onAddFiles,
    },
    ...capabilities.map((m) => ({
      key: `mode-${m.id}`,
      label: m.label,
      kind: 'mode' as const,
      modeId: m.id,
      onRun: () => onSelectMode(m),
    })),
  ]

  function close(refocus = true) {
    setOpen(false)
    if (refocus) triggerRef.current?.focus()
  }

  function run(onRun: () => void) {
    onRun()
    close()
  }

  // Focus the active item when the menu opens.
  useLayoutEffect(() => {
    if (open) itemsRef.current[focusIndex]?.focus()
  }, [open, focusIndex])

  // Close on a click outside the menu.
  useEffect(() => {
    if (!open) return
    function onDocPointer(e: MouseEvent) {
      if (rootRef.current && !rootRef.current.contains(e.target as Node)) setOpen(false)
    }
    document.addEventListener('mousedown', onDocPointer)
    return () => document.removeEventListener('mousedown', onDocPointer)
  }, [open])

  function openMenu(index = 0) {
    setFocusIndex(index)
    setOpen(true)
  }

  function onTriggerKeyDown(e: React.KeyboardEvent) {
    if (e.key === 'ArrowDown' || e.key === 'Enter' || e.key === ' ') {
      e.preventDefault()
      openMenu(0)
    } else if (e.key === 'ArrowUp') {
      e.preventDefault()
      openMenu(actions.length - 1)
    }
  }

  function onMenuKeyDown(e: React.KeyboardEvent) {
    if (e.key === 'Escape') {
      e.preventDefault()
      close()
    } else if (e.key === 'ArrowDown') {
      e.preventDefault()
      setFocusIndex((i) => (i + 1) % actions.length)
    } else if (e.key === 'ArrowUp') {
      e.preventDefault()
      setFocusIndex((i) => (i - 1 + actions.length) % actions.length)
    } else if (e.key === 'Home') {
      e.preventDefault()
      setFocusIndex(0)
    } else if (e.key === 'End') {
      e.preventDefault()
      setFocusIndex(actions.length - 1)
    } else if (e.key === 'Tab') {
      // Leaving the menu by Tab closes it but lets focus move on naturally.
      setOpen(false)
    }
  }

  return (
    <div className="relative shrink-0" ref={rootRef}>
      <button
        ref={triggerRef}
        type="button"
        data-testid="composer-attach"
        onClick={() => (open ? close() : openMenu(0))}
        onKeyDown={onTriggerKeyDown}
        aria-haspopup="menu"
        aria-expanded={open}
        aria-label="Add to the message"
        title="Add to the message"
        className="w-9 h-9 rounded-md flex items-center justify-center text-ink-3
                   hover:text-ink hover:bg-surface/70 transition-colors duration-250 ease-glide focus-quiet
                   aria-expanded:text-ink aria-expanded:bg-surface/70"
      >
        <PlusIcon size={20} />
      </button>

      {open && (
        <div
          role="menu"
          data-testid="composer-menu"
          aria-label="Add to the message"
          onKeyDown={onMenuKeyDown}
          // Sized to its longest row (w-max): the "+" wrapper it hangs from is only as wide as the
          // button, so without an explicit width the labels would wrap at the minimum width.
          className="absolute bottom-full left-0 mb-2 w-max min-w-[15rem] max-w-[calc(100vw-2rem)] z-20 py-1.5
                     rounded-lg border border-line bg-paper shadow-lift animate-fade-up origin-bottom"
        >
          <button
            ref={(el) => (itemsRef.current[0] = el)}
            role="menuitem"
            tabIndex={focusIndex === 0 ? 0 : -1}
            data-testid="composer-menu-upload"
            onClick={() => run(actions[0].onRun)}
            onMouseEnter={() => setFocusIndex(0)}
            className="w-full flex items-center gap-3 px-3.5 py-2 text-left text-[0.9rem] whitespace-nowrap text-ink-2
                       hover:text-ink hover:bg-surface/60 focus:text-ink focus:bg-surface/60 outline-none"
          >
            <span className={ICON_BOX}><PlusIcon size={18} /></span>
            <span className="flex-1 min-w-0 truncate">{actions[0].label}</span>
          </button>

          {capabilities.length > 0 && (
            <>
              <div className="my-1 border-t border-line" role="separator" />
              <div className="px-3.5 pt-1 pb-1 text-micro uppercase tracking-wide1 text-ink-3 select-none">
                Capability
              </div>
              {capabilities.map((m, i) => {
                const index = i + 1
                const active = activeModeId === m.id
                return (
                  <button
                    key={m.id}
                    ref={(el) => (itemsRef.current[index] = el)}
                    role="menuitemradio"
                    aria-checked={active}
                    tabIndex={focusIndex === index ? 0 : -1}
                    data-testid={`composer-menu-mode-${m.id}`}
                    onClick={() => run(() => onSelectMode(m))}
                    onMouseEnter={() => setFocusIndex(index)}
                    className={`w-full flex items-center gap-3 px-3.5 py-2 text-left text-[0.9rem] whitespace-nowrap outline-none
                      ${active ? 'text-ink' : 'text-ink-2'} hover:text-ink hover:bg-surface/60 focus:text-ink focus:bg-surface/60`}
                  >
                    <span className={ICON_BOX}><CapabilityIcon id={m.id} /></span>
                    <span className="flex-1 min-w-0 truncate">{m.label}</span>
                    {/* Every row reserves the indicator's column, so the menu keeps one width whichever is active. */}
                    <span aria-hidden className={`shrink-0 ml-5 text-caption text-ink-2 ${active ? '' : 'invisible'}`}>Active</span>
                  </button>
                )
              })}
            </>
          )}
        </div>
      )}
    </div>
  )
}
