// The find-your-work search as an ON-DEMAND modal — opened from the sidebar
// "Search" item or ⌘K/Ctrl-K, NOT shown on the landing. It wraps the existing
// FindYourWork panel (input + scope tabs + grouped results + MD watermark) in a
// dark backdrop; Esc or a backdrop click closes it.
import { useEffect, useRef } from 'react'
import { useUi } from '../state/ui'
import { FindYourWork } from './FindYourWork'
import { CloseIcon } from './icons'

export function SearchModal() {
  const { searchOpen, closeSearch } = useUi()
  const box = useRef<HTMLDivElement>(null)

  useEffect(() => {
    function onKey(e: KeyboardEvent) {
      if (e.key === 'Escape') {
        closeSearch()
        return
      }
      if (e.key !== 'Tab' || !box.current) return
      const nodes = [...box.current.querySelectorAll<HTMLElement>('button, [href], input, textarea, select, [tabindex]:not([tabindex="-1"])')]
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
    if (searchOpen) window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [searchOpen, closeSearch])

  if (!searchOpen) return null

  return (
    <div ref={box} data-testid="search-modal" role="dialog" aria-modal="true" aria-label="Find across your work" className="fixed inset-0 z-50 flex items-start justify-center px-4 pt-[12vh]">
      <div className="absolute inset-0 bg-black/60 backdrop-blur-[2px] animate-fade-in" onClick={closeSearch} />
      <div className="relative w-full max-w-[660px] animate-settle">
        <FindYourWork />
        <button
          onClick={closeSearch}
          title="Close"
          aria-label="Close search"
          className="absolute top-4 right-4 z-20 w-7 h-7 rounded-md flex items-center justify-center
                     text-ink-3 hover:text-ink hover:bg-surface/70 transition-colors duration-250 ease-glide focus-quiet"
        >
          <CloseIcon />
        </button>
      </div>
    </div>
  )
}
