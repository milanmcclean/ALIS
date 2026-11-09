import { useEffect, useState } from 'react'
import { api } from '../api/client'

export function ComputeStatus() {
  const [text, setText] = useState<string>('Checking the compute node…')

  useEffect(() => {
    let alive = true
    async function load() {
      try {
        const r = await api.status()
        if (!alive) return
        if (r.orchestrator === 'down') {
          setText('Compute node unavailable')
          return
        }
        const queued = r.queue?.queued ?? r.pending ?? 0
        const running = r.queue?.running ?? 0
        if (queued + running > 0) {
          setText(`Compute available · ${queued + running} job${queued + running === 1 ? '' : 's'} on the node`)
        } else {
          setText('Compute available')
        }
      } catch {
        if (alive) setText('Compute status unknown')
      }
    }
    load()
    const id = window.setInterval(load, 10000)
    return () => { alive = false; window.clearInterval(id) }
  }, [])

  return (
    <p data-testid="compute-status" className="text-micro text-ink-3 tracking-wide1" aria-live="polite">
      {text}
    </p>
  )
}
