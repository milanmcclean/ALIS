// Distinct entry view per capability, shown when a capability is selected and no
// conversation is open yet. Each is purpose-built and only as "real" as the
// backend supports today: Document Extraction is fully functional (real parser);
// Checklist Drafting runs a chosen checklist against the conversation's documents;
// Grounded Q&A and Image Refinement build the real UI but mark the
// Spark-gated parts honestly (no fabricated archive results / images).
//
// The neutral home (no mode) IS the general assistant — it renders <Landing/>.
// general_assist is no longer a sidebar capability; it survives only as the
// home's routing target, so a restored general-assist conversation also lands
// on <Landing/> here.
import { useCallback, useEffect, useId, useRef, useState } from 'react'
import { useChat } from '../state/chat'
import { useAuth } from '../state/auth'
import { api } from '../api/client'
import {
  CHECKLIST_MODE, PLAN_REVIEW_MODE, checklistBlocker, checklistInstruction, chosenChecklist, conversationHasDocuments, readingDocuments,
  loadDismissedExamples, saveDismissedExamples, visibleChecklists, onlyExamples,
} from '../lib/checklists'
import { PLAN_REVIEW_MAX_SHEETS } from '../lib/plan-review'
import type { ChecklistListing } from '../types'
import { isAllowedUpload, isStoredUnreadUpload, UPLOAD_ACCEPT, UPLOAD_STORED_UNREAD, UPLOAD_TYPES_LABEL } from '../lib/uploads'
import { Landing } from './Landing'
import { ArchBackground } from './ArchBackground'
import { Starters } from './Starters'
import { CapabilityIcon, CaretIcon } from './icons'

export function CapabilityHome() {
  const { mode } = useChat()
  // neutral home (or a restored general-assist thread) → the clean general chat
  // home: personalized greeting + suggestion cards + composer
  if (!mode || mode.id === 'general_assist') return <Landing />

  return (
    <div className="relative flex-1 overflow-y-auto">
      <ArchBackground />
      <div
        key={mode.id}
        className="relative z-10 min-h-full flex flex-col items-center justify-center px-8 py-16 animate-fade-up"
      >
        <div className="w-full max-w-[640px] flex flex-col items-center text-center">
          <div className="text-ink-2 mb-5 [&_svg]:w-10 [&_svg]:h-10">
            <CapabilityIcon id={mode.id} />
          </div>
          <h1 className="text-h1 text-ink">{mode.label}</h1>
          <p className="mt-2 text-body text-ink-2">{mode.blurb}</p>

          <div className="mt-9 w-full">
            {mode.id === 'document_read' && <ExtractionEntry />}
            {mode.id === 'checklist_draft' && <ChecklistEntry />}
            {mode.id === PLAN_REVIEW_MODE && <PlanReviewEntry />}
            {mode.id === 'knowledge_qa' && <KnowledgeEntry />}
            {mode.id === 'research' && <ResearchEntry />}
            {mode.id === 'rendering_refinement' && <RenderingEntry />}
          </div>
        </div>
      </div>
    </div>
  )
}

// ── Document Extraction — upload-first ──────────────────────
function ExtractionEntry() {
  const { startUpload } = useChat()
  const inputRef = useRef<HTMLInputElement>(null)
  const [working, setWorking] = useState(false)
  const [error, setError] = useState<string | null>(null)

  async function onFile(file: File) {
    setError(null)
    if (!isAllowedUpload(file.name)) {
      setError(`Please choose a ${UPLOAD_TYPES_LABEL} file. ${UPLOAD_STORED_UNREAD}`)
      return
    }
    if (isStoredUnreadUpload(file.name)) setError(UPLOAD_STORED_UNREAD)
    setWorking(true)
    try {
      await startUpload(file) // progress and any refusal show in the conversation
    } finally {
      setWorking(false)
    }
  }

  return (
    <div className="flex flex-col items-center gap-4">
      <button
        onClick={() => inputRef.current?.click()}
        disabled={working}
        className="group w-full rounded-xl border border-dashed border-line-strong bg-paper-2/40
                   px-8 py-12 flex flex-col items-center gap-3 transition-all duration-300 ease-glide
                   hover:bg-paper-2/70 hover:border-ink-3 disabled:opacity-60 focus-quiet"
      >
        <span className="text-ink [&_svg]:w-7 [&_svg]:h-7">
          <CapabilityIcon id="document_read" />
        </span>
        <span className="text-h2 text-ink">{working ? 'Uploading…' : 'Drop a document set, or browse'}</span>
        <span className="text-caption text-ink-3">
          {UPLOAD_TYPES_LABEL} · sheets appear as they are read. {UPLOAD_STORED_UNREAD}
        </span>
      </button>
      <input
        ref={inputRef}
        type="file"
        accept={UPLOAD_ACCEPT}
        className="hidden"
        onChange={(e) => {
          const f = e.target.files?.[0]
          e.target.value = ''
          if (f) onFile(f)
        }}
      />
      {error && <div className="text-caption text-[#e6a8a8]">{error}</div>}
      <p className="text-caption text-ink-3">
        Or describe what to read in the composer below — you can drag a PDF anywhere too.
      </p>
    </div>
  )
}

// The setup of the capability whose conversation is open, as one compact control in the header. It is the
// same panel the capability starts from, reopened on demand: never appended to the conversation.
export function CapabilitySetup() {
  const { mode, messages, workspaceUploads } = useChat()
  if (messages.length === 0 && workspaceUploads.length === 0) return null // the entry view is the setup
  if (mode?.id === CHECKLIST_MODE) return <ChecklistEntry inHeader />
  if (mode?.id === PLAN_REVIEW_MODE) return <PlanReviewEntry inHeader />
  return null
}

// ── Plan Review — upload the plan, run the review; reopened from the header of its conversation ──
export function PlanReviewEntry({ inHeader = false }: { inHeader?: boolean } = {}) {
  const { send, busy, messages, workspaceUploads, currentId, startUpload } = useChat()
  const inputRef = useRef<HTMLInputElement>(null)
  const [error, setError] = useState<string | null>(null)
  const hasDocuments = conversationHasDocuments(messages)
  const reading = readingDocuments(workspaceUploads, currentId)
  const blocker = !hasDocuments ? 'Upload the plan first.' : reading ? 'The plan is still being read.' : null
  const setup = useSetupPanel()
  const summary = blocker ?? 'Plan uploaded · ready to review'

  async function onFile(file: File) {
    setError(null)
    if (!/\.pdf$/i.test(file.name)) {
      setError('Plan review reads PDF drawings. Please choose a PDF.')
      return
    }
    setup.close() // the upload's progress shows in the conversation
    await startUpload(file)
  }

  const panel = (
    <div data-testid="plan-review-entry" className="w-full text-left flex flex-col gap-5">
      <HonestNote>
        Reads up to {PLAN_REVIEW_MAX_SHEETS} sheets and flags possible problems: counts that don't add up, notes that
        contradict each other, heights outside the usual range, code names that are out of date, and what the vision
        model can point to and confirm on a second look. Sheets past that cap are skipped and listed. A finding on a
        scanned sheet may be tied to the sheet only, not a precise spot. It's a list for you to check, not a ruling, and
        it doesn't check against building codes.
      </HonestNote>
      <div className="flex flex-wrap items-center gap-3">
        <button onClick={() => inputRef.current?.click()} data-testid="plan-review-upload"
          className="h-10 px-4 rounded-md border border-line text-caption text-ink hover:bg-surface/60 transition-colors focus-quiet">
          {hasDocuments ? 'Add another PDF' : 'Upload the plan (PDF)'}
        </button>
        <button
          onClick={() => { setup.close(); void send("Review this conversation's plan.", undefined, PLAN_REVIEW_MODE, undefined, { run_review: true }) }}
          disabled={!!blocker || busy}
          data-testid="plan-review-run"
          className="h-10 px-4 rounded-md bg-ink text-paper text-caption disabled:opacity-40 transition-opacity focus-quiet"
        >
          Review the plan
        </button>
        {blocker && <span className="text-caption text-ink-3">{blocker}</span>}
      </div>
      <input ref={inputRef} type="file" accept=".pdf,application/pdf" className="hidden" data-testid="plan-review-file"
        onChange={(e) => {
          const f = e.target.files?.[0]
          e.target.value = ''
          if (f) onFile(f)
        }} />
      {error && <div role="alert" className="text-caption text-[#e6a8a8]">{error}</div>}
    </div>
  )

  if (!inHeader) return panel
  return (
    <SetupControl testid="plan-review-setup" label="Plan Review setup" summary={summary} panel={setup}>
      {panel}
    </SetupControl>
  )
}

// ── Checklist Drafting — choose a checklist, use the conversation's documents, run ──
// Reopened from the header of a conversation in this capability, to run one against what's been uploaded.
export function ChecklistEntry({ inHeader = false }: { inHeader?: boolean } = {}) {
  const { send, busy, messages, workspaceUploads, currentId, startUpload, checklistId, setChecklistId } = useChat()
  const { user } = useAuth()
  const inputRef = useRef<HTMLInputElement>(null)
  const [listing, setListing] = useState<ChecklistListing | null>(null)
  const [listError, setListError] = useState<string | null>(null)
  const [uploadError, setUploadError] = useState<string | null>(null)
  const [withNote, setWithNote] = useState(false)
  const [dismissed, setDismissed] = useState<string[]>([])

  useEffect(() => {
    let current = true
    api.checklists()
      .then((r) => { if (current) setListing(r) })
      .catch((e) => { if (current) setListError(e instanceof Error ? e.message : 'The checklists could not be loaded.') })
    return () => { current = false }
  }, [])

  // Per-user example dismissals, loaded when the account is known (role-isolated, persistent on this device).
  useEffect(() => { setDismissed(loadDismissedExamples(user?.username)) }, [user?.username])

  function dismissExample(id: string) {
    const next = Array.from(new Set([...dismissed, id]))
    setDismissed(next)
    saveDismissedExamples(user?.username, next)
    if (checklistId === id) setChecklistId(null)   // never leave a dismissed example selected
  }

  const allList = listing?.checklists ?? []
  const list = visibleChecklists(allList, dismissed)   // a real checklist is never hidden; dismissed examples are
  const checklist = chosenChecklist(list, checklistId)
  const hasDocuments = conversationHasDocuments(messages)
  const reading = readingDocuments(workspaceUploads, currentId)
  const blocker = checklistBlocker({ checklist, hasDocuments, reading })
  const setup = useSetupPanel()
  const summary = `${checklist ? checklist.title : 'No checklist chosen'} · ${hasDocuments ? "using this conversation's documents" : 'no documents yet'}`

  async function onFile(file: File) {
    setUploadError(null)
    if (!isAllowedUpload(file.name)) {
      setUploadError(`Please choose a ${UPLOAD_TYPES_LABEL} file. ${UPLOAD_STORED_UNREAD}`)
      return
    }
    if (isStoredUnreadUpload(file.name)) setUploadError(UPLOAD_STORED_UNREAD)
    else setup.close()
    await startUpload(file) // progress and any refusal show in the conversation
  }

  async function run() {
    if (!checklist || blocker) return
    setup.close() // the result is what to look at next
    await send(checklistInstruction(checklist), undefined, CHECKLIST_MODE, undefined, {
      checklist_id: checklist.checklist_id,
      draft_narrative: withNote,
    })
  }

  const panel = (
    <div data-testid="checklist-entry" className="w-full text-left flex flex-col gap-5">
      <HonestNote>
        Finds what a checklist asks for in the documents' extracted sheets and fields, and reports anything it can't
        find as missing. Every result goes to review. Real checklists are deployment data, added per organization.
      </HonestNote>

      <div>
        <div className="label-caps mb-2">Checklist</div>
        {listError && <p role="alert" className="text-caption text-ink-2">{listError}</p>}
        {listing && list.length === 0 && (
          <p className="text-caption text-ink-2">No checklists are available on this system.</p>
        )}
        <div className="flex flex-col gap-2">
          {list.map((c) => {
            const on = c.checklist_id === checklist?.checklist_id
            return (
              <div key={c.checklist_id} className="flex flex-col sm:flex-row items-stretch gap-2">
                <button
                  onClick={() => setChecklistId(c.checklist_id)}
                  aria-pressed={on}
                  className={`flex-1 text-left rounded-lg border px-4 py-3 transition-all duration-250 ease-glide focus-quiet
                    ${on ? 'border-ink bg-surface' : 'border-line bg-paper-2/50 hover:bg-paper-2 hover:border-line-strong'}`}
                >
                  <span className="flex flex-wrap items-center gap-x-2 gap-y-1">
                    <span className="text-[0.9rem] text-ink">{c.title}</span>
                    {c.example && (
                      <span className="label-caps text-ink-3 border border-line rounded-full px-2 py-0.5 !tracking-wide1">
                        Example
                      </span>
                    )}
                  </span>
                  <span className="block mt-0.5 text-caption text-ink-3">
                    {c.requirements} requirement{c.requirements === 1 ? '' : 's'}{c.description ? ` · ${c.description}` : ''}
                  </span>
                </button>
                {c.example && (
                  <button
                    data-testid={`dismiss-example-${c.checklist_id}`}
                    onClick={() => dismissExample(c.checklist_id)}
                    aria-label={`Dismiss the ${c.title} example`}
                    className="shrink-0 self-end sm:self-auto px-3 py-1.5 sm:py-0 rounded-lg border border-line text-caption text-ink-3 hover:text-ink hover:border-line-strong transition-colors focus-quiet"
                  >
                    Dismiss
                  </button>
                )}
              </div>
            )
          })}
        </div>
        {listing && list.length > 0 && onlyExamples(list) && !checklist && (
          <p className="mt-2 text-caption text-ink-3" data-testid="start-without-example">
            These are examples, not your organization's checklists. You can start without one — upload documents and
            use the other tools — or dismiss them.
          </p>
        )}
        {(listing?.errors?.length ?? 0) > 0 && (
          <p className="mt-2 text-caption text-ink-3">
            {listing?.errors?.length} checklist file{listing?.errors?.length === 1 ? '' : 's'} couldn't be loaded. The
            service log says why.
          </p>
        )}
      </div>

      <div>
        <div className="label-caps mb-2">Documents</div>
        <div className="flex items-center gap-3">
          <button
            onClick={() => inputRef.current?.click()}
            className="h-10 px-4 rounded-md border border-line text-caption text-ink-2 hover:text-ink hover:border-line-strong transition-colors focus-quiet"
          >
            {hasDocuments ? 'Add another document' : 'Upload documents'}
          </button>
          <span className="text-caption text-ink-3">
            {hasDocuments ? "Using this conversation's uploaded documents." : `${UPLOAD_TYPES_LABEL}, or drop them anywhere.`}
          </span>
        </div>
        <input
          ref={inputRef}
          type="file"
          accept={UPLOAD_ACCEPT}
          className="hidden"
          onChange={(e) => {
            const f = e.target.files?.[0]
            e.target.value = ''
            if (f) onFile(f)
          }}
        />
        {uploadError && <div className="mt-2 text-caption text-[#e6a8a8]">{uploadError}</div>}
      </div>

      <div className="flex flex-wrap items-center gap-3 pt-1">
        <button
          onClick={run}
          disabled={busy || Boolean(blocker)}
          className="h-10 px-6 rounded-md bg-ink text-paper text-micro uppercase tracking-wide2
                     transition-all duration-250 ease-glide hover:bg-white disabled:opacity-40 focus-quiet"
        >
          {busy ? 'Checking…' : 'Run checklist'}
        </button>
        <button
          onClick={() => setWithNote((v) => !v)}
          aria-pressed={withNote}
          className={`px-3 py-1.5 rounded-full border text-caption transition-colors duration-200 ease-glide focus-quiet
            ${withNote ? 'border-ink bg-surface text-ink' : 'border-line text-ink-2 hover:text-ink hover:border-line-strong'}`}
        >
          Also draft a note
        </button>
        {blocker && <span className="text-caption text-ink-3">{blocker}</span>}
      </div>
    </div>
  )

  if (!inHeader) return panel
  return (
    <SetupControl testid="checklist-setup" label="Checklist Drafting setup" summary={summary} panel={setup}>
      {panel}
    </SetupControl>
  )
}

// ── Grounded Q&A — archive query (RAG Spark-gated) + general model Q&A ───────
function KnowledgeEntry() {
  return (
    <div className="w-full flex flex-col items-center gap-5">
      <HonestNote>
        Answers come from the organization's archive, with the documents they came from. If nothing there answers
        the question, it says so rather than guess.
      </HonestNote>
      <Starters surface="knowledge_qa" heading="Try asking" layout="list" />
    </div>
  )
}

// ── Research — open-ended synthesis ──────────────────────────────────────────
function ResearchEntry() {
  return (
    <div className="w-full flex flex-col gap-4">
      <p className="text-caption text-ink-3" data-testid="research-web-disabled">
        This compares documents in the organization's archive. Web search is not enabled here, and placeholder web results are not shown as current research.
      </p>
      <Starters surface="research" heading="Start a line of research" layout="list" />
    </div>
  )
}

// ── Image Refinement — image-oriented, generation Spark-gated ─────────────
function RenderingEntry() {
  const { send, busy, draft, setDraft } = useChat()
  const inputRef = useRef<HTMLInputElement>(null)
  const [file, setFile] = useState<File | null>(null)
  const [preview, setPreview] = useState<string | null>(null)
  const [working, setWorking] = useState(false)

  const [refinement, setRefinement] = useState('photoreal')

  function pick(f: File) {
    setFile(f)
    setPreview(URL.createObjectURL(f))
  }

  async function sendRefine() {
    if (!file) return
    setWorking(true)
    try {
      const up = await api.upload(file)
      const instruction = draft.trim() || 'Refine this rendering.'
      setDraft('')
      await send(instruction, [up.path], 'rendering_refinement', undefined, { refinement_type: refinement })
    } finally {
      setWorking(false)
    }
  }

  return (
    <div className="w-full flex flex-col items-center gap-5">
      <HonestNote>
        Runs on the local image model, and takes about a minute. Every image it makes is generated, and flagged for a
        person to review.
      </HonestNote>

      {!preview ? (
        <button
          onClick={() => inputRef.current?.click()}
          className="group w-full rounded-xl border border-dashed border-line-strong bg-paper-2/40
                     px-8 py-12 flex flex-col items-center gap-3 transition-all duration-300 ease-glide
                     hover:bg-paper-2/70 hover:border-ink-3 focus-quiet"
        >
          <span className="text-ink [&_svg]:w-7 [&_svg]:h-7">
            <CapabilityIcon id="rendering_refinement" />
          </span>
          <span className="text-h2 text-ink">Choose an image to refine</span>
          <span className="text-caption text-ink-3">PNG, JPG or TIFF · then describe the refinement below</span>
        </button>
      ) : (
        <div className="w-full flex flex-col items-center gap-3">
          <img src={preview} alt={file?.name} className="max-h-56 rounded-lg border border-line" />
          <div className="flex items-center gap-3">
            <span className="text-caption text-ink-3 truncate max-w-[260px]">{file?.name}</span>
            <button
              onClick={() => { setFile(null); setPreview(null) }}
              className="text-caption text-ink-3 hover:text-ink focus-quiet"
            >
              Remove
            </button>
          </div>
          <label className="flex items-center gap-3 text-caption text-ink-3">
            Refinement
            <select
              value={refinement}
              onChange={(e) => setRefinement(e.target.value)}
              data-testid="refinement-type"
              className="h-9 pl-3 pr-9 rounded-md bg-paper-2 border border-line text-caption text-ink focus-quiet select-field"
            >
              <option value="photoreal">Photoreal</option>
              <option value="relight">Relight</option>
              <option value="material_change">Change materials</option>
              <option value="upscale">Upscale</option>
            </select>
          </label>
          <button
            onClick={sendRefine}
            disabled={busy || working}
            className="h-10 px-6 rounded-md bg-ink text-paper text-micro uppercase tracking-wide2
                       transition-all duration-250 ease-glide hover:bg-white disabled:opacity-40 focus-quiet"
          >
            {working || busy ? 'Working…' : 'Refine this image'}
          </button>
          <span className="text-caption text-ink-3">
            Uses your description from the composer below (or a default).
          </span>
        </div>
      )}
      <input
        ref={inputRef}
        type="file"
        accept="image/*"
        className="hidden"
        onChange={(e) => {
          const f = e.target.files?.[0]
          e.target.value = ''
          if (f) pick(f)
        }}
      />

      <AddonSignpost />
    </div>
  )
}

// A clearly-DISABLED "coming soon" signpost for the future rendering/visualization
// add-on (D5 / Omniverse / external renderers via handoff/export). Wired to nothing;
// rendered as an informational note (role="note", aria-disabled) — NOT a dead button.
function AddonSignpost() {
  return (
    <div
      role="note"
      aria-disabled="true"
      aria-label="Rendering and visualization tools — coming soon, a future add-on"
      className="w-full mt-1 rounded-xl border border-dashed border-line bg-paper-2/30 px-5 py-4
                 flex items-center gap-4 opacity-60 select-none cursor-not-allowed"
    >
      <span className="shrink-0 text-ink-3 [&_svg]:w-6 [&_svg]:h-6" aria-hidden="true">
        <CapabilityIcon id="rendering_refinement" />
      </span>
      <div className="flex flex-col gap-0.5 text-left">
        <div className="flex items-center gap-2">
          <span className="text-[0.92rem] text-ink-2">Rendering &amp; Visualization Tools</span>
          <span className="label-caps text-ink-3 border border-line rounded-full px-2 py-0.5 !tracking-wide1">
            Future add-on
          </span>
        </div>
        <span className="text-caption text-ink-3">
          Coming soon — D5 · Omniverse · external renderers, via handoff/export. Not yet available.
        </span>
      </div>
    </div>
  )
}

// ── shared primitives ────────────────────────────────────────────────────────
// The setup of a capability whose conversation is open: a compact, stable control in the header. The panel
// opens beneath the header, over the top of the conversation, and never becomes part of it, so the newest
// answer is not pushed around and no form trails after it. Closed, it shows a one-line summary of the setup.
// Closing only hides the panel: the selected checklist, the uploaded documents and the whole conversation
// live in the shared store and are never touched; the panel stays mounted, so what is toggled inside it holds.
function useSetupPanel(): { open: boolean; toggle: () => void; close: () => void } {
  const [open, setOpen] = useState(false)
  const toggle = useCallback(() => setOpen((v) => !v), [])
  const close = useCallback(() => setOpen(false), [])
  return { open, toggle, close }
}

function SetupControl(
  { label, summary, testid, panel, children }:
  { label: string; summary: string; testid: string; panel: { open: boolean; toggle: () => void; close: () => void }; children: React.ReactNode },
) {
  const panelId = useId()
  const root = useRef<HTMLDivElement>(null)
  const toggleRef = useRef<HTMLButtonElement>(null)
  const { open, close } = panel

  useEffect(() => {
    if (!open) return
    function onKey(e: KeyboardEvent) {
      if (e.key !== 'Escape') return
      close()
      toggleRef.current?.focus()
    }
    function onDown(e: PointerEvent) {
      if (root.current && e.target instanceof Node && !root.current.contains(e.target)) close()
    }
    window.addEventListener('keydown', onKey)
    window.addEventListener('pointerdown', onDown)
    return () => {
      window.removeEventListener('keydown', onKey)
      window.removeEventListener('pointerdown', onDown)
    }
  }, [open, close])

  return (
    <div ref={root} data-testid={testid} className="ml-auto shrink-0 flex items-center gap-3">
      <span data-testid={`${testid}-summary`} className="hidden lg:block max-w-[22rem] truncate text-caption text-ink-3">{summary}</span>
      <button
        ref={toggleRef}
        type="button"
        onClick={panel.toggle}
        aria-expanded={open}
        aria-controls={panelId}
        aria-label={label}
        title={summary}
        data-testid={`${testid}-toggle`}
        className={`shrink-0 h-9 px-3.5 rounded-md border text-caption flex items-center gap-2 transition-colors duration-250 ease-glide focus-quiet
          ${open ? 'border-ink text-ink bg-surface' : 'border-line text-ink-2 hover:text-ink hover:border-line-strong'}`}
      >
        Setup
        <CaretIcon open={open} />
      </button>
      {/* Laid over the top of the conversation, between the header and the composer: it never covers the
          composer, and scrolls inside itself when the window is short. Only the panel takes pointer input. */}
      <div
        id={panelId}
        hidden={!open}
        role="region"
        aria-label={label}
        className="absolute inset-x-0 top-16 bottom-0 z-20 px-3 md:px-8 pt-3 pointer-events-none"
      >
        <div className="pointer-events-auto mx-auto max-w-reading max-h-[calc(100%-12rem)] overflow-y-auto rounded-lg border border-line-strong bg-paper px-5 py-5 shadow-[0_24px_60px_-20px_rgba(0,0,0,0.9)]">
          {children}
        </div>
      </div>
    </div>
  )
}

function HonestNote({ children }: { children: React.ReactNode }) {
  return (
    <div className="w-full flex items-start gap-2.5 rounded-lg border border-line bg-paper-2/40 px-4 py-3 text-left">
      <span className="mt-0.5 shrink-0 w-1.5 h-1.5 rounded-full bg-accent-soft" aria-hidden />
      <p className="text-caption text-ink-2 leading-relaxed">{children}</p>
    </div>
  )
}
