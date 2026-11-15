// Starter suggestions, one lifecycle for every surface that offers them (the home and each capability's
// entry view). They belong to an EMPTY workspace: they are there when it opens, go as soon as the user starts
// typing or a conversation begins, and are never part of a conversation. Each can be dismissed on its own;
// a dismissal is saved per user on the server, so it holds across reloads and sign-ins and never affects
// another account. (The Checklist Drafting example-checklist dismissal is a separate thing: lib/checklists.)
import { useChat } from '../state/chat'
import { useUi } from '../state/ui'
import { startersShown, visibleStarters, type StarterSuggestion } from '../lib/workspace'
import { CloseIcon } from './icons'

export function Starters({ surface, heading, layout }: { surface: string; heading?: string; layout: 'grid' | 'list' }) {
  const { setDraft, focusComposer, modes, selectMode, currentId, messages, workspaceUploads, draft } = useChat()
  const { hiddenSuggestions, suggestionsReady, hideSuggestion } = useUi()
  const items = visibleStarters(surface, hiddenSuggestions)
  const shown = startersShown({
    ready: suggestionsReady, conversationId: currentId, messages: messages.length, uploads: workspaceUploads.length, draft,
  })
  if (items.length === 0) return null

  function pick(s: StarterSuggestion) {
    // a capability with its own controls opens there, rather than as a prompt to edit
    const capability = s.opens && modes.find((m) => m.id === s.opens)
    if (capability) return selectMode(capability)
    setDraft(s.prompt)
    focusComposer()
  }

  const grid = layout === 'grid'
  return (
    // Hidden, not removed, once work begins: the page keeps its shape under the user's first keystroke, and
    // hidden content is out of the tab order and unseen by assistive tech.
    <div data-testid="starters" data-surface={surface} data-shown={shown} className={`w-full ${shown ? '' : 'invisible'}`}>
      {heading && <div className="label-caps mb-2 text-center">{heading}</div>}
      <div className={grid ? 'grid grid-cols-1 sm:grid-cols-2 gap-3' : 'flex flex-col gap-2'}>
        {items.map((s, i) => (
          <div
            key={s.id}
            data-testid="suggestion-card"
            data-suggestion={s.id}
            style={grid ? { animationDelay: `${160 + i * 60}ms` } : undefined}
            className={`group relative rounded-lg border border-line bg-paper-2/50 pr-9 transition-[background-color,border-color,transform] duration-300 ease-glide
                        hover:bg-paper-2 hover:border-line-strong
                        ${grid ? 'p-4 animate-fade-up hover:-translate-y-0.5' : 'px-4 py-3'}`}
          >
            <button
              type="button"
              onClick={() => pick(s)}
              className={`w-full text-left leading-snug focus-quiet rounded-sm
                          ${grid ? 'text-[0.95rem] text-ink' : 'text-[0.9rem] text-ink-2 group-hover:text-ink transition-colors duration-250 ease-glide'}`}
            >
              {s.title}
            </button>
            <button
              type="button"
              data-testid="suggestion-remove"
              onClick={() => hideSuggestion(s.id)}
              title="Dismiss"
              aria-label={`Dismiss suggestion: ${s.title}`}
              className="absolute top-2 right-2 w-7 h-7 rounded-md flex items-center justify-center
                         text-ink-3 hover:text-ink hover:bg-surface/70 transition-colors duration-250 ease-glide focus-quiet"
            >
              <CloseIcon size={13} />
            </button>
          </div>
        ))}
      </div>
    </div>
  )
}
