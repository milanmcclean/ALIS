// A single turn — flat and editorial (no chat bubbles). The user turn is a quiet
// label + text; the assistant turn is a document-like block that surfaces
// provenance and, when present, the human-review flag — calmly, as trust, with
// the one warm-stone accent used sparingly.
import { useEffect, useState } from 'react'
import { api, ApiError } from '../api/client'
import { assistantDisplayContent, failureRetryHint, parseJobFailure, parseTaskProgress } from '../lib/jobs'
import { answerEvidence, attachmentStatus, evidenceSummary, parseAttachment, sheetRowLabel, type AnswerEvidence, type AttachmentView } from '../lib/evidence'
import { citationLabel, groupCitations } from '../lib/uploads'
import {
  checkStatusLabel, coverageHeadline, coverageLine, exportFilePrefix, exportLabel, extractionMethodLabel, filterFindings, groupFindingsBySheet,
  locationLabel, parsePlanReview, sheetGroupKey, sheetResultLabel, type PlanReviewDetail,
} from '../lib/plan-review'
import { BRAND_NAME } from '../brand'
import { useChat } from '../state/chat'
import { Disclosure } from './Disclosure'
import type { Citation, Message as Msg, ReviewItem } from '../types'

// The file a review exported: fetched with the user's session, then saved by the browser. Its label says what
// the file really is (see exportLabel): "annotated plan" only when the review added marks to the sheets.
function AnnotatedPlan({ jobId, detail }: { jobId: string; detail?: PlanReviewDetail }) {
  const [state, setState] = useState<'idle' | 'fetching' | 'gone'>('idle')
  async function save() {
    setState('fetching')
    try {
      const url = URL.createObjectURL(await api.annotatedPlan(jobId))
      const a = document.createElement('a')
      a.href = url
      a.download = `${exportFilePrefix(detail)}-${jobId.slice(0, 8)}.pdf`
      a.click()
      setTimeout(() => URL.revokeObjectURL(url), 10000)
      setState('idle')
    } catch {
      setState('gone')
    }
  }
  if (state === 'gone') return <p className="mt-4 text-caption text-ink-3">{detail?.exportKind ? 'This file is no longer available.' : 'This annotated plan is no longer available.'}</p>
  return (
    <button onClick={save} disabled={state === 'fetching'} data-testid="annotated-plan"
      className="mt-4 h-9 px-4 rounded-md border border-line text-caption text-ink hover:bg-surface/60 disabled:opacity-60 transition-colors focus-quiet">
      {state === 'fetching' ? 'Preparing…' : exportLabel(detail)}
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
      <div data-testid="message" data-role="user">
        <div className="label-caps mb-2.5">You</div>
        <p className="text-ink text-body whitespace-pre-wrap break-words">{message.content}</p>
      </div>
    )
  }

  const review = message.meta?.requires_human_review
  const provenance = message.meta?.provenance_summary
  const sources = (message.meta?.sources as unknown[] | undefined) ?? []
  const coverage = parsePlanReview(message.meta, message.content)
  const content = assistantDisplayContent(message)
  // What a document upload was read into shows as a compact attachment; its long sheet, space and callout
  // lists open on demand instead of filling the conversation.
  const attachment = message.pending ? null : parseAttachment(message.meta?.raw)
  const evidence = answerEvidence(content, message.meta?.citations, message.meta?.raw)
  const retryHint = failureRetryHint(message)
  const failure = parseJobFailure(message.meta?.failure)
  // Announce EVERY failed answer to assistive tech, not only the ones that carry a structured failure object:
  // a submission-time outage or an older BFF's plain "Job failed." has no structured failure, yet it replaces
  // the aria-live PendingLine with a silent plain <div>, so a screen-reader user was never told the request
  // failed. Key the alert off the failed status itself.
  const isFailed = message.status === 'failed' || message.meta?.status === 'failed'
  const task = parseTaskProgress(message.task ?? message.meta?.raw)

  return (
    <div data-testid="message" data-role="assistant">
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
          {attachment
            ? <AttachmentSummary attachment={attachment} record={content} provenance={provenance} />
            : <div data-testid="answer-text" className="text-ink text-body whitespace-pre-wrap break-words" role={(failure || isFailed) ? 'alert' : undefined}>{content}</div>}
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
          {typeof message.meta?.review_job === 'string' && <AnnotatedPlan jobId={message.meta.review_job} detail={coverage?.detail} />}

          {review && <ReviewFlag messageId={message.id} />}

          {!attachment && <AnswerSources evidence={evidence} provenance={provenance} sourceCount={sources.length} />}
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
      {coverageLine(coverage) && (
        <p data-testid="plan-review-coverage-line" className="mt-2 text-caption text-ink">{coverageLine(coverage)}</p>
      )}
      {coverage.files.length > 0 && (
        <p data-testid="plan-review-files" className="mt-2 text-caption text-ink-3">
          Drawing set: {coverage.files.join(' · ')}
        </p>
      )}
      {coverage.detail && <PlanReviewSheets detail={coverage.detail} />}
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

// An upload's result: one compact line saying what was indexed, with the sheets, the extracted fields and
// the provenance behind a disclosure. It sits where the upload happened and is never repeated further down.
const SHEET_PAGE = 60

function AttachmentSummary({ attachment, record, provenance }: { attachment: AttachmentView; record: string; provenance?: string | null }) {
  const [limit, setLimit] = useState(SHEET_PAGE)
  const bits = [
    attachment.spaces ? `${attachment.spaces} space${attachment.spaces === 1 ? '' : 's'}` : '',
    attachment.callouts ? `${attachment.callouts} callout${attachment.callouts === 1 ? '' : 's'}` : '',
  ].filter(Boolean)
  return (
    <div data-testid="attachment" className="border border-line bg-paper-2 rounded-lg px-4 py-3">
      <div className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1">
        <span className="text-ink text-[0.9rem] min-w-0 break-words">{attachment.filename ?? 'Uploaded document'}</span>
        <span data-testid="attachment-status" className="text-caption text-ink-2">{attachmentStatus(attachment)}</span>
      </div>
      <Disclosure
        testid="attachment-details"
        label="Details"
        summary={['sheets', ...(attachment.flagged?.count ? ['why sheets are flagged'] : []), ...(bits.length ? ['extracted fields'] : []), 'provenance'].join(' · ')}
        className="mt-2"
      >
        <div className="flex flex-col gap-4">
          {attachment.summary && <p className="text-caption text-ink-2 leading-relaxed">{attachment.summary}</p>}
          {attachment.sheets.length > 0 && (
            <div>
              <div className="label-caps mb-1.5">Sheets ({attachment.sheets.length})</div>
              <ul data-testid="attachment-sheets" className="flex flex-col gap-1 max-h-56 overflow-y-auto pr-2">
                {attachment.sheets.slice(0, limit).map((s) => (
                  <li key={s.page} className="text-caption text-ink-2 flex gap-3">
                    <span className="w-14 shrink-0 text-ink">{sheetRowLabel(s).number}</span>
                    <span className="truncate">{sheetRowLabel(s).title}</span>
                    {s.method === 'ocr' && <span className="text-ink-3 shrink-0">read by OCR</span>}
                    {s.state !== 'indexed' && <span className="text-ink-3 shrink-0">{s.state === 'deferred' ? 'deferred' : s.state === 'failed' ? 'failed' : 'not read'}</span>}
                  </li>
                ))}
              </ul>
              {attachment.sheets.length > limit && (
                <button type="button" onClick={() => setLimit(attachment.sheets.length)} className="mt-2 label-caps text-ink-3 hover:text-ink focus-quiet">
                  Show all {attachment.sheets.length} sheets
                </button>
              )}
            </div>
          )}
          {attachment.flagged && attachment.flagged.count > 0 && (
            <div data-testid="attachment-flagged">
              <div className="label-caps mb-1.5">Flagged ({attachment.flagged.count})</div>
              {attachment.flagged.meaning && <p className="text-caption text-ink-2 leading-relaxed">{attachment.flagged.meaning}</p>}
              {attachment.flagged.reasons.length > 0 && (
                <ul className="mt-1.5 flex flex-col gap-1 max-h-40 overflow-y-auto pr-2">
                  {attachment.flagged.reasons.map((r, i) => (
                    <li key={`${r.where}-${i}`} className="text-caption text-ink-3 flex gap-3">
                      <span className="w-14 shrink-0 text-ink-2">{r.where}</span>
                      <span className="min-w-0 break-words">{r.message}</span>
                    </li>
                  ))}
                </ul>
              )}
            </div>
          )}
          <div>
            <div className="label-caps mb-1.5">Extraction record{bits.length ? ` (${bits.join(', ')})` : ''}</div>
            <div data-testid="attachment-record" tabIndex={0} className="max-h-64 overflow-y-auto pr-2 text-caption text-ink-2 whitespace-pre-wrap break-words rounded-sm focus-quiet">
              {record}
            </div>
          </div>
          {provenance && (
            <div className="text-caption text-ink-3 break-words">
              <span className="label-caps mr-2.5">Provenance</span>
              {provenance}
            </div>
          )}
        </div>
      </Disclosure>
    </div>
  )
}

// The evidence behind one answer, attached to that answer: a single line by default, the full lists on
// demand. Passages the answer quotes are "cited"; the rest were retrieved but not cited. When the answer
// quotes none, they are listed as retrieved and nothing more is claimed about them.
function AnswerSources({ evidence, provenance, sourceCount }: { evidence: AnswerEvidence; provenance?: string | null; sourceCount: number }) {
  const listed = evidence.cited.length + evidence.retrieved.length + evidence.searched.length
  if (!provenance && listed === 0 && sourceCount === 0) return null
  // nothing to open: a short provenance note reads fine on its own line
  if (listed === 0 && sourceCount === 0 && provenance && provenance.length <= 96) {
    return (
      <div data-testid="answer-provenance" className="mt-5 text-caption text-ink-3 break-words">
        <span className="label-caps mr-2.5">Provenance</span>
        {provenance}
      </div>
    )
  }
  const summary = evidenceSummary(evidence) || (sourceCount > 0 ? `${sourceCount} referenced` : 'provenance record')
  const cited = groupCitations(evidence.cited)
  const rest = groupCitations(evidence.retrieved)
  return (
    <Disclosure testid="answer-sources" label="Sources" summary={summary} className="mt-5">
      <div className="flex flex-col gap-3 border-l border-line pl-4">
        {evidence.attributable && (
          <div data-testid="sources-cited" className="flex flex-col gap-1.5">
            <div className="text-caption text-ink-2">Cited in this answer</div>
            <CitationList title="From the uploaded document" items={cited.session} />
            <CitationList title="Organization records, for reference" items={cited.curated} />
            <CitationList title="Source not identified" items={cited.unknown} />
          </div>
        )}
        {evidence.retrieved.length > 0 && (
          <div data-testid="sources-retrieved" className="flex flex-col gap-1.5">
            <div className="text-caption text-ink-2">
              {evidence.attributable ? 'Retrieved, not cited in the answer' : 'Retrieved for this answer'}
            </div>
            <CitationList title="From the uploaded document" items={rest.session} />
            <CitationList title="Organization records, for reference" items={rest.curated} />
            <CitationList title="Source not identified" items={rest.unknown} />
          </div>
        )}
        {evidence.searched.length > 0 && (
          <div data-testid="sources-searched" className="flex flex-col gap-1.5">
            <div className="text-caption text-ink-2">Searched, and nothing there answered this</div>
            <ul className="text-caption text-ink-3 flex flex-col gap-0.5">
              {Array.from(new Set(evidence.searched)).map((s) => <li key={s} className="break-words">{s}</li>)}
            </ul>
          </div>
        )}
        {provenance && (
          <div data-testid="sources-provenance" className="text-caption text-ink-3 break-words">
            <span className="label-caps mr-2.5">Provenance record</span>
            {provenance}
          </div>
        )}
      </div>
    </Disclosure>
  )
}

// What the review did with each sheet, and what it never does: behind a disclosure on the result itself.
function PlanReviewSheets({ detail }: { detail: PlanReviewDetail }) {
  if (!detail.sheets.length && !detail.notChecked.length && !detail.discarded) return null
  const yes = (v: boolean | null) => (v === null ? 'not known' : v ? 'yes' : 'no')
  const summary = [
    detail.sheets.length ? `${detail.sheets.length} sheet${detail.sheets.length === 1 ? '' : 's'}` : '',
    detail.notChecked.length ? 'what was not checked' : '',
  ].filter(Boolean).join(' · ')
  return (
    <Disclosure testid="plan-review-sheet-coverage" label="Coverage by sheet" summary={summary} className="mt-3">
      <div className="flex flex-col gap-4">
        {detail.sheets.length > 0 && (
          <div className="max-h-72 overflow-auto pr-2" tabIndex={0} role="group" aria-label="Coverage by sheet">
            <table data-testid="plan-review-coverage-table" className="w-full text-caption text-ink-2 border-collapse">
              <thead>
                <tr className="text-left text-ink-3">
                  {['Sheet', 'Read from', 'Indexed', 'Examined', 'Checked', 'Result'].map((h) => (
                    <th key={h} scope="col" className="font-normal py-1 pr-3 border-b border-line whitespace-nowrap">{h}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {detail.sheets.map((s) => (
                  <tr key={s.key} data-testid="plan-review-coverage-row" className="align-top">
                    <th scope="row" className="font-normal text-left py-1.5 pr-3 border-b border-line-soft">
                      <span className="text-ink">{s.sheet ?? `Page ${s.page}`}</span>
                      {s.title && <span className="block text-ink-3">{s.title}</span>}
                      {s.checks.length > 0 && (
                        <span className="block text-ink-3">
                          {s.checks.map((c) => `${c.label}: ${checkStatusLabel(c.status)}${c.status === 'completed' ? ` (${c.examined} examined, ${c.findings} found)` : c.reason ? ` (${c.reason})` : ''}`).join(' · ')}
                        </span>
                      )}
                      {s.limitations.map((l) => <span key={l} className="block text-ink-3">— {l}</span>)}
                    </th>
                    <td className="py-1.5 pr-3 border-b border-line-soft whitespace-nowrap">{extractionMethodLabel(s.method)}</td>
                    <td className="py-1.5 pr-3 border-b border-line-soft whitespace-nowrap">{yes(s.indexed)}</td>
                    <td className="py-1.5 pr-3 border-b border-line-soft whitespace-nowrap">{yes(s.examined)}</td>
                    <td className="py-1.5 pr-3 border-b border-line-soft whitespace-nowrap">{yes(s.checked)}</td>
                    <td className="py-1.5 border-b border-line-soft whitespace-nowrap">{sheetResultLabel(s.result)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        {detail.notChecked.length > 0 && (
          <div data-testid="plan-review-not-checked">
            <div className="label-caps mb-1.5">Not checked</div>
            <ul className="flex flex-col gap-1">
              {detail.notChecked.map((line) => <li key={line} className="text-caption text-ink-3">— {line}</li>)}
            </ul>
          </div>
        )}
        {detail.discarded !== undefined && (
          <p data-testid="plan-review-discarded" className="text-caption text-ink-3">
            {detail.discarded} suggestion{detail.discarded === 1 ? '' : 's'} from the visual read {detail.discarded === 1 ? 'was' : 'were'} discarded after verification.
          </p>
        )}
      </div>
    </Disclosure>
  )
}

function CitationList({ title, items }: { title: string; items: Citation[] }) {
  if (items.length === 0) return null
  const labels = Array.from(new Set(items.map(citationLabel)))
  return (
    <div className="text-caption text-ink-3 break-words" data-testid={`citations-${items[0].scope === 'session' || items[0].scope === 'curated' ? items[0].scope : 'unknown'}`}>
      <span className="label-caps mr-2.5">{title}</span>
      {labels.map((label, i) => (
        <span key={label} data-testid="citation-label">{i > 0 ? ' · ' : ''}{label}</span>
      ))}
    </div>
  )
}

// Review, attached to the result it belongs to. While undecided it says plainly that review is required and
// offers the decision. Once approved or rejected it becomes one persistent line (decision, reviewer, when, and
// the start of the note) that opens to the exact record. This only displays the saved decision: the decision
// itself is bound on the server to the exact text reviewed, and a later change shows as needing review again.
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
  const decision = item && item.state !== 'pending' && !item.stale ? item.decision : null
  if (item && decision) {
    const approved = item.state === 'approved'
    const when = new Date(decision.updated_at * 1000)
    return (
      <div data-testid="review-flag" data-review-state={item.state} className="mt-5 border-l-2 border-l-accent pl-4">
        <Disclosure
          testid="review-decision"
          label={approved ? 'Reviewed and approved' : 'Reviewed and rejected'}
          summary={
            <span data-testid="review-state">
              By {decision.reviewer_name} on {when.toLocaleDateString()}
              {decision.note ? `: “${decision.note}”` : ''}
            </span>
          }
        >
          <dl data-testid="review-record" className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1.5 text-caption">
            <dt className="text-ink-3">Decision</dt>
            <dd className="text-ink-2">{approved ? 'Approved' : 'Rejected'}</dd>
            <dt className="text-ink-3">Reviewer</dt>
            <dd className="text-ink-2">{decision.reviewer_name}</dd>
            <dt className="text-ink-3">Recorded</dt>
            <dd className="text-ink-2"><time dateTime={when.toISOString()}>{when.toLocaleString()}</time></dd>
            <dt className="text-ink-3">Note</dt>
            <dd data-testid="review-record-note" className="text-ink-2 whitespace-pre-wrap break-words">{decision.note || 'No note was left.'}</dd>
          </dl>
          <p className="mt-2 text-caption text-ink-3">The decision is tied to this exact result.</p>
        </Disclosure>
      </div>
    )
  }
  return (
    <div data-testid="review-flag" data-review-state="pending" className="mt-5 border border-line bg-paper-2 px-4 py-3 rounded-lg border-l-2 border-l-accent animate-fade-in">
      <div className="flex flex-wrap items-baseline gap-x-2.5 gap-y-1">
        <span className="inline-block w-1.5 h-1.5 rounded-full bg-accent self-center" />
        <span className="label-caps !text-ink">Needs your review</span>
        <span className="text-caption text-ink-2">
          {item?.stale ? 'This result changed after it was signed off. ' : ''}
          Drafted to assist, not to certify. Confirm or correct it before it is relied upon.
        </span>
      </div>
      {item && (
        <div className="mt-2.5 flex flex-wrap items-center gap-2">
          <input value={note} onChange={(e) => setNote(e.target.value)} placeholder="Note (optional)" data-testid="review-note" aria-label="Review note"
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
