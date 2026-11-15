// A single turn — flat and editorial (no chat bubbles). The user turn is a quiet
// label + text; the assistant turn is a document-like block that surfaces
// provenance and, when present, the human-review flag — calmly, as trust, with
// the one warm-stone accent used sparingly.
import { useEffect, useState } from 'react'
import { api, ApiError } from '../api/client'
import { assistantDisplayContent, failureRetryHint, parseJobFailure, parseTaskProgress } from '../lib/jobs'
import { citationLabel, groupCitations } from '../lib/uploads'
import { coverageHeadline, filterFindings, groupFindingsBySheet, locationLabel, parsePlanReview, sheetGroupKey } from '../lib/plan-review'
import { BRAND_NAME } from '../brand'
import { useChat } from '../state/chat'
import type { Citation, Message as Msg, ReviewItem } from '../types'

// The marked-up plan a review made: fetched with the user's session, then saved by the browser.
function AnnotatedPlan({ jobId }: { jobId: string }) {
  const [state, setState] = useState<'idle' | 'fetching' | 'gone'>('idle')
  async function save() {
    setState('fetching')
    try {
      const url = URL.createObjectURL(await api.annotatedPlan(jobId))
      const a = document.createElement('a')
      a.href = url
      a.download = `plan-review-${jobId.slice(0, 8)}.pdf`
      a.click()
      setTimeout(() => URL.revokeObjectURL(url), 10000)
      setState('idle')
    } catch {
      setState('gone')
    }
  }
  if (state === 'gone') return <p className="mt-4 text-caption text-ink-3">This annotated plan is no longer available.</p>
  return (
    <button onClick={save} disabled={state === 'fetching'} data-testid="annotated-plan"
      className="mt-4 h-9 px-4 rounded-md border border-line text-caption text-ink hover:bg-surface/60 disabled:opacity-60 transition-colors focus-quiet">
      {state === 'fetching' ? 'Preparing…' : 'Download the annotated plan (PDF)'}
    </button>
  )
}

function RefinedImage({ jobId }: { jobId: string }) {
  const [url, setUrl] = useState<string | null>(null)
  const [failed, setFailed] = useState(false)
  useEffect(() => {
    let made: string | null = null
    let cancelled = false
    api.jobImage(jobId).then(
      (blob) => {
        if (cancelled) return
        made = URL.createObjectURL(blob)
        setUrl(made)
      },
      () => setFailed(true),
    )
    return () => {
      cancelled = true
      if (made) URL.revokeObjectURL(made)
    }
  }, [jobId])
  if (failed) return <p className="mt-4 text-caption text-ink-3">This image is no longer available.</p>
  if (!url) return <p className="mt-4 text-caption text-ink-3">Loading the image…</p>
  return (
    <figure className="mt-4" data-testid="refined-image">
      <img src={url} alt="The refined result" className="max-w-full max-h-[70vh] rounded-lg border border-line" />
      <a href={url} download={`refined-${jobId}.png`} className="mt-2 inline-block text-caption text-ink-3 hover:text-ink focus-quiet">
        Download
      </a>
    </figure>
  )
}

export function Message({ message }: { message: Msg }) {
  const isUser = message.role === 'user'
  if (isUser) {
    return (
      <div>
        <div className="label-caps mb-2.5">You</div>
        <p className="text-ink text-body whitespace-pre-wrap">{message.content}</p>
      </div>
    )
  }

  const review = message.meta?.requires_human_review
  const provenance = message.meta?.provenance_summary
  const sources = (message.meta?.sources as unknown[] | undefined) ?? []
  const cited = groupCitations(message.meta?.citations)
  const hasCitations = cited.session.length + cited.curated.length + cited.unknown.length > 0
  const coverage = parsePlanReview(message.meta, message.content)
  const content = assistantDisplayContent(message)
  const retryHint = failureRetryHint(message)
  const failure = parseJobFailure(message.meta?.failure)
  // Announce EVERY failed answer to assistive tech, not only the ones that carry a structured failure object:
  // a submission-time outage or an older BFF's plain "Job failed." has no structured failure, yet it replaces
  // the aria-live PendingLine with a silent plain <div>, so a screen-reader user was never told the request
  // failed. Key the alert off the failed status itself.
  const isFailed = message.status === 'failed' || message.meta?.status === 'failed'
  const task = parseTaskProgress(message.task ?? message.meta?.raw)

  return (
    <div>
      <div className="label-caps mb-2.5 flex items-center gap-2">
        <span className="inline-block w-3 h-px bg-ink-3" />
        {BRAND_NAME}
      </div>

      {message.pending ? (
        <PendingLine
          status={message.status}
          note={message.note}
          jobId={typeof message.meta?.job_id === 'string' ? message.meta.job_id : undefined}
          cancelUnsupported={message.cancelUnsupported}
          cancelRequested={message.cancelRequested}
          task={task}
        />
      ) : (
        <>
          <div className="text-ink text-body whitespace-pre-wrap" role={(failure || isFailed) ? 'alert' : undefined}>{content}</div>
          {retryHint && (
            <div className="mt-2 flex flex-wrap items-center gap-3">
              <p className="text-caption text-ink-3">{retryHint}</p>
              <RetryJob message={message} />
            </div>
          )}
          {failure?.category === 'job_cancelled' && (
            <p className="mt-2 text-caption text-ink-3">This job was cancelled.</p>
          )}
          {task && !task.limited && <TaskProgress task={task} />}
          {coverage && <PlanReviewCoverage coverage={coverage} />}

          {typeof message.meta?.image_job === 'string' && <RefinedImage jobId={message.meta.image_job} />}
          {typeof message.meta?.review_job === 'string' && <AnnotatedPlan jobId={message.meta.review_job} />}

          {review && <ReviewFlag messageId={message.id} />}

          {(provenance || sources.length > 0 || hasCitations) && (
            <div className="mt-6 pt-4 border-t border-line-soft flex flex-col gap-1.5">
              {provenance && (
                <div className="text-caption text-ink-3">
                  <span className="label-caps mr-2.5">Provenance</span>
                  {provenance}
                </div>
              )}
              <CitationList title="From the uploaded document" items={cited.session} />
              <CitationList title="Organization records, for reference" items={cited.curated} />
              <CitationList title="Source not identified" items={cited.unknown} />
              {sources.length > 0 && !hasCitations && (
                <div className="text-caption text-ink-3">
                  <span className="label-caps mr-2.5">Sources</span>
                  {sources.length} referenced
                </div>
              )}
            </div>
          )}
        </>
      )}
    </div>
  )
}

function RetryJob({ message }: { message: Msg }) {
  const { retryFailed } = useChat()
  return (
    <button
      type="button"
      data-testid="job-retry"
      onClick={() => { void retryFailed(message) }}
      className="label-caps text-ink-3 hover:text-ink focus-quiet"
    >
      Try again
    </button>
  )
}

function PlanReviewCoverage({ coverage }: { coverage: NonNullable<ReturnType<typeof parsePlanReview>> }) {
  const [query, setQuery] = useState('')
  const [shown, setShown] = useState(40)
  const precise = coverage.preciseLocationFindings ?? coverage.findings.filter((f) => f.placed).length
  const sheetOnly = coverage.sheetLevelFindings ?? coverage.findings.filter((f) => !f.placed).length
  const filtered = filterFindings(coverage.findings, query)
  const groups = groupFindingsBySheet(filtered)
  const visible = groups.slice(0, shown)
  return (
    <div data-testid="plan-review-coverage" className="mt-6 border border-line bg-paper-2 px-5 py-4 rounded-lg">
      <div className="label-caps">What was reviewed</div>
      <p data-testid="plan-review-coverage-summary" className="mt-2 text-caption text-ink-2 leading-relaxed">
        {coverageHeadline(coverage)}
      </p>
      {coverage.files.length > 0 && (
        <p data-testid="plan-review-files" className="mt-2 text-caption text-ink-3">
          Drawing set: {coverage.files.join(' · ')}
        </p>
      )}
      {coverage.findings.length > 0 && (
        <input
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder="Find a sheet or finding…"
          aria-label="Find a sheet or finding"
          data-testid="plan-review-find"
          className="mt-3 w-full h-8 px-3 rounded-md bg-paper border border-line text-caption text-ink placeholder:text-ink-3 outline-none focus:border-line-strong"
        />
      )}
      {visible.length > 0 && (
        <div data-testid="plan-review-findings" className="mt-3 flex flex-col gap-4">
          {visible.map((group) => (
            <section key={group.key} id={`sheet-${group.key}`} data-testid="plan-review-sheet">
              <h4 className="label-caps text-ink-3">{group.label}</h4>
              <ul className="mt-2 flex flex-col gap-2">
                {group.findings.map((f) => (
                  <li key={f.finding_id} id={`finding-${f.finding_id}`} data-testid={`finding-${f.finding_id}`} className="text-caption text-ink-2">
                    <a href={`#finding-${f.finding_id}`} className="text-ink hover:underline focus-quiet">{f.finding_id}</a>
                    {' · '}
                    <a href={`#sheet-${sheetGroupKey(f)}`} className="hover:underline focus-quiet" data-testid="finding-location">{locationLabel(f)}</a>
                    {' · '}
                    {f.issue}
                    {f.quotes && f.quotes.length > 0 && (
                      <p className="mt-1 text-ink-3">On the sheet: “{f.quotes[0]}”</p>
                    )}
                    {f.records && f.records.length > 0 && (
                      <p className="mt-1 text-ink-3">
                        In the firm's records, for comparison: {f.records[0].filename}
                        {f.records[0].page ? `, p.${f.records[0].page}` : ''}
                      </p>
                    )}
                  </li>
                ))}
              </ul>
            </section>
          ))}
        </div>
      )}
      {groups.length > shown && (
        <button
          type="button"
          data-testid="plan-review-more"
          onClick={() => setShown(groups.length)}
          className="mt-3 label-caps text-ink-3 hover:text-ink focus-quiet"
        >
          Show all {groups.length} sheets
        </button>
      )}
      {(precise > 0 || sheetOnly > 0) && (
        <p className="mt-3 text-caption text-ink-3">
          {precise} marked at a precise spot · {sheetOnly} associated with the sheet only. Sheet-only findings open the sheet, not a guessed mark.
        </p>
      )}
      {coverage.limits.length > 0 && (
        <ul data-testid="plan-review-limits" className="mt-3 flex flex-col gap-1">
          {coverage.limits.map((line) => (
            <li key={line} className="text-caption text-ink-3">— {line}</li>
          ))}
        </ul>
      )}
    </div>
  )
}

function CitationList({ title, items }: { title: string; items: Citation[] }) {
  if (items.length === 0) return null
  const labels = Array.from(new Set(items.map(citationLabel)))
  return (
    <div className="text-caption text-ink-3" data-testid={`citations-${items[0].scope === 'session' || items[0].scope === 'curated' ? items[0].scope : 'unknown'}`}>
      <span className="label-caps mr-2.5">{title}</span>
      {labels.map((label, i) => (
        <span key={label} data-testid="citation-label">{i > 0 ? ' · ' : ''}{label}</span>
      ))}
    </div>
  )
}

// Calm, confident — a trust feature, not an alarm. Warm-stone accent edge. A saved result can be signed off here:
// the decision is bound to the exact text reviewed, so a later change shows as needing review again.
function ReviewFlag({ messageId }: { messageId?: string }) {
  const [item, setItem] = useState<ReviewItem | null>(null)
  const [note, setNote] = useState('')
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState<string | null>(null)
  useEffect(() => {
    if (!messageId || messageId.startsWith('tmp-')) return
    api.reviewItem(messageId).then((r) => setItem(r.item), () => setItem(null))
  }, [messageId])
  async function decide(decision: 'approved' | 'rejected') {
    if (!item) return
    setBusy(true)
    setErr(null)
    try {
      setItem((await api.signoff(item.message_id, decision, item.artifact_hash, note.trim() || undefined)).item)
      setNote('')
    } catch (e) {
      setErr(e instanceof ApiError ? e.message : "That couldn't be recorded.")
    } finally {
      setBusy(false)
    }
  }
  const done = item && item.state !== 'pending' && !item.stale && item.decision
  return (
    <div data-testid="review-flag" className="mt-6 border border-line bg-paper-2 px-5 py-4 rounded-lg border-l-2 border-l-accent animate-fade-in">
      <div className="flex items-center gap-2.5">
        <span className="inline-block w-1.5 h-1.5 rounded-full bg-accent" />
        <span className="label-caps !text-ink">{done ? (item.state === 'approved' ? 'Reviewed and approved' : 'Reviewed and rejected') : 'Needs your review'}</span>
      </div>
      {done && item.decision ? (
        <p data-testid="review-state" className="mt-2 text-caption text-ink-2 leading-relaxed">
          By {item.decision.reviewer_name} on {new Date(item.decision.updated_at * 1000).toLocaleString()}
          {item.decision.note ? `: "${item.decision.note}"` : '.'} The decision is tied to this exact result.
        </p>
      ) : (
        <p className="mt-2 text-caption text-ink-2 leading-relaxed">
          {item?.stale ? 'This result changed after it was signed off, so it needs review again. ' : ''}
          This result is drafted to assist, not to certify. Confirm or correct it before it is relied
          upon — nothing here is authoritative until you've reviewed it.
        </p>
      )}
      {item && !done && (
        <div className="mt-3 flex flex-wrap items-center gap-2">
          <input value={note} onChange={(e) => setNote(e.target.value)} placeholder="Note (optional)" data-testid="review-note"
            className="flex-1 min-w-[160px] h-8 px-3 rounded-md bg-paper border border-line text-caption text-ink placeholder:text-ink-3 outline-none focus:border-line-strong" />
          <button onClick={() => decide('approved')} disabled={busy} data-testid="review-approve"
            className="h-8 px-3 rounded-md border border-line text-caption text-ink hover:bg-surface/60 disabled:opacity-50 transition-colors focus-quiet">Approve</button>
          <button onClick={() => decide('rejected')} disabled={busy} data-testid="review-reject"
            className="h-8 px-3 rounded-md border border-line text-caption text-ink-2 hover:text-ink hover:bg-surface/60 disabled:opacity-50 transition-colors focus-quiet">Reject</button>
        </div>
      )}
      {err && <p role="alert" className="mt-2 text-caption text-[#e6a8a8]">{err}</p>}
    </div>
  )
}

function PendingLine({
  status, note, jobId, cancelUnsupported, cancelRequested, task,
}: {
  status?: string
  note?: string
  jobId?: string
  cancelUnsupported?: boolean
  cancelRequested?: boolean
  task?: ReturnType<typeof parseTaskProgress>
}) {
  const { cancelJob } = useChat()
  const label = note ?? (status === 'running' ? 'Working' : status === 'queued' ? 'Waiting its turn' : 'Working')
  const canCancel = Boolean(jobId) && !cancelUnsupported && (status === 'queued' || status === 'running' || !status)
  return (
    <div>
      <div className="flex items-center gap-2.5 text-ink-3 text-[0.9rem]" aria-live="polite" aria-busy="true">
        <span className="inline-flex gap-1">
          <Dot /> <Dot delay="160ms" /> <Dot delay="320ms" />
        </span>
        <span className="label-caps">{label}</span>
        {canCancel && (
          <button
            type="button"
            data-testid="job-cancel"
            onClick={() => jobId && cancelJob(jobId)}
            className="label-caps text-ink-3 hover:text-ink focus-quiet"
          >
            Cancel
          </button>
        )}
      </div>
      {cancelRequested && status !== 'failed' && status !== 'completed' && status !== 'needs_review' && (
        <p className="mt-2 text-caption text-ink-3" data-testid="cancel-pending">
          Cancellation was requested. The current step may still finish.
        </p>
      )}
      {task && <TaskProgress task={task} />}
    </div>
  )
}

function TaskProgress({ task }: { task: NonNullable<ReturnType<typeof parseTaskProgress>> }) {
  return (
    <div data-testid="task-progress" className="mt-4 text-caption text-ink-2">
      {task.goal && <p><span className="label-caps mr-2.5">Working on</span>{task.goal}</p>}
      {task.planning && <p className="mt-1"><span className="label-caps mr-2.5">Plan</span>{task.planning}</p>}
      {task.model && <p className="mt-1"><span className="label-caps mr-2.5">Model</span>{task.model}</p>}
      {task.dependencies.length > 0 && (
        <p className="mt-1"><span className="label-caps mr-2.5">Depends on</span>{task.dependencies.join(' · ')}</p>
      )}
      {task.documents.length > 0 && (
        <p className="mt-1"><span className="label-caps mr-2.5">Documents</span>{task.documents.join(' · ')}</p>
      )}
      {task.waiting && task.events.length === 0 && (
        <p className="mt-1"><span className="label-caps mr-2.5">Waiting</span>{task.waiting}</p>
      )}
      {task.humanInput && <p className="mt-1"><span className="label-caps mr-2.5">Needs you</span>{task.humanInput}</p>}
      {task.events.length > 0 && (
        <ol data-testid="task-progress-events" className="mt-2 flex flex-col gap-1">
          {task.events.map((event, index) => (
            <li key={`${event.stage ?? ''}-${event.note ?? ''}-${index}`}>
              {event.note ?? event.stage}
            </li>
          ))}
        </ol>
      )}
      {task.steps.length > 0 && (
        <ul data-testid="task-progress-steps" className="mt-2 flex flex-col gap-1">
          {task.steps.map((step, index) => {
            const bits = [step.label]
            if (step.state) bits.push(step.state)
            if (step.attempts && step.attempts > 1) bits.push(`retry ${step.attempts}`)
            const after = step.dependsOn?.length ? ` after ${step.dependsOn.join(', ')}` : ''
            const outcome = step.outcome ? ` — ${step.outcome}` : ''
            return (
              <li key={step.id ?? `${step.label}-${index}`} data-step-state={step.state}>
                {bits.join(' · ')}{after}{outcome}
              </li>
            )
          })}
        </ul>
      )}
      {task.tools.length > 0 && (
        <p className="mt-1"><span className="label-caps mr-2.5">Using</span>{task.tools.join(' · ')}</p>
      )}
      {task.artifacts.length > 0 && (
        <p className="mt-1"><span className="label-caps mr-2.5">Artifacts</span>{task.artifacts.join(' · ')}</p>
      )}
      {task.uncertain && <p className="mt-1 text-ink-3">{task.uncertain}</p>}
      {task.limited && (
        <p className="mt-1 text-ink-3" data-testid="task-progress-limited">
          {task.events.length > 0
            ? 'These are job stages from the compute node, not a step-by-step agent plan.'
            : 'Only this stage is known. The compute node did not publish step-by-step progress.'}
        </p>
      )}
    </div>
  )
}

function Dot({ delay = '0ms' }: { delay?: string }) {
  return (
    <span
      className="inline-block w-1 h-1 rounded-full bg-ink-3 animate-pulse"
      style={{ animationDelay: delay }}
    />
  )
}
