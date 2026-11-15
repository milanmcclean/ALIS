// A quiet one-line summary that opens to its detail: used wherever something must stay available without
// occupying the conversation (an answer's sources, an upload's sheets, a review decision's record).
// A real button with aria-expanded/aria-controls, so it works from the keyboard and is announced. The detail
// stays mounted while closed, so nothing typed or chosen inside it is lost by collapsing.
import { useId, useState, type ReactNode } from 'react'
import { CaretIcon } from './icons'

export function Disclosure({
  label, summary, testid, children, className = '', open: controlled, onToggle,
}: {
  label: string
  summary?: ReactNode
  testid?: string
  children: ReactNode
  className?: string
  open?: boolean
  onToggle?: () => void
}) {
  const [own, setOwn] = useState(false)
  const open = controlled ?? own
  const id = useId()
  return (
    <div data-testid={testid} className={className}>
      <button
        type="button"
        onClick={onToggle ?? (() => setOwn((v) => !v))}
        aria-expanded={open}
        aria-controls={id}
        data-testid={testid ? `${testid}-toggle` : undefined}
        className="group max-w-full flex items-baseline gap-2 text-left text-caption text-ink-3 hover:text-ink-2 rounded-sm transition-colors duration-250 ease-glide focus-quiet"
      >
        <span className="self-center"><CaretIcon open={open} /></span>
        <span className="label-caps shrink-0 group-hover:text-ink-2">{label}</span>
        {summary && <span className="min-w-0 truncate">{summary}</span>}
      </button>
      <div id={id} hidden={!open} className="mt-3">
        {children}
      </div>
    </div>
  )
}
