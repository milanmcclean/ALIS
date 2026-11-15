// "Find across your work" — INLINE on the landing (this replaces the old search
// popup). Distinct from the sidebar (which is for DOING); this is for FINDING
// things you can't just click to: past conversations, uploaded documents, the organization's
// knowledge archive, and prior job results. NO capabilities here.
//
// Real scope tabs (All / Conversations / Documents / Knowledge / Results) choose
// what's searched; each scope's working × removes it (UiProvider.removedScopes,
// session) and excludes it; "All" resets + restores. Backend: GET /api/search?q=
// (per-user). Conversations, uploaded documents, and job results are live SQLite.
// Knowledge matches archive document names, not corpus text. The large faint white
// MD monogram sits behind as a watermark.
import { useEffect, useRef, useState } from 'react'
import { useChat } from '../state/chat'
import { useUi } from '../state/ui'
import { api } from '../api/client'
import { Mark } from './Logo'
import { CloseIcon, SearchIcon } from './icons'
import type { SearchHit, SearchResponse } from '../types'

const SCOPES = [
  { id: 'conversations', label: 'Conversations' },
  { id: 'documents', label: 'Documents' },
  { id: 'knowledge', label: 'Knowledge' },
  { id: 'results', label: 'Results' },
  { id: 'reviews', label: 'Reviews' },
]

function emptyScopeCopy(scopeId: string, query: string): string {
  if (scopeId === 'knowledge') {
    return query
      ? 'No archive document names matched. This search does not read corpus text.'
      : 'Type a document name to search the archive filenames.'
  }
  if (scopeId === 'reviews') {
    return query
      ? 'No flagged reviews matched.'
      : 'Flagged results that need sign-off appear here.'
  }
  return query ? 'No matches.' : 'Nothing here yet.'
}

export function FindYourWork() {
  const { openConversation, modes, selectMode, setDraft, focusComposer } = useChat()
  const { removedScopes, removeScope, resetScopes, closeSearch } = useUi()
  const [query, setQuery] = useState('')
  const [selected, setSelected] = useState<string>('all') // 'all' | scope id
  const [data, setData] = useState<SearchResponse | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const inputRef = useRef<HTMLInputElement>(null)
  const abortRef = useRef<AbortController | null>(null)
  const cancelledByUser = useRef(false)

  // focus the input when the modal mounts (opened via sidebar Search / ⌘K)
  useEffect(() => {
    requestAnimationFrame(() => inputRef.current?.focus())
  }, [])

  // debounced live fetch; a slower earlier response must not replace a newer query
  useEffect(() => {
    let alive = true
    abortRef.current?.abort()
    const ac = new AbortController()
    abortRef.current = ac
    cancelledByUser.current = false
    setLoading(true)
    setError(null)
    const t = setTimeout(() => {
      api.search(query, ac.signal).then((r) => {
        if (!alive) return
        setData(r)
        setError(null)
      }).catch((e) => {
        if (!alive) return
        const aborted = ac.signal.aborted || (e && typeof e === 'object' && 'name' in e && e.name === 'AbortError')
        if (aborted) {
          if (cancelledByUser.current) setData(null)
          return
        }
        setData(null)
        setError('Search could not be completed.')
      }).finally(() => { if (alive) setLoading(false) })
    }, 160)
    return () => { alive = false; clearTimeout(t); ac.abort() }
  }, [query])

  const visibleScopes = SCOPES.filter((s) => !removedScopes.includes(s.id))
  const shown = selected === 'all' ? visibleScopes : visibleScopes.filter((s) => s.id === selected)

  function openHit(hit: SearchHit) {
    closeSearch()
    if (hit.kind === 'archive') {
      // an archive document isn't a place to go: ask about it, grounded in the archive
      const qa = modes.find((m) => m.id === 'knowledge_qa')
      if (qa) selectMode(qa)
      setDraft(`What does ${hit.title} say about `)
      focusComposer()
      return
    }
    openConversation(hit.conversation_id ?? hit.id)
  }

  return (
    <div
      data-testid="find-your-work"
      className="relative rounded-xl border border-line bg-paper overflow-hidden"
    >
      {/* white MD monogram watermark — visible-but-subtle (opacity 0.08, ~420px,
          z-0 behind the z-10 content, above the panel bg) */}
      <div
        data-testid="search-watermark"
        aria-hidden="true"
        className="pointer-events-none absolute -bottom-8 -right-4 z-0 opacity-[0.08] select-none"
      >
        <Mark width={420} />
      </div>

      <div className="relative z-10 p-7">
        {/* query row */}
        <div className="flex items-center gap-3 border-b border-line pb-4">
          <span className="text-ink-3">
            <SearchIcon size={20} />
          </span>
          <input
            ref={inputRef}
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Find across your work…"
            aria-label="Find across your work"
            className="flex-1 bg-transparent text-ink text-[1.05rem] placeholder:text-ink-3 outline-none"
          />
          {loading && (
            <button
              type="button"
              data-testid="search-cancel"
              onClick={() => {
                cancelledByUser.current = true
                abortRef.current?.abort()
              }}
              className="label-caps text-ink-3 hover:text-ink focus-quiet shrink-0"
            >
              Cancel
            </button>
          )}
        </div>

        {/* scope tabs — spaced well below the input */}
        <div className="mt-7">
          <div className="label-caps mb-3">Search across</div>
          <div className="flex flex-wrap items-center gap-2.5">
            <button
              onClick={() => {
                setSelected('all')
                resetScopes()
              }}
              className={`px-4 py-1.5 rounded-full border text-caption transition-colors duration-250 ease-glide focus-quiet
                ${selected === 'all' ? 'border-ink text-ink bg-surface/70' : 'border-line text-ink-2 hover:border-line-strong hover:text-ink'}`}
            >
              All
            </button>

            {visibleScopes.map((s) => {
              const on = selected === s.id
              return (
                <span
                  key={s.id}
                  data-testid="scope-tab"
                  className={`inline-flex items-center rounded-full border text-caption transition-colors duration-250 ease-glide
                    ${on ? 'border-ink text-ink bg-surface/70' : 'border-line text-ink-2 hover:border-line-strong'}`}
                >
                  <button onClick={() => setSelected(s.id)} className="pl-4 pr-2 py-1.5 rounded-l-full focus-quiet">
                    {s.label}
                  </button>
                  <button
                    data-testid="scope-remove"
                    onClick={() => {
                      removeScope(s.id)
                      if (selected === s.id) setSelected('all')
                    }}
                    title={`Remove ${s.label}`}
                    aria-label={`Remove ${s.label} scope`}
                    className="pr-2.5 pl-1 py-1.5 rounded-r-full text-ink-3 hover:text-ink hover:bg-surface/70 transition-colors duration-250 ease-glide focus-quiet"
                  >
                    <CloseIcon size={14} />
                  </button>
                </span>
              )
            })}
          </div>
        </div>

        {/* results — grouped by scope */}
        <div className="mt-6 max-h-[46vh] overflow-y-auto -mx-2 px-2 flex flex-col gap-6" aria-busy={loading}>
          {error && (
            <div role="alert" data-testid="search-error" className="text-caption text-ink-3 px-1 py-2">
              {error}
            </div>
          )}
          {shown.length === 0 && (
            <div className="text-caption text-ink-3 px-1 py-6 text-center">
              No scopes selected — choose <span className="text-ink">All</span> to bring them back.
            </div>
          )}
          {!error && shown.map((scope) => {
            const g = data?.groups[scope.id]
            return (
              <section key={scope.id}>
                <div className="label-caps mb-2 px-1">
                  {scope.label}
                  {g && g.status === 'ok' && <span className="text-ink-3"> · {g.items.length}</span>}
                </div>

                {loading ? (
                  <div className="text-caption text-ink-3 px-1 py-1" aria-live="polite">Searching…</div>
                ) : !data ? (
                  <div className="text-caption text-ink-3 px-1 py-2">Search stopped. Type to search again.</div>
                ) : !g ? (
                  <div className="text-caption text-ink-3 px-1 py-2">This source is not in the response.</div>
                ) : g.status !== 'ok' ? (
                  <div data-testid={`search-${scope.id}-note`} className="text-caption text-ink-3 px-1 py-2 italic">{g.note}</div>
                ) : g.items.length === 0 ? (
                  <div className="text-caption text-ink-3 px-1 py-2">
                    {emptyScopeCopy(scope.id, query)}
                  </div>
                ) : (
                  g.items.map((hit) => (
                    <button
                      key={hit.id}
                      data-testid="search-hit"
                      onClick={() => openHit(hit)}
                      className="w-full text-left px-3 py-2.5 rounded-md flex items-start justify-between gap-4
                                 text-ink-2 hover:text-ink hover:bg-surface/60 transition-colors duration-250 ease-glide focus-quiet"
                    >
                      <span className="min-w-0">
                        <span className="block truncate text-[0.92rem] text-ink">{hit.title}</span>
                        {hit.snippet && (
                          <span className="block truncate text-caption text-ink-3 mt-0.5">{hit.snippet}</span>
                        )}
                      </span>
                      <span className="label-caps shrink-0 mt-0.5">
                        {hit.requires_human_review ? 'Review' : (hit.mode ?? '').replace(/_/g, ' ')}
                      </span>
                    </button>
                  ))
                )}
              </section>
            )
          })}
        </div>
      </div>
    </div>
  )
}
