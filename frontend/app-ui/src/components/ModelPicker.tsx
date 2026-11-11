// Which model answers you: a quiet label under the composer that opens upward, with the rest under More models. Each
// user has their own choice. The models run on one shared machine, so a switch can make someone wait, and this says so
// and shows how long it took.
import { useCallback, useEffect, useRef, useState } from 'react'
import { api, ApiError } from '../api/client'
import { engineChoiceBlocked, engineIsSelectable, engineRuntimeLabel, engineRuntimeState, engineUnavailableChoice } from '../lib/models'
import type { Engine, EngineRouting } from '../types'
import { ChevronIcon } from './icons'

// "qwen3-vl:32b-instruct-q8_0" with 33.4B parameters reads as "Qwen3-VL 33.4B". The full name stays one level down.
export function modelLabel(engine: Pick<Engine, 'name' | 'parameters'>) {
  const base = engine.name.split(':')[0].replace(/-([a-z]{1,3})$/, (_, s: string) => `-${s.toUpperCase()}`)
  return `${base.charAt(0).toUpperCase()}${base.slice(1)}${engine.parameters ? ` ${engine.parameters}` : ''}`
}

function Check() {
  return (
    <svg width={16} height={16} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={2} strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" className="shrink-0 text-ink">
      <path d="M5 12.5 10 17.5 19 7" />
    </svg>
  )
}

export function ModelPicker() {
  const [engines, setEngines] = useState<Engine[]>([])
  const [selected, setSelected] = useState<string | null>(null)
  const [available, setAvailable] = useState(true)
  const [routing, setRouting] = useState<Record<string, EngineRouting>>({})
  const [open, setOpen] = useState(false)
  const [more, setMore] = useState(false)
  const [switching, setSwitching] = useState<string | null>(null)
  const [note, setNote] = useState<{ kind: 'ok' | 'err'; text: string } | null>(null)
  const box = useRef<HTMLDivElement>(null)

  const load = useCallback(async () => {
    try {
      const r = await api.engines()
      setEngines(r.engines)
      setSelected(r.selected)
      setAvailable(r.available !== false)
      setRouting(r.routing ?? {})
    } catch {
      setEngines([])
      setSelected(null)
      setAvailable(false)
    }
  }, [])
  useEffect(() => { load() }, [load])
  useEffect(() => { if (open) load() }, [open, load])
  useEffect(() => {
    function away(e: MouseEvent) {
      if (box.current && !box.current.contains(e.target as Node)) { setOpen(false); setMore(false) }
    }
    function escape(e: KeyboardEvent) {
      if (e.key === 'Escape') { setOpen(false); setMore(false) }
    }
    document.addEventListener('mousedown', away)
    document.addEventListener('keydown', escape)
    return () => {
      document.removeEventListener('mousedown', away)
      document.removeEventListener('keydown', escape)
    }
  }, [])

  async function choose(engine: Engine) {
    if (engine.id === selected || switching) return
    const state = engineRuntimeState(engine)
    if (!engineIsSelectable(engine)) {
      setNote({ kind: 'err', text: engineUnavailableChoice(engine, state) })
      return
    }
    setSwitching(engine.id)
    setNote(null)
    try {
      const r = await api.setEngine(engine.id)
      setSelected(engine.id)
      setNote({ kind: 'ok', text: r.already_loaded ? `${modelLabel(engine)} was already loaded.` : `${modelLabel(engine)} loaded in ${r.seconds} s.` })
      await load()
    } catch (e) {
      setNote({ kind: 'err', text: e instanceof ApiError ? e.message : "That model couldn't be loaded." })
    } finally {
      setSwitching(null)
    }
  }

  if (engines.length === 0) {
    return (
      <div data-testid="model-picker" className="relative shrink-0">
        <span data-testid="model-unavailable" className="h-7 px-2.5 text-caption text-ink-3">
          {available ? 'No local models are offered right now.' : 'Local models are unavailable right now.'}
        </span>
      </div>
    )
  }
  const current = engines.find((e) => e.id === selected)
  const fallback = current ? null : engines.find((e) => e.is_default) ?? engines[0]
  const shown = current ?? fallback
  const selectionMissing = Boolean(selected && !current && fallback)
  // What is actually resident on the shared machine right now — not merely what's selected. Shown so the
  // reader always knows what's loaded, even when it isn't their current choice.
  const loadedNow = engines.filter((e) => engineRuntimeState(e) === 'resident')
  const heavy = routing.heavy
  const everyday = routing.everyday
  const heavyFallback = heavy && heavy.resident !== true && (heavy.state === 'not_running' || heavy.state === 'unreachable' || heavy.state === 'timeout' || heavy.available === false)
    ? `The heavy model${heavy.model ? ` (${heavy.model})` : ''} is configured but not serving. Everyday answers use ${everyday?.model || 'the selected local model'}.`
    : null
  const noteLine = note && (
    <div data-testid="model-note" className={`px-3 pb-2 text-micro ${note.kind === 'ok' ? 'text-ink-2' : 'text-[#e6a8a8]'}`}>{note.text}</div>
  )
  return (
    <div ref={box} className="relative shrink-0" data-testid="model-picker">
      <button
        onClick={() => { setOpen(!open); setMore(false) }}
        aria-expanded={open}
        aria-haspopup="menu"
        data-testid="model-button"
        className={`h-7 px-2.5 rounded-md text-caption transition-colors focus-quiet flex items-center gap-1.5
                    ${open ? 'bg-surface text-ink' : 'text-ink-2 hover:text-ink hover:bg-surface/70'}`}
      >
        <span className="max-w-[220px] truncate">{switching ? 'Loading…' : shown ? modelLabel(shown) : 'Choose a model'}</span>
      </button>

      {open && (
        <div role="menu" data-testid="model-menu"
          className="absolute right-0 bottom-full mb-2 z-40 w-[250px] rounded-xl border border-line bg-paper-2 shadow-2xl animate-fade-in">
          <div data-testid="model-loaded-now" className="px-3.5 py-2 text-micro border-b border-line-soft leading-relaxed">
            {loadedNow.length ? (
              <span className="text-ink-3">Loaded now · <span className="text-ink-2">{loadedNow.map(modelLabel).join(', ')}</span></span>
            ) : (
              <span className="text-ink-3">Nothing is loaded right now.</span>
            )}
          </div>
          {shown && (
            <div className="flex items-center gap-3 px-3.5 py-2 text-caption text-ink border-b border-line-soft" title={shown.name}>
              <span className="flex-1 min-w-0">
                <span className="block truncate">{switching ? 'Loading…' : modelLabel(shown)}</span>
                {/* Selected is not the same as loaded: show the selected model's authoritative runtime
                    state so this agrees with More Models, Compute Status and the admin console. */}
                <span className="block text-micro text-ink-3 truncate" data-testid="selected-runtime">
                  {switching === shown.id ? 'Loading' : `Selected · ${engineRuntimeLabel(shown, { switching: switching === shown.id })}`}
                </span>
              </span>
              <Check />
            </div>
          )}
          {selectionMissing && fallback && (
            <p data-testid="model-selection-missing" className="px-3.5 py-2 text-micro text-ink-3 leading-relaxed border-b border-line-soft">
              Your last choice isn’t available. Answers use {modelLabel(fallback)} until you pick another approved model.
            </p>
          )}
          {!more && noteLine && <div className="pt-2">{noteLine}</div>}
          <button
            role="menuitem"
            onClick={() => setMore(!more)}
            aria-expanded={more}
            data-testid="model-more"
            className={`w-full flex items-center gap-3 px-3.5 h-11 text-caption rounded-b-xl transition-colors focus-quiet
                        ${more ? 'bg-surface text-ink' : 'text-ink-2 hover:text-ink hover:bg-surface/60'}`}
          >
            <span className="flex-1 text-left">More models</span>
            <ChevronIcon size={15} dir="right" />
          </button>

          {more && (
            <div data-testid="model-list"
              className="absolute right-full bottom-0 mr-2 w-[340px] max-w-[calc(100vw-96px)] max-md:right-0 max-md:bottom-full max-md:mr-0 max-md:mb-2 rounded-xl border border-line bg-paper-2 shadow-2xl animate-fade-in">
              <div className="py-1">
                {engines.map((e) => (
                  <button
                    key={e.id}
                    role="menuitemradio"
                    aria-checked={e.id === selected}
                    onClick={() => choose(e)}
                    disabled={engineChoiceBlocked(e) || !!switching}
                    title={e.name}
                    data-testid={`engine-${e.name}`}
                    data-runtime-state={engineRuntimeState(e, { switching: switching === e.id })}
                    className="w-full text-left flex items-center gap-3 px-3.5 py-2 hover:bg-surface/60 disabled:opacity-50 disabled:hover:bg-transparent transition-colors focus-quiet"
                  >
                    <span className="flex-1 min-w-0">
                      <span className="block text-caption text-ink truncate">{modelLabel(e)}{e.is_default ? <span className="text-ink-3"> · default</span> : null}</span>
                      <span className="block text-micro text-ink-3 truncate" data-testid="engine-runtime" aria-live="polite">
                        {['On-prem', e.size_gb != null ? `${e.size_gb} GB` : null, e.vision ? 'built for images' : null,
                          engineRuntimeLabel(e, { switching: switching === e.id }),
                          e.last_load_seconds ? `last load ${e.last_load_seconds} s` : null].filter(Boolean).join(' · ')}
                      </span>
                    </span>
                    {e.id === selected && <Check />}
                  </button>
                ))}
              </div>
              {noteLine}
              {heavyFallback && (
                <p data-testid="model-fallback" className="px-3.5 py-2 text-micro text-ink-3 leading-relaxed border-t border-line-soft">
                  {heavyFallback}
                </p>
              )}
              <div data-testid="model-help" className="px-3.5 py-2.5 border-t border-line-soft text-micro text-ink-3 leading-relaxed">
                Switching changes which model answers you. They share one machine, so a switch can load or unload a model. Scanned sheets use the vision model. Embeddings and the parse service are used by document processing on the compute node when those services are actually running; they are not chat models.
              </div>
            </div>
          )}
        </div>
      )}
    </div>
  )
}
