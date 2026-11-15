// User-initiated web-search panel — the reachable end-to-end surface for the confined search
// airlock. Calls /api/websearch (which runs the full pipeline against the placeholder no-log
// provider) and renders the cited UNTRUSTED result with WebSearchResult (sanitized).
// The capability is off by default; when off, the panel says so and does nothing.
// The model never opens this — only this explicit user action does.
import { useEffect, useState } from 'react'
import { api } from '../api/client'
import { WebSearchResult } from './WebSearchResult'
import { WebSearchTrigger } from './WebSearchTrigger'
import type { WebSearchMaterial } from '../lib/websearch'

export function WebSearchPanel() {
  const [enabled, setEnabled] = useState<boolean | null>(null) // null = unknown until probed
  const [query, setQuery] = useState('')
  const [busy, setBusy] = useState(false)
  const [material, setMaterial] = useState<WebSearchMaterial | null>(null)
  const [note, setNote] = useState<string | null>(null)

  // probe the capability state once (a no-query call returns the disabled/enabled state). A definitive 503 is
  // the deployment's "off / not available here" answer -> show off. Any OTHER failure (network drop, 502, 500)
  // means we COULDN'T CHECK -> stay unknown and say so, rather than asserting the feature is off when it may
  // simply be unreachable for a moment.
  useEffect(() => {
    api.websearch('probe')
      .then((r) => setEnabled(r.enabled))
      .catch((e) => {
        if ((e as { status?: number })?.status === 503) setEnabled(false)
        else { setEnabled(null); setNote("Couldn't check web search availability — try again.") }
      })
  }, [])

  async function run() {
    const q = query.trim()
    if (!q || busy) return
    setBusy(true); setNote(null); setMaterial(null)
    try {
      const r = await api.websearch(q)
      if (!r.enabled) { setEnabled(false); setNote(r.reason ?? 'Web search is off.') }
      else if (r.error) { setNote(`Search refused: ${r.error}`) }
      else {
        setMaterial({
          untrusted: true,
          summary: r.summary ?? '',
          citations: (r.citations ?? []).map((c) => ({ url: c.url, title: c.title ?? undefined })),
        })
      }
    } catch {
      setNote('Could not reach web search.')
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="w-full flex flex-col gap-3 rounded-lg border border-line bg-paper-2/30 p-4">
      <div className="flex items-center justify-between gap-3">
        <div className="flex flex-col">
          <span className="text-[0.92rem] text-ink-2">Search the web</span>
          <span className="text-caption text-ink-3">
            Confined airlock · results are untrusted &amp; cited{enabled === false ? ' · not enabled (off)' : ''}
          </span>
        </div>
        <WebSearchTrigger enabled={!!enabled} onSearch={run} />
      </div>

      {enabled && (
        <div className="flex items-end gap-2">
          <input
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            onKeyDown={(e) => { if (e.key === 'Enter') run() }}
            maxLength={256}
            placeholder="What should I look up on the web?"
            aria-label="Web search query"
            className="flex-1 h-9 px-3 rounded-md bg-paper border border-line text-[0.9rem] text-ink
                       placeholder:text-ink-3 outline-none focus:border-ink transition-colors"
          />
          <button
            onClick={run}
            disabled={busy || !query.trim()}
            className="h-9 px-4 rounded-md bg-ink text-paper text-micro uppercase tracking-wide2
                       hover:bg-white disabled:opacity-40 transition-all focus-quiet"
          >
            {busy ? 'Searching…' : 'Search'}
          </button>
        </div>
      )}

      {note && <div className="text-caption text-ink-3">{note}</div>}
      {material && <WebSearchResult material={material} />}
    </div>
  )
}
