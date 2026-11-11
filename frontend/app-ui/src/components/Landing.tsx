// The landing — a clean home in the ALIS true-black
// theme: a BIG white MD monogram behind the content, a centered personalized
// greeting, four light removable suggestion cards, and the composer (rendered by
// AppShell) anchored just below as the centerpiece. NO find-your-work search
// here — that's on-demand via the sidebar Search item / ⌘K.
import { useRef } from 'react'
import { useAuth } from '../state/auth'
import { useChat } from '../state/chat'
import { useUi } from '../state/ui'
import { Mark } from './Logo'
import { CloseIcon } from './icons'

const prefersReducedMotion = () =>
  typeof window !== 'undefined' &&
  window.matchMedia?.('(prefers-reduced-motion: reduce)').matches

function greetingPrefix(): string {
  const h = new Date().getHours()
  if (h < 12) return 'Good morning'
  if (h < 18) return 'Good afternoon'
  return 'Good evening'
}

function firstName(user: { display_name?: string; username?: string } | null): string {
  const name = user?.display_name || user?.username || ''
  return name.split(' ')[0] || 'there'
}

// Four user-relevant starter prompts (suggestions, not the 6 capabilities). The id carries a version
// suffix: a dismissal is stored by this exact id, so bumping the suffix when a suggestion is revised
// makes the new one reappear while leaving unrelated dismissals untouched.
const SUGGESTIONS: { id: string; title: string; prompt: string; opens?: string }[] = [
  { id: 'checklist.v1', title: 'Check against a checklist', opens: 'checklist_draft', prompt: '' },
  { id: 'extract.v1', title: 'Extract from a document set', opens: 'document_read', prompt: '' },
  { id: 'knowledge.v1', title: 'Ask the private corpus', prompt: 'What does the corpus say about revision control? Cite the sources.' },
  { id: 'plan.v1', title: 'Review a plan', opens: 'plan_review', prompt: '' },
]

export function Landing() {
  const { user } = useAuth()
  const { setDraft, focusComposer, modes, selectMode } = useChat()
  const { hiddenSuggestions, hideSuggestion } = useUi()
  const heroRef = useRef<HTMLDivElement>(null)
  const rafPending = useRef(false)

  const visible = SUGGESTIONS.filter((s) => !hiddenSuggestions.includes(s.id))

  function onSelect(s: (typeof SUGGESTIONS)[number]) {
    // a capability with its own controls opens there, rather than as a prompt to edit
    const capability = s.opens && modes.find((m) => m.id === s.opens)
    if (capability) return selectMode(capability)
    setDraft(s.prompt)
    focusComposer()
  }

  // subtle cursor-following light (parallax). Skipped under reduced-motion.
  function onMouseMove(e: React.MouseEvent<HTMLDivElement>) {
    if (rafPending.current || prefersReducedMotion()) return
    rafPending.current = true
    const el = heroRef.current
    const { clientX, clientY, currentTarget } = e
    const rect = currentTarget.getBoundingClientRect()
    requestAnimationFrame(() => {
      rafPending.current = false
      if (!el) return
      el.style.setProperty('--mx', ((clientX - rect.left) / rect.width - 0.5).toFixed(3))
      el.style.setProperty('--my', ((clientY - rect.top) / rect.height - 0.5).toFixed(3))
    })
  }

  return (
    <div
      ref={heroRef}
      onMouseMove={onMouseMove}
      className="relative flex-1 overflow-y-auto"
      style={{ ['--mx' as string]: 0, ['--my' as string]: 0 }}
    >
      {/* BIG MD monogram (crisp inline SVG), large in the background — a real
          presence, white, low opacity */}
      <div className="pointer-events-none absolute inset-0 flex items-center justify-center overflow-hidden text-white">
        <Mark width={620} className="opacity-[0.09] -mt-10" />
      </div>

      {/* ambient drifting glow + cursor-following sheen */}
      <div className="pointer-events-none absolute inset-0 overflow-hidden">
        <div className="daylight-hero" />
        <div className="light-follow" />
      </div>

      {/* centered content */}
      <div className="relative min-h-full flex flex-col items-center justify-center px-8 py-16">
        <header className="text-center animate-fade-up" style={{ animationDelay: '40ms' }}>
          <h1 className="text-display text-ink">
            {greetingPrefix()}, {firstName(user)}.
          </h1>
          <p className="mt-3 text-body-lg text-ink-2">How can I help you today?</p>
        </header>

        {visible.length > 0 && (
          <div className="mt-10 grid grid-cols-1 sm:grid-cols-2 gap-3 w-full max-w-[600px]">
            {visible.map((s, i) => (
              <div
                key={s.id}
                data-testid="suggestion-card"
                style={{ animationDelay: `${160 + i * 60}ms` }}
                className="group relative rounded-lg border border-line bg-paper-2/50 p-4 pr-9
                           animate-fade-up transition-all duration-300 ease-glide
                           hover:-translate-y-0.5 hover:bg-paper-2 hover:border-line-strong"
              >
                <button
                  type="button"
                  onClick={() => onSelect(s)}
                  className="w-full text-left text-[0.95rem] text-ink leading-snug focus-quiet"
                >
                  {s.title}
                </button>
                <button
                  type="button"
                  data-testid="suggestion-remove"
                  onClick={() => hideSuggestion(s.id)}
                  title="Dismiss"
                  aria-label={`Dismiss ${s.title}`}
                  className="absolute top-2.5 right-2.5 w-6 h-6 rounded-md flex items-center justify-center
                             text-ink-3 hover:text-ink hover:bg-surface/70 transition-colors duration-250 ease-glide focus-quiet"
                >
                  <CloseIcon size={13} />
                </button>
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  )
}
