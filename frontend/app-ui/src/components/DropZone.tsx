// Drag-a-document-anywhere. A window-level drop target: drag a document anywhere over the
// app and an elegant dark overlay invites you to drop it; on drop it streams to the
// compute node through the SAME upload flow the composer "+" uses, and sheets appear
// in the conversation as they're read.
//
// The overlay is purely VISUAL (pointer-events-none): the window listeners do
// the work, so there's no focus trap and the "+" attach remains the click/
// keyboard path. Status is announced via aria-live; reduced-motion collapses the
// entrance/pulse via the global contract in index.css.
import { useEffect, useRef, useState } from 'react'
import { useChat } from '../state/chat'
import { isAllowedUpload, isStoredUnreadUpload, UPLOAD_STORED_UNREAD, UPLOAD_TYPES_LABEL } from '../lib/uploads'
import { Mark } from './Logo'

type DropState =
  | { kind: 'idle' }
  | { kind: 'dragging' }
  | { kind: 'accepting'; label: string }
  | { kind: 'error'; label: string }

const dragHasFiles = (e: DragEvent) =>
  Array.from(e.dataTransfer?.types ?? []).includes('Files')

export function DropZone() {
  const { startUpload, mode, modes, setMode } = useChat()
  const [state, setState] = useState<DropState>({ kind: 'idle' })

  // keep the latest chat values reachable from the window listeners without
  // re-binding them on every render (drag fires constantly).
  const ctx = useRef({ startUpload, mode, modes, setMode })
  ctx.current = { startUpload, mode, modes, setMode }

  // dragenter/leave bubble per element; count depth so the overlay only clears
  // when the cursor truly leaves the window.
  const depth = useRef(0)
  const clearTimer = useRef<number | undefined>(undefined)

  function flash(next: DropState, ms = 2600) {
    setState(next)
    window.clearTimeout(clearTimer.current)
    clearTimer.current = window.setTimeout(() => {
      depth.current = 0
      setState({ kind: 'idle' })
    }, ms)
  }

  useEffect(() => {
    function onDragEnter(e: DragEvent) {
      if (!dragHasFiles(e)) return
      e.preventDefault()
      depth.current += 1
      setState((s) => (s.kind === 'accepting' ? s : { kind: 'dragging' }))
    }
    function onDragOver(e: DragEvent) {
      if (!dragHasFiles(e)) return
      e.preventDefault() // required so 'drop' fires instead of the browser opening the file
      if (e.dataTransfer) e.dataTransfer.dropEffect = 'copy'
    }
    function onDragLeave(e: DragEvent) {
      if (!dragHasFiles(e)) return
      depth.current = Math.max(0, depth.current - 1)
      if (depth.current === 0) {
        setState((s) => (s.kind === 'accepting' ? s : { kind: 'idle' }))
      }
    }
    async function onDrop(e: DragEvent) {
      if (!e.dataTransfer) return
      e.preventDefault()
      depth.current = 0
      const files = Array.from(e.dataTransfer.files)
      if (!files.length) return setState({ kind: 'idle' })

      const { startUpload, mode, modes, setMode } = ctx.current

      const docs = files.filter((f) => isAllowedUpload(f.name))
      if (!docs.length) {
        return flash({ kind: 'error', label: `Please drop a ${UPLOAD_TYPES_LABEL} file. ${UPLOAD_STORED_UNREAD}` })
      }
      const unreadNote = docs.some((f) => isStoredUnreadUpload(f.name)) ? ` ${UPLOAD_STORED_UNREAD}` : ''

      const skipped = files.length - docs.length
      const more = skipped ? `  (skipping ${skipped} other file${skipped === 1 ? '' : 's'})` : ''
      setState({ kind: 'accepting', label: `Uploading ${docs[0].name}${more}${unreadNote}` })
      window.clearTimeout(clearTimer.current)

      // Reflect document reading in the header when neutral.
      if (!mode) {
        const planMode = modes.find((m) => m.id === 'document_read')
        if (planMode) setMode(planMode)
      }
      // The conversation shows each upload's progress, so the overlay eases away.
      clearTimer.current = window.setTimeout(() => setState({ kind: 'idle' }), 900)
      for (const file of docs) await startUpload(file) // one at a time, so they share one conversation
    }

    window.addEventListener('dragenter', onDragEnter)
    window.addEventListener('dragover', onDragOver)
    window.addEventListener('dragleave', onDragLeave)
    window.addEventListener('drop', onDrop)
    return () => {
      window.removeEventListener('dragenter', onDragEnter)
      window.removeEventListener('dragover', onDragOver)
      window.removeEventListener('dragleave', onDragLeave)
      window.removeEventListener('drop', onDrop)
      window.clearTimeout(clearTimer.current)
    }
  }, [])

  if (state.kind === 'idle') return null

  const accepting = state.kind === 'accepting'
  const error = state.kind === 'error'

  return (
    <div
      data-testid="drop-overlay"
      className="fixed inset-0 z-[60] flex items-center justify-center animate-fade-in"
      aria-hidden={state.kind === 'dragging'}
    >
      {/* refined dark scrim */}
      <div className="absolute inset-0 bg-black/80 backdrop-blur-[2px]" />

      {/* centered prompt within a dashed frame */}
      <div
        className={`relative mx-6 flex flex-col items-center gap-6 rounded-xl border border-dashed
                    px-16 py-14 text-center
                    ${error ? 'border-line-strong' : 'border-line-strong'}
                    ${accepting ? 'animate-settle' : 'animate-fade-up'}`}
      >
        <div className={accepting || error ? '' : 'animate-drop-pulse'}>
          <Mark width={92} className="text-ink" />
        </div>

        <div aria-live="polite" className="flex flex-col items-center gap-2">
          <p className="text-h2 text-ink">
            {error ? state.label : accepting ? state.label : 'Drop a document set to read'}
          </p>
          <p className="text-caption text-ink-3 tracking-wide1">
            {error
              ? 'The “+” in the composer also attaches files.'
              : accepting
                ? 'Sheets appear in the conversation as they are read…'
                : `${UPLOAD_TYPES_LABEL} · read, extracted, and flagged for your review`}
          </p>
        </div>
      </div>
    </div>
  )
}
