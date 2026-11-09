// User-initiated web-search trigger. The ONLY way a search fires is an explicit
// human click here — the model NEVER opens the search airlock. Disabled by default (the capability
// is OFF until deployed); when disabled it conveys that state accessibly
// and does nothing. Not yet wired to the live proxy/orchestrator hand-off (Phase-2 checkpoint:
// "before the hand-off is fully wired live").
import { SearchIcon } from './icons'

export function WebSearchTrigger({
  enabled = false,
  onSearch,
}: {
  enabled?: boolean
  onSearch?: (intent: string) => void
}) {
  const disabled = !enabled || !onSearch
  return (
    <button
      type="button"
      data-testid="web-search-trigger"
      disabled={disabled}
      aria-disabled={disabled}
      title={disabled ? 'Web search is not enabled here' : 'Search the web'}
      onClick={() => { if (!disabled) onSearch?.('') }}
      className="inline-flex items-center gap-2 h-9 px-3 rounded-md border border-line text-caption
                 text-ink-2 hover:text-ink hover:border-line-strong transition-colors duration-250
                 ease-glide disabled:opacity-45 disabled:cursor-not-allowed disabled:hover:text-ink-2
                 disabled:hover:border-line focus-quiet"
    >
      <SearchIcon size={14} />
      <span>Search the web</span>
      {disabled && (
        <span className="label-caps text-ink-3 !tracking-wide1">not enabled</span>
      )}
    </button>
  )
}
