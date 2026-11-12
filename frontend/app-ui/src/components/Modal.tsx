// Shared modal shell for the on-demand dialogs (Connectors, Account, Review queue,
// Search). One viewport-bounded pattern so tall dialogs fit-and-scroll instead of
// clipping at the bottom: the overlay is top-aligned with padding, the shell is
// capped at the viewport height and only its body scrolls, and the close button is
// pinned to the shell so it never scrolls out of reach. Styling (backdrop, card,
// close affordance, animation) is unchanged from the hand-rolled shells it replaces.
import type { ReactNode, RefObject } from 'react'
import { CloseIcon } from './icons'

export function Modal({
  boxRef,
  testid,
  label,
  maxW,
  rounded = 'rounded-xl',
  closeLabel,
  onClose,
  children,
}: {
  boxRef: RefObject<HTMLDivElement>
  testid: string
  label: string
  maxW: string            // e.g. 'max-w-[640px]'
  rounded?: string        // match the inner card's corner radius for a clean scroll clip
  closeLabel: string      // e.g. 'Close connectors'
  onClose: () => void
  children: ReactNode
}) {
  return (
    <div
      ref={boxRef}
      data-testid={testid}
      role="dialog"
      aria-modal="true"
      aria-label={label}
      className="fixed inset-0 z-50 flex items-start justify-center overflow-y-auto px-4 py-[6vh]"
    >
      <div className="absolute inset-0 bg-black/60 backdrop-blur-[2px] animate-fade-in" onClick={onClose} />
      <div data-testid="modal-shell" className={`relative w-full ${maxW} overflow-hidden ${rounded} animate-settle`}>
        {/* The body carries the viewport cap and is the sole scroll container, so tall dialogs
            fit-and-scroll instead of clipping. (An explicit max-height avoids the percentage
            flex-basis trap, where a 0% basis against a max-height-only parent resolves to the
            content height and overflows the shell.) The close button stays pinned to the shell. */}
        <div data-testid="modal-body" className="max-h-[calc(100dvh-12vh)] overflow-y-auto overscroll-contain">
          {children}
        </div>
        <button
          onClick={onClose}
          title="Close"
          aria-label={closeLabel}
          className="absolute top-4 right-4 z-20 w-7 h-7 rounded-md flex items-center justify-center
                     text-ink-3 hover:text-ink hover:bg-surface/70 transition-colors duration-250 ease-glide focus-quiet"
        >
          <CloseIcon />
        </button>
      </div>
    </div>
  )
}
