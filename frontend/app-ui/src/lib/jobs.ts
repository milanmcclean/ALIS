// Job outcome copy the screen can show. The BFF persists a structured
// `failure` object. Older BFFs still collapse to "Job failed." and leave the
// reason on provenance_summary or result.log. Completed jobs with a missing
// artifact return 503 and must be retried, not saved as a failure.

const GENERIC_FAILURE = /^(job failed\.?)$/i
const TRACE = /traceback|file "[^"]+", line \d+|0x[0-9a-f]{6,}|v1:|password|bearer |authorization:/i
const FAILURE_CODE = /^[a-z][a-z0-9_]{1,63}$/

export const FAILURE_CATEGORIES = [
  'temporary_resource_contention',
  'model_unavailable',
  'request_rejected',
  'job_timed_out',
  'dependency_unavailable',
  'job_cancelled',
  'internal_execution_failure',
  'result_expired_or_unavailable',
] as const

export type FailureCategory = (typeof FAILURE_CATEGORIES)[number]

export interface JobFailure {
  category: string
  code: string
  message: string
  retryable: boolean
}

export interface JobCancelAck {
  job_id?: string
  state: string
  failure?: { category?: string; code?: string; message?: string; retryable?: boolean } | null
  interruptible?: boolean
  message?: string
}

function asRecord(value: unknown): Record<string, unknown> | null {
  return value && typeof value === 'object' && !Array.isArray(value) ? value as Record<string, unknown> : null
}

function publicText(value: unknown): string | undefined {
  const s = typeof value === 'string' ? value.trim() : ''
  if (!s || GENERIC_FAILURE.test(s) || TRACE.test(s)) return undefined
  return s.length > 280 ? `${s.slice(0, 279)}…` : s
}

function fromLogLine(line: string): string | undefined {
  const quoted = /(?:AdmissionTimeout|ModelUnavailable|[A-Za-z_][A-Za-z0-9_]*)\((['"])(.+?)\1\)/.exec(line)
  if (quoted) return publicText(quoted[2])
  const plain = /^error:\s+(.+)$/.exec(line.trim())
  if (plain) return publicText(plain[1])
  return undefined
}

export function isGenericJobFailure(content: string | undefined | null): boolean {
  return GENERIC_FAILURE.test((content ?? '').trim())
}

export function parseJobFailure(raw: unknown): JobFailure | null {
  const row = asRecord(raw)
  if (!row) return null
  const message = publicText(row.message)
  const code = typeof row.code === 'string' ? row.code.trim() : ''
  const category = typeof row.category === 'string' ? row.category.trim() : ''
  if (!message || !FAILURE_CODE.test(code) || !category) return null
  return { category, code, message, retryable: row.retryable === true }
}

export function failureFromEnvelope(raw: unknown): JobFailure | null {
  const env = asRecord(raw)
  if (!env) return null
  return parseJobFailure(env.failure) ?? parseJobFailure(asRecord(env.meta)?.failure)
}

export function publicFailureText(raw: unknown): string | undefined {
  const structured = failureFromEnvelope(raw)
  if (structured) return structured.message
  const env = asRecord(raw)
  if (!env) return undefined
  const result = asRecord(env.result)
  const fromDetail = publicText(result?.detail ?? env.detail)
  if (fromDetail) return fromDetail
  const fromProv = publicText(env.provenance_summary)
  if (fromProv) return fromProv
  const log = result?.log
  if (Array.isArray(log)) {
    for (let i = log.length - 1; i >= 0; i--) {
      const parsed = fromLogLine(String(log[i]))
      if (parsed) return parsed
    }
  }
  return undefined
}

export function assistantDisplayContent(message: {
  content: string
  status?: string
  meta?: { status?: string; provenance_summary?: string | null; raw?: unknown; failure?: unknown }
}): string {
  const structured = parseJobFailure(message.meta?.failure) ?? failureFromEnvelope(message.meta?.raw)
  if (structured) return structured.message
  const failed = message.status === 'failed' || message.meta?.status === 'failed'
  if (!failed || !isGenericJobFailure(message.content)) return message.content
  return publicFailureText(message.meta?.raw)
    ?? publicText(message.meta?.provenance_summary)
    ?? message.content
}

export function failureRetryHint(message: {
  status?: string
  meta?: { status?: string; failure?: unknown; raw?: unknown }
}): string | null {
  const structured = parseJobFailure(message.meta?.failure) ?? failureFromEnvelope(message.meta?.raw)
  if (!structured) return null
  if (structured.category === 'job_cancelled') return null
  return structured.retryable ? 'You can try this again.' : null
}

const JOB_STAGE_LABELS: Record<string, string> = {
  queued: 'Waiting its turn',
  claimed: 'Claimed by a worker',
  starting: 'Starting',
  extracting: 'Reading sheets',
  ocr: 'Reading scanned sheets',
  waiting_for_gpu: 'Waiting for the heavy model to finish before reading scans',
  reviewing: 'Checking the plan',
  marking: 'Marking up the plan',
  loading: 'Loading the model',
  admission: 'Waiting for model capacity',
  routing: 'Selecting the task and model',
  executing: 'Running the task',
  persisting: 'Saving the result',
  running: 'Working',
  complete: 'Done',
}

const CONTROL_PLANE_STEP = /^job$/i
const CONTROL_PLANE_EVENT = /^(job|workflow)$/i
const TOOL_NOT_RUN = /^(pending|skipped)$/i

export function jobStageLabel(stage?: string | null): string | undefined {
  if (!stage) return undefined
  return JOB_STAGE_LABELS[stage] ?? publicText(stage.replace(/_/g, ' '))
}

export function pendingJobNote(status: {
  status?: string
  cancel_requested?: boolean
  progress?: { note?: string; stage?: string } | null
}): string {
  const terminal = status.status === 'failed' || status.status === 'completed' || status.status === 'needs_review'
  if (status.cancel_requested && !terminal) {
    return 'Cancellation was requested. The current step may still finish.'
  }
  const progress = status.progress
  return publicText(progress?.note)
    ?? jobStageLabel(progress?.stage)
    ?? (status.status === 'queued' ? 'Waiting its turn' : 'Working')
}

export interface TaskStepView {
  label: string
  state?: string
  outcome?: string
  id?: string
  attempts?: number
  dependsOn?: string[]
}

export interface TaskEventView {
  stage?: string
  note?: string
}

export interface TaskProgressView {
  goal?: string
  planning?: string
  documents: string[]
  steps: TaskStepView[]
  tools: string[]
  artifacts: string[]
  events: TaskEventView[]
  waiting?: string
  uncertain?: string
  humanInput?: string
  model?: string
  dependencies: string[]
  limited?: boolean
  requiresHumanReview?: boolean
}

function stringList(value: unknown): string[] {
  if (!Array.isArray(value)) return []
  return value.map((item) => (typeof item === 'string' ? item.trim() : '')).filter(Boolean)
}

function uniqueNames(...lists: string[][]): string[] {
  const seen = new Set<string>()
  const out: string[] = []
  for (const list of lists) {
    for (const name of list) {
      if (!name || seen.has(name)) continue
      seen.add(name)
      out.push(name)
    }
  }
  return out
}

function parseToolNames(value: unknown): string[] {
  if (!Array.isArray(value)) return []
  const names: string[] = []
  for (const item of value) {
    if (typeof item === 'string') {
      const name = item.trim()
      if (name) names.push(name)
      continue
    }
    const rec = asRecord(item)
    if (!rec) continue
    const name = publicText(rec.name ?? rec.tool ?? rec.label)
    const state = typeof rec.state === 'string' ? rec.state.trim() : ''
    if (!name || !state || TOOL_NOT_RUN.test(state)) continue
    names.push(name)
  }
  return names
}

function parseEvents(raw: unknown): TaskEventView[] {
  if (!Array.isArray(raw)) return []
  const events: TaskEventView[] = []
  for (const item of raw) {
    const rec = asRecord(item)
    if (!rec) continue
    const stageKey = typeof rec.stage === 'string' ? rec.stage : ''
    const note = publicText(rec.note)
    if (CONTROL_PLANE_EVENT.test(stageKey) && !note) continue
    const stage = CONTROL_PLANE_EVENT.test(stageKey)
      ? undefined
      : (jobStageLabel(stageKey) ?? publicText(stageKey))
    if (!stage && !note) continue
    events.push({
      ...(stage ? { stage } : {}),
      ...(note ? { note } : {}),
    })
  }
  return events
}

function parseStep(item: unknown): TaskStepView | null {
  if (typeof item === 'string') {
    const label = item.trim()
    if (!label || CONTROL_PLANE_STEP.test(label)) return null
    return { label }
  }
  const rec = asRecord(item)
  const label = rec ? publicText(rec.label ?? rec.name ?? rec.step) : undefined
  if (!label || CONTROL_PLANE_STEP.test(label)) return null
  const state = rec ? publicText(rec.state ?? rec.status) : undefined
  const outcome = rec ? publicText(rec.outcome) : undefined
  const id = rec && typeof rec.id === 'string' ? rec.id.trim() : ''
  const attempts = rec && typeof rec.attempts === 'number' && rec.attempts > 1 ? rec.attempts : undefined
  const dependsOn = rec ? stringList(rec.dependsOn) : []
  return {
    label,
    ...(state ? { state } : {}),
    ...(outcome ? { outcome } : {}),
    ...(id ? { id } : {}),
    ...(attempts ? { attempts } : {}),
    ...(dependsOn.length ? { dependsOn } : {}),
  }
}

function parseSteps(raw: unknown): TaskStepView[] {
  if (!Array.isArray(raw)) return []
  const pending: Array<{ step: TaskStepView; depIds: string[] }> = []
  const labels = new Map<string, string>()
  for (const item of raw) {
    const rec = asRecord(item)
    const step = parseStep(item)
    if (!step) continue
    if (step.id) labels.set(step.id, step.label)
    const depIds = step.dependsOn?.length
      ? []
      : rec && Array.isArray(rec.depends_on)
        ? rec.depends_on.filter((d): d is string => typeof d === 'string' && Boolean(d.trim()))
        : []
    pending.push({ step, depIds })
  }
  return pending.map(({ step, depIds }) => {
    if (!depIds.length) return step
    const dependsOn = depIds.map((id) => labels.get(id) ?? id).filter(Boolean)
    return { ...step, ...(dependsOn.length ? { dependsOn } : {}) }
  })
}

function parseWorkflow(raw: unknown): {
  steps: TaskStepView[]
  tools: string[]
  planning?: string
  humanInput?: string
} | null {
  const workflow = asRecord(raw)
  if (!workflow) return null
  if (!Array.isArray(workflow.steps) && !asRecord(workflow.data)) return null
  const steps = parseSteps(workflow.steps)
  const data = asRecord(workflow.data)
  const tools = parseToolNames(data?.tools)
  const planned = data ? stringList(data.planned) : []
  const planning = planned.length ? planned.join(' · ') : undefined
  const waitingApproval = String(workflow.state ?? '') === 'waiting_approval'
    || steps.some((step) => step.state === 'waiting_approval')
  const approvalOutcome = steps.find((step) => step.state === 'waiting_approval')?.outcome
  const humanInput = waitingApproval
    ? (approvalOutcome || 'This step needs your approval before it can continue.')
    : undefined
  return {
    steps,
    tools,
    ...(planning ? { planning } : {}),
    ...(humanInput ? { humanInput } : {}),
  }
}

export function parseTaskProgress(raw: unknown): TaskProgressView | null {
  const envelope = asRecord(raw)
  if (!envelope) return null
  const nested = asRecord(envelope.progress)
  const row = nested && envelope.documents === undefined && envelope.steps === undefined
    && envelope.goal === undefined && envelope.events === undefined
    && envelope.workflow === undefined
    ? nested
    : envelope
  const workflow = parseWorkflow(row.workflow)
  const goal = publicText(row.goal ?? row.objective)
  const planning = publicText(row.planning ?? row.plan) ?? workflow?.planning
  const waiting = publicText(row.waiting)
  const humanInput = publicText(row.human_input ?? row.needs_input ?? row.humanInput) ?? workflow?.humanInput
  const uncertain = publicText(row.uncertain) ?? (row.uncertain === true ? 'Some of this is uncertain.' : undefined)
  const documents = stringList(row.documents ?? row.files)
  const tools = uniqueNames(parseToolNames(row.tools), parseToolNames(row.tool_history), workflow?.tools ?? [])
  const artifacts = stringList(row.artifacts)
  const dependencies = stringList(row.dependencies)
  const model = publicText(row.model ?? row.active_model)
  const events = parseEvents(row.events)
  const steps = workflow ? workflow.steps : parseSteps(row.steps)
  const stage = jobStageLabel(typeof row.stage === 'string' ? row.stage : undefined)
  const note = publicText(row.note)
  const structured = Boolean(goal || planning || humanInput || documents.length || tools.length || artifacts.length || steps.length || model || dependencies.length)
  if (!structured) {
    const limitedWaiting = waiting || note || stage
    if (!limitedWaiting && !uncertain && events.length === 0) return null
    return {
      documents: [],
      steps: [],
      tools: [],
      artifacts: [],
      events,
      dependencies: [],
      ...(limitedWaiting ? { waiting: limitedWaiting } : {}),
      ...(uncertain ? { uncertain } : {}),
      limited: true,
    }
  }
  return {
    ...(goal ? { goal } : {}),
    ...(planning ? { planning } : {}),
    documents,
    steps,
    tools,
    artifacts,
    events,
    dependencies,
    ...(model ? { model } : {}),
    ...(waiting ? { waiting } : !waiting && note ? { waiting: note } : {}),
    ...(uncertain ? { uncertain } : {}),
    ...(humanInput ? { humanInput } : {}),
    requiresHumanReview: row.requires_human_review === true || row.needs_human_input === true || row.requiresHumanReview === true,
  }
}

export function cancelFeedback(ack: JobCancelAck): string {
  if (ack.state === 'stopped') return publicText(ack.failure?.message) || 'The job was cancelled before it ran.'
  if (ack.state === 'requested') {
    return ack.message || 'Cancellation was requested. The current step may still finish.'
  }
  if (ack.state === 'completed' || ack.state === 'needs_review' || ack.state === 'failed') {
    return 'The job already finished.'
  }
  return publicText(ack.message) || 'Cancellation was requested.'
}

function errorStatus(err: unknown): number | null {
  if (err && typeof err === 'object' && 'status' in err) {
    const status = (err as { status: unknown }).status
    if (typeof status === 'number') return status
  }
  return null
}

export function isStatusOutage(err: unknown): boolean {
  const status = errorStatus(err)
  return status === 0 || status === 502 || status === 503
}

function errorMessage(err: unknown): string {
  return err instanceof Error && err.message ? err.message.trim() : ''
}

export function isTransientResultUnavailable(err: unknown): boolean {
  const msg = errorMessage(err)
  return errorStatus(err) === 503 && /temporarily unavailable|output is unavailable|retry or rerun/i.test(msg)
}

export function isCancelUnsupported(err: unknown): boolean {
  const status = errorStatus(err)
  return status === 404 || status === 405
}

export async function fetchJobResult<T>(
  getResult: (jobId: string) => Promise<T>,
  jobId: string,
  wait: (ms: number) => Promise<void> = (ms) => new Promise((r) => setTimeout(r, ms)),
  attempts = 4,
): Promise<T> {
  let last: unknown
  for (let i = 0; i < attempts; i++) {
    try {
      return await getResult(jobId)
    } catch (e) {
      last = e
      if (!isTransientResultUnavailable(e) || i === attempts - 1) throw e
      await wait(400 * (i + 1))
    }
  }
  throw last
}
