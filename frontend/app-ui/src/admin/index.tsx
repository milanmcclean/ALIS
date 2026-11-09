// The console's entry point. The main UI loads this only when the signed-in account's session offers it, and
// passes in a slot to render into. It has its own React root, so the two bundles share nothing but the page.
import { useState } from 'react'
import { createPortal } from 'react-dom'
import { createRoot } from 'react-dom/client'
import { AdminConsole } from './AdminConsole'
import { setTokenSource } from './client'
import css from './console.css?inline'

function Launcher() {
  const [open, setOpen] = useState(false)
  return (
    <>
      <button
        onClick={() => setOpen(true)}
        title="Admin · Dev console"
        aria-label="Admin · Dev console"
        className="w-9 h-9 rounded-md flex items-center justify-center text-ink-2
                   hover:text-ink hover:bg-surface/70 transition-colors duration-250 ease-glide focus-quiet"
      >
        <svg width={20} height={20} viewBox="0 0 24 24" fill="none" stroke="currentColor"
          strokeWidth={1.1} strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
          <circle cx="12" cy="12" r="3" />
          <path d="M12 2.5v3M12 18.5v3M21.5 12h-3M5.5 12h-3M18.7 5.3l-2.1 2.1M7.4 16.6l-2.1 2.1M18.7 18.7l-2.1-2.1M7.4 7.4 5.3 5.3" />
        </svg>
      </button>
      {open && createPortal(<AdminConsole onClose={() => setOpen(false)} />, document.body)}
    </>
  )
}

export function mount(slot: HTMLElement, opts: { token: () => string | null }) {
  setTokenSource(opts.token)
  const style = document.createElement('style')
  style.textContent = css
  document.head.appendChild(style)
  const root = createRoot(slot)
  root.render(<Launcher />)
  return () => {
    root.unmount()
    style.remove()
  }
}
