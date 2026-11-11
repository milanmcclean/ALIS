// The compute status line: one sentence from the BFF's /api/status answer.

export type ComputeGate = {
  admitting: boolean
  phase: string | null
  maintenance: { reason: string; until: string | null } | null
}

export type ComputeStatusResponse = {
  orchestrator: string
  queue: Record<string, number> | null
  pending?: number | null
  gate?: ComputeGate | null
}

export const COMPUTE_STATUS_TEXT =
  /Compute available|Compute node unavailable|Compute node starting|Compute node in maintenance|Compute status unknown/

export function computeStatusText(r: ComputeStatusResponse): string {
  if (r.orchestrator === 'down') return 'Compute node unavailable'
  const gate = r.gate
  if (gate?.maintenance) return `Compute node in maintenance · ${gate.maintenance.reason}`
  if (gate && !gate.admitting && gate.phase === 'starting') return 'Compute node starting…'
  const queued = r.queue?.queued ?? r.pending ?? 0
  const running = r.queue?.running ?? 0
  const active = queued + running
  if (active > 0) return `Compute available · ${active} job${active === 1 ? '' : 's'} on the node`
  return 'Compute available'
}
