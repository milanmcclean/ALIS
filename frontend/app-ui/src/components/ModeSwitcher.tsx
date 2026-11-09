// The capabilities as clear named modes with thin-line icons. In the full
// sidebar: icon + label on a rounded row, the active mode warmed with an ink
// left-rule that scales in. Collapsed: centered icon only, with a tooltip.
import { useChat } from '../state/chat'
import { CapabilityIcon } from './icons'

export function ModeSwitcher({ collapsed = false }: { collapsed?: boolean }) {
  const { modes: allModes, mode, selectMode } = useChat()
  // CAPABILITIES = the specialized tools only; the general assistant is the
  // neutral home (hidden mode), not a sidebar item.
  const modes = allModes.filter((m) => !m.hidden)

  if (collapsed) {
    return (
      <div className="flex flex-col items-center gap-1">
        {modes.map((m) => {
          const active = mode?.id === m.id
          return (
            <button
              key={m.id}
              onClick={() => selectMode(m)}
              title={m.label}
              aria-label={m.label}
              className={`w-9 h-9 rounded-md flex items-center justify-center transition-colors duration-250 ease-glide focus-quiet
                ${active ? 'text-ink bg-surface' : 'text-ink-2 hover:text-ink hover:bg-surface/70'}`}
            >
              <CapabilityIcon id={m.id} />
            </button>
          )
        })}
      </div>
    )
  }

  return (
    <div className="flex flex-col gap-0.5">
      {modes.map((m) => {
        const active = mode?.id === m.id
        return (
          <button
            key={m.id}
            onClick={() => selectMode(m)}
            className={`group relative flex items-center gap-3 pl-3.5 pr-2 py-2 rounded-md transition-colors duration-250 ease-glide focus-quiet
              ${active ? 'text-ink bg-surface/70' : 'text-ink-2 hover:text-ink hover:bg-surface/50'}`}
          >
            <span
              className={`absolute left-0 top-1.5 bottom-1.5 w-[2px] rounded-full bg-ink origin-center
                          transition-transform duration-350 ease-glide
                          ${active ? 'scale-y-100' : 'scale-y-0 group-hover:scale-y-50'}`}
            />
            <span className="shrink-0">
              <CapabilityIcon id={m.id} />
            </span>
            <span className="text-[0.88rem]">{m.label}</span>
          </button>
        )
      })}
    </div>
  )
}
