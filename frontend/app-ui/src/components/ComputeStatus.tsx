import { useEffect, useState } from 'react'
import { api } from '../api/client'
import { computeStatusText } from '../lib/status'

export function ComputeStatus() {
  const [text, setText] = useState<string>('Checking the compute node…')

  useEffect(() => {
    let alive = true
    async function load() {
      try {
        const r = await api.status()
        if (!alive) return
        setText(computeStatusText(r))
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
