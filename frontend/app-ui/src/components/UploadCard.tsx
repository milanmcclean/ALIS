// One document upload in the conversation: transfer progress, then sheets appearing as they're read.
// Questions can be asked before it finishes; an answer given early says it was partial.
// It sits with the upload it belongs to (see placeUploads). Once the upload's result is in the conversation,
// that result's compact summary takes over; until then a finished card stays so the user can see what was
// indexed versus only stored.
import { useRef, useState } from 'react'
import { useChat } from '../state/chat'
import { Disclosure } from './Disclosure'
import { formatBytes, isStoredUnreadUpload, sheetCountLabel, stageLabel, transferLabel, unreadSheets, UPLOAD_STORED_UNREAD } from '../lib/uploads'
import type { ActiveUpload } from '../types'

const SHEET_WINDOW = 40

export function UploadCard({ upload }: { upload: ActiveUpload }) {
  const { dismissUpload, startUpload } = useChat()
  const retryRef = useRef<HTMLInputElement>(null)
  const [sheetLimit, setSheetLimit] = useState(SHEET_WINDOW)
  const p = upload.progress
  const sheets = p?.sheets ?? []
  const unread = unreadSheets(sheets)
  const sending = upload.phase === 'sending'
  const failed = upload.phase === 'failed'
  const done = upload.phase === 'done'
  const storedUnread = isStoredUnreadUpload(upload.filename)
  const total = p?.sheets_total ?? 0
  const indexed = p?.sheets_indexed ?? 0
  const fraction = sending ? upload.fraction : total ? (p?.sheets_done ?? 0) / total : (done ? 1 : 0)
  const visibleSheets = sheets.slice(0, sheetLimit)

  async function retrySameFile(file: File) {
    dismissUpload(upload.key)
    await startUpload(file)
  }

  const sheetList = (
    <>
      <ul data-testid="upload-sheets" className="mt-3 flex flex-col gap-1 max-h-44 overflow-y-auto pr-2">
        {visibleSheets.map((s) => (
          <li key={s.page} className="text-caption text-ink-2 flex gap-3">
            <span className="w-14 shrink-0 text-ink">{s.sheet_number}</span>
            <span className="truncate">{s.sheet_title ?? s.sheet_type}</span>
            {s.method === 'ocr' && <span className="text-ink-3 shrink-0">read by OCR</span>}
            {s.state !== 'indexed' && <span className="text-ink-3 shrink-0">{s.state === 'deferred' ? 'deferred' : s.state === 'failed' ? 'failed' : 'not read'}</span>}
          </li>
        ))}
      </ul>
      {sheets.length > sheetLimit && (
        <button
          type="button"
          data-testid="upload-sheets-more"
          onClick={() => setSheetLimit(sheets.length)}
          className="mt-2 label-caps text-ink-3 hover:text-ink focus-quiet"
        >
          Show all {sheets.length} sheets
        </button>
      )}
    </>
  )

  return (
    <div data-testid="upload-card" data-phase={upload.phase} className="border border-line bg-paper-2 rounded-lg px-4 py-3 animate-fade-in">
      <div className="flex items-baseline justify-between gap-4">
        <span className="text-ink text-[0.9rem] truncate">{upload.filename}</span>
        <span className="text-caption text-ink-3 shrink-0">{formatBytes(upload.size)}</span>
      </div>

      {failed ? (
        <div>
          <div className="mt-2 flex items-baseline justify-between gap-4">
            <p role="alert" className="text-caption text-ink-2">{upload.error}</p>
            <button onClick={() => dismissUpload(upload.key)} data-testid="upload-dismiss" className="label-caps text-ink-3 hover:text-ink focus-quiet shrink-0">
              Dismiss
            </button>
          </div>
          <p className="mt-2 text-caption text-ink-3" data-testid="upload-retry-hint">
            Select the same file again to retry. The server keeps only what it already received.
          </p>
          <button
            type="button"
            data-testid="upload-retry"
            onClick={() => retryRef.current?.click()}
            className="mt-2 label-caps text-ink-3 hover:text-ink focus-quiet"
          >
            Choose file to retry
          </button>
          <input
            ref={retryRef}
            type="file"
            className="hidden"
            aria-hidden="true"
            tabIndex={-1}
            onChange={(e) => {
              const file = e.target.files?.[0]
              e.target.value = ''
              if (file) void retrySameFile(file)
            }}
          />
        </div>
      ) : done ? (
        <div className="mt-2 flex items-baseline justify-between gap-4" data-testid="upload-processed">
          <p className="text-caption text-ink-2" aria-live="polite">
            {storedUnread
              ? UPLOAD_STORED_UNREAD
              : total
                ? `${indexed} of ${total} sheet${total === 1 ? '' : 's'} indexed. Uploaded is not the same as fully read.`
                : (p?.summary || 'Processing finished. Indexed sheets are listed below.')}
          </p>
          <button onClick={() => dismissUpload(upload.key)} data-testid="upload-dismiss" className="label-caps text-ink-3 hover:text-ink focus-quiet shrink-0">
            Hide
          </button>
        </div>
      ) : (
        <>
          <div className="mt-3 h-px bg-line relative" role="progressbar" aria-valuemin={0} aria-valuemax={100}
               aria-valuenow={Math.round(fraction * 100)}>
            <div className="absolute inset-y-0 left-0 bg-ink transition-all duration-300" style={{ width: `${Math.round(fraction * 100)}%` }} />
          </div>
          <div className="mt-2 flex items-baseline justify-between gap-4">
            <div aria-live="polite" className="text-caption text-ink-3">
              {sending
                ? transferLabel(upload.fraction, upload.reconnecting)
                : `${stageLabel(p?.stage)} · ${sheetCountLabel(p?.sheets_indexed ?? 0, p?.sheets_total)}`}
            </div>
            {sending && (
              <button onClick={() => dismissUpload(upload.key)} data-testid="upload-cancel" className="label-caps text-ink-3 hover:text-ink focus-quiet shrink-0">
                Cancel
              </button>
            )}
          </div>
        </>
      )}

      {storedUnread && !failed && !done && (
        <p className="mt-2 text-caption text-ink-3" data-testid="upload-stored-unread">{UPLOAD_STORED_UNREAD}</p>
      )}

      {/* While sheets are being read they appear here as they arrive. Once reading has finished the list
          folds behind a disclosure, so a finished upload is a compact status, not a standing list. */}
      {sheets.length > 0 && (done
        ? <Disclosure testid="upload-sheets-disclosure" label="Sheets" summary={`${sheets.length} listed`} className="mt-2">{sheetList}</Disclosure>
        : sheetList)}
      {unread.length > 0 && <p className="mt-2 text-caption text-ink-3">{unread[0].note}</p>}
    </div>
  )
}
