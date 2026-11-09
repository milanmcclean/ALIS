// Runtime copy for a local model. Only maps fields the BFF actually sends.
// Presence on /api/engines means installed. `loaded` is Ollama residency (ollama ps),
// not "broken" when false. vLLM/Nemotron is serving only when the backend says so
// (`runtime_state`, `resident`, or `serving`) — never because it is configured or cached.

export const ENGINE_RUNTIME_STATES = [
  'not_installed',
  'installed',
  'configured',
  'available_to_serve',
  'loading',
  'resident',
  'busy',
  'capacity_constrained',
  'unavailable',
  'unreachable',
  'faulted',
  'disabled',
  'unsupported',
] as const

export type EngineRuntimeState = (typeof ENGINE_RUNTIME_STATES)[number]

export interface EngineRuntimeInput {
  loaded?: boolean
  fits_now?: boolean
  fits_ever?: boolean
  disabled?: boolean
  runtime_state?: string | null
  resident?: boolean
  serving?: boolean
}

const FAULTED = new Set(['faulted', 'error'])
const UNREACHABLE = new Set(['unreachable', 'timeout'])
const NOT_SERVING = new Set(['not_running'])

export function engineRuntimeState(engine: EngineRuntimeInput, opts?: { switching?: boolean }): EngineRuntimeState {
  const reported = (engine.runtime_state ?? '').trim().toLowerCase()
  if (engine.disabled === true || reported === 'disabled') return 'disabled'
  if (reported === 'unsupported') return 'unsupported'
  if (reported === 'not_installed' || reported === 'missing') return 'not_installed'
  if (FAULTED.has(reported)) return 'faulted'
  if (UNREACHABLE.has(reported)) return 'unreachable'
  if (opts?.switching || reported === 'starting' || reported === 'loading') return 'loading'
  if (reported === 'busy') return 'busy'
  if (reported === 'resident' || engine.resident === true || engine.serving === true) return 'resident'
  if (engine.loaded === true && !NOT_SERVING.has(reported)) return 'resident'
  if (NOT_SERVING.has(reported)) return 'configured'
  if (reported === 'unconfigured' || reported === 'unavailable') return 'unavailable'
  if (reported === 'available') return 'available_to_serve'
  if (engine.fits_ever === false) return 'unavailable'
  if (engine.fits_now === false) return 'capacity_constrained'
  if (engine.fits_now === true) return 'available_to_serve'
  return 'installed'
}

export function engineRuntimeLabel(engine: EngineRuntimeInput, opts?: { switching?: boolean }): string {
  switch (engineRuntimeState(engine, opts)) {
    case 'disabled': return 'Disabled by admin'
    case 'faulted': return 'Faulted'
    case 'loading': return 'Loading'
    case 'busy': return 'Busy'
    case 'resident': return 'Resident'
    case 'unavailable': return 'Unavailable'
    case 'unreachable': return 'Unreachable'
    case 'unsupported': return 'Unsupported for this task'
    case 'not_installed': return 'Not installed'
    case 'capacity_constrained': return 'Waiting for capacity'
    case 'available_to_serve': return 'Installed, not resident'
    case 'configured': return 'Configured, not serving'
    default: return 'Installed, not resident'
  }
}

export function engineIsSelectable(engine: EngineRuntimeInput, opts?: { switching?: boolean }): boolean {
  const state = engineRuntimeState(engine, opts)
  return state === 'resident' || state === 'available_to_serve' || state === 'installed'
}

const BLOCKED = new Set<EngineRuntimeState>(['disabled', 'faulted', 'unavailable', 'unsupported', 'not_installed'])

export function engineChoiceBlocked(engine: EngineRuntimeInput, opts?: { switching?: boolean }): boolean {
  return BLOCKED.has(engineRuntimeState(engine, opts))
}

export function engineUnavailableChoice(engine: { name: string; parameters?: string | null }, state: EngineRuntimeState): string {
  const label = engine.name.split(':')[0]
  switch (state) {
    case 'capacity_constrained':
    case 'busy':
      return `${label} is waiting for capacity. Wait, or pick another approved model.`
    case 'configured':
      return `${label} is configured but not serving. Wait for it to come up, or pick another approved model.`
    case 'unreachable':
      return `${label} is unreachable. Wait and try again, or pick another approved model.`
    case 'loading':
      return `${label} is still loading.`
    default:
      return `${label} is not available to load right now. Pick another approved model.`
  }
}
