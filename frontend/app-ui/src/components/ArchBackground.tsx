// The landing's background, the large mark watermark and the ambient daylight glow, behind the content.
// Shared by the landing and the capability and conversation surfaces so every route looks the same (the
// landing adds its own cursor parallax on top). Static and non-interactive: it never intercepts input.
import { Mark } from './Logo'

export function ArchBackground() {
  return (
    <div data-testid="arch-background" className="pointer-events-none absolute inset-0 overflow-hidden" aria-hidden="true">
      <div className="absolute inset-0 flex items-center justify-center text-white">
        <Mark width={620} className="opacity-[0.09] -mt-10" />
      </div>
      <div className="daylight-hero" />
    </div>
  )
}
