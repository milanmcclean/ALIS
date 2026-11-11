// The compute status line: one sentence from the BFF's /api/status answer.

export type ComputeGate = {
  admitting: boolean
  phase: string | null
  maintenance: { reason: string; until: string | null } | null
}

export type ComputeAlerts = {
  active: string[]
  queue: { state: string; downForS: number | null } | null
}

export type ComputeStatusResponse = {
  orchestrator: string
  queue: Record<string, number> | null
  pending?: number | null
  gate?: ComputeGate | null
  alerts?: ComputeAlerts | null
}

export const COMPUTE_STATUS_TEXT =
  /Compute available|Compute node unavailable|Compute node starting|Compute node in maintenance|Compute node degraded|Compute status unknown/

const ALERT_NAMES: Record<string, string> = { redis: 'queue store unavailable' }

export function computeStatusText(r: ComputeStatusResponse): string {
  if (r.orchestrator === 'down') return 'Compute node unavailable'
  const gate = r.gate
  if (gate?.maintenance) return `Compute node in maintenance · ${gate.maintenance.reason}`
  if (gate && !gate.admitting && gate.phase === 'starting') return 'Compute node starting…'
  const active = r.alerts?.active ?? []
  if (active.length > 0) return `Compute node degraded · ${active.map((a) => ALERT_NAMES[a] ?? `${a} unavailable`).join(', ')}`
  const queued = r.queue?.queued ?? r.pending ?? 0
  const running = r.queue?.running ?? 0
  const onNode = queued + running
  if (onNode > 0) return `Compute available · ${onNode} job${onNode === 1 ? '' : 's'} on the node`
  return 'Compute available'
}
