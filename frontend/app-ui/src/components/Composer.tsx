// The composer — the landing centerpiece. A flat, hairline-framed field that
// eases on focus, an attach "+" (file picker → staged as removable chips) on the
// left, an auto-growing input, and the send affordance. Enter submits;
// Shift+Enter newlines.
//
// The "+" stages files as removable chips, then on submit streams each to the
// compute node. A message sent with them waits until the document is searchable. The
// same upload path also backs drag-a-document-anywhere (see DropZone).
import { useEffect, useRef, useState } from 'react'
import { useChat } from '../state/chat'
import { api } from '../api/client'
import { isAllowedUpload, isStoredUnreadUpload, UPLOAD_ACCEPT, UPLOAD_STORED_UNREAD, UPLOAD_TYPES_LABEL } from '../lib/uploads'
import { CloseIcon } from './icons'
import { ComposerMenu } from './ComposerMenu'
import { ComputeStatus } from './ComputeStatus'
import { ModelPicker } from './ModelPicker'

// The composer placeholder follows the selected capability (neutral → generic).
const PLACEHOLDERS: Record<string, string> = {
  general_assist: 'Write a message…',
  document_read: 'Describe what to read, or drop a document set…',
  checklist_draft: 'Ask about these documents…',
  knowledge_qa: 'Ask the private corpus…',
  research: 'What should I research?',
  rendering_refinement: 'Describe the image refinement…',
  plan_review: 'Add a note about this drawing set, or run the review from the panel…',
}

export function Composer() {
  const { send, busy, draft, setDraft, composerRef, mode, startUpload, modesError, modes, selectMode } = useChat()
  const placeholder = (mode && PLACEHOLDERS[mode.id]) || 'Write a message…'
  const text = draft
  const setText = setDraft
  const [files, setFiles] = useState<File[]>([])
  const [uploading, setUploading] = useState(false)
  const [notice, setNotice] = useState<string | null>(null)
  const isRendering = mode?.id === 'rendering_refinement'
  // A question sent with an upload waits for the document, so it needs the newest send and busy state.
  const latest = useRef({ send, busy })
  useEffect(() => {
    latest.current = { send, busy }
  })
  const fileInputRef = useRef<HTMLInputElement>(null)

  async function submit() {
    const v = text.trim()
    if ((!v && !files.length) || busy || uploading) return
    let paths: string[] | undefined
    if (files.length && !isRendering) {
      const docs = files.filter((f) => isAllowedUpload(f.name))
      if (docs.length < files.length) {
        setNotice(`Only ${UPLOAD_TYPES_LABEL} files can be read. ${UPLOAD_STORED_UNREAD}`)
        return
      }
      setNotice(docs.some((f) => isStoredUnreadUpload(f.name)) ? UPLOAD_STORED_UNREAD : null)
      setUploading(true)
      let last: { conversationId: string; firstSheet: Promise<boolean> } | null = null
      for (const f of docs) last = (await startUpload(f)) ?? last
      setUploading(false)
      if (!last) return // the card says why; the question and files stay here to try again
      setFiles([])
      if (v) {
        setText('')
        setNotice(`Queued until the first sheet is readable: ${v}`)
        const ready = await last.firstSheet
        if (!ready) {
          // The document never produced a readable sheet (failed/unreadable/lost touch — the upload card says
          // why). Do NOT answer the question grounded on a session whose document did not index; keep the
          // question so the user can retry or ask without the document.
          setText(v)
          setNotice('The attached document couldn’t be read, so your question wasn’t sent. Retry, or send it without the document.')
          return
        }
        while (latest.current.busy) await new Promise((r) => setTimeout(r, 400))
        setNotice(null)
        await latest.current.send(v, undefined, undefined, last.conversationId)
      }
      return
    }
    // a source image for refinement, sent to the compute node
    if (files.length) {
      setUploading(true)
      try {
        const ups = await Promise.all(files.map((f) => api.upload(f)))
        paths = ups.map((u) => u.path)
      } catch (e) {
        setUploading(false)
        setNotice(e instanceof Error && e.message ? e.message : 'That image could not be uploaded.')
        return
      }
      setUploading(false)
    }
    setText('')
    setFiles([])
    await send(v, paths)
  }

  function onKeyDown(e: React.KeyboardEvent<HTMLTextAreaElement>) {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault()
      submit()
    }
  }

  function onPick(e: React.ChangeEvent<HTMLInputElement>) {
    const picked = Array.from(e.target.files ?? [])
    const allowed = isRendering ? picked : picked.filter((f) => isAllowedUpload(f.name))
    if (!isRendering && allowed.length < picked.length) {
      setNotice(`Only ${UPLOAD_TYPES_LABEL} files can be read. ${UPLOAD_STORED_UNREAD}`)
    } else if (!isRendering && allowed.some((f) => isStoredUnreadUpload(f.name))) {
      setNotice(UPLOAD_STORED_UNREAD)
    }
    if (allowed.length) setFiles((f) => [...f, ...allowed])
    e.target.value = '' // allow re-picking the same file
  }

  return (
    <div className="shrink-0 px-4 md:px-10 py-6">
      <div className="max-w-reading mx-auto">
        {/* staged attachments */}
        {files.length > 0 && (
          <div className="mb-2.5 flex flex-wrap gap-2 animate-fade-in">
            {files.map((f, i) => (
              <span
                key={`${f.name}-${i}`}
                className="inline-flex items-center gap-2 pl-3 pr-1.5 py-1 rounded-full border border-line bg-paper-2 text-caption text-ink-2"
              >
                <span className="truncate max-w-[200px]">{f.name}</span>
                <button
                  onClick={() => setFiles((fs) => fs.filter((_, j) => j !== i))}
                  title={`Remove ${f.name}`}
                  aria-label={`Remove ${f.name}`}
                  className="text-ink-3 hover:text-ink rounded-full focus-quiet"
                >
                  <CloseIcon size={13} />
                </button>
              </span>
            ))}
          </div>
        )}

        <div
          className="flex items-end gap-2.5 border border-line bg-paper px-3.5 py-3 rounded-lg
                     transition-all duration-350 ease-glide
                     focus-within:border-ink focus-within:shadow-lift"
        >
          {/* "+" action menu — add files, switch capability (real actions only) */}
          <ComposerMenu
            modes={modes}
            activeModeId={mode?.id ?? null}
            onSelectMode={selectMode}
            onAddFiles={() => fileInputRef.current?.click()}
            rendering={isRendering}
          />
          <input ref={fileInputRef} type="file" multiple accept={isRendering ? undefined : UPLOAD_ACCEPT} className="hidden" data-testid="composer-file" aria-hidden="true" tabIndex={-1} onChange={onPick} />

          <textarea
            ref={composerRef}
            value={text}
            onChange={(e) => setText(e.target.value)}
            onKeyDown={onKeyDown}
            rows={1}
            placeholder={placeholder}
            aria-label="Message"
            className="flex-1 resize-none bg-transparent text-ink text-[0.98rem] leading-relaxed
                       placeholder:text-ink-3 outline-none max-h-44 py-1.5"
          />
          <button
            onClick={submit}
            disabled={busy || uploading || Boolean(modesError) || (!text.trim() && !files.length)}
            className="h-8 px-5 rounded-md bg-ink text-paper text-micro uppercase tracking-wide2
                       transition-all duration-250 ease-glide hover:bg-white hover:-translate-y-px
                       disabled:opacity-30 disabled:translate-y-0 disabled:hover:bg-ink focus-quiet"
          >
            {uploading ? 'Uploading' : busy ? 'Sending' : 'Send'}
          </button>
        </div>
        {(notice || modesError) && (
          <div role="alert" className="mt-2.5 text-caption text-ink-2">{notice || modesError}</div>
        )}
        <div className="mt-2 flex items-center gap-3">
          <div className="flex-1 min-w-0">
            <ComputeStatus />
            <div className="text-micro text-ink-3 tracking-wide1">
              Assist, not certify · results are flagged for your review when judgement is required.
            </div>
          </div>
          <ModelPicker />
        </div>
      </div>
    </div>
  )
}
