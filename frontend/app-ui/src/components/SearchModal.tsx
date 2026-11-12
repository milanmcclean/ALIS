// The find-your-work search as an ON-DEMAND modal — opened from the sidebar
// "Search" item or ⌘K/Ctrl-K, NOT shown on the landing. It wraps the existing
// FindYourWork panel (input + scope tabs + grouped results + MD watermark) in a
// dark backdrop; Esc or a backdrop click closes it.
import { useEffect, useRef } from 'react'
import { useUi } from '../state/ui'
import { FindYourWork } from './FindYourWork'
import { Modal } from './Modal'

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
    <Modal boxRef={box} testid="search-modal" label="Find across your work" maxW="max-w-[660px]" closeLabel="Close search" onClose={closeSearch}>
      <FindYourWork />
    </Modal>
  )
}
