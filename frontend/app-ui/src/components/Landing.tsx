// The landing — a clean home in the ALIS true-black
// theme: a BIG white MD monogram behind the content, a centered personalized
// greeting, light removable starter suggestions (while the workspace is empty), and the composer (rendered by
// AppShell) anchored just below as the centerpiece. NO find-your-work search
// here — that's on-demand via the sidebar Search item / ⌘K.
import { useRef } from 'react'
import { useAuth } from '../state/auth'
import { HOME_SURFACE } from '../lib/workspace'
import { Mark } from './Logo'
import { Starters } from './Starters'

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

export function Landing() {
  const { user } = useAuth()
  const heroRef = useRef<HTMLDivElement>(null)
  const rafPending = useRef(false)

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
      <div aria-hidden="true" className="pointer-events-none absolute inset-0 flex items-center justify-center overflow-hidden text-white">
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

        {/* starter suggestions: only while this workspace is empty (see Starters) */}
        <div className="mt-10 w-full max-w-[600px]">
          <Starters surface={HOME_SURFACE} layout="grid" />
        </div>
      </div>
    </div>
  )
}
