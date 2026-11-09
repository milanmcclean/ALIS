// The neutral ALIS mark. A deployment replaces these assets and sets VITE_BRAND_NAME to apply its own
// brand (see deploy.config.example); nothing else in the UI names a brand.
import logoUrl from '../assets/logo.svg'
import { BRAND_NAME } from '../brand'

// The monogram alone, inlined so it stays crisp at small sizes.
export function Mark({
  width = 30,
  className = '',
  strokeWidth,
}: {
  width?: number
  className?: string
  strokeWidth?: number
}) {
  const sw = strokeWidth ?? Math.max(1, 266 / width)
  return (
    <svg
      width={width}
      height={(width * 97) / 205}
      viewBox="0 0 205 97"
      fill="currentColor"
      stroke="currentColor"
      strokeWidth={sw}
      strokeMiterlimit={10}
      aria-label={BRAND_NAME}
      className={`select-none ${className}`}
    >
      <rect x="3" y="3" width="199" height="91" fill="none" />
      <rect x="30" y="56" width="26" height="22" stroke="none" />
      <rect x="89.5" y="37" width="26" height="41" stroke="none" />
      <rect x="149" y="18" width="26" height="60" stroke="none" />
    </svg>
  )
}

// Full wordmark lockup, served as a crisp white vector. `width` sets the rendered width (4.7:1 ratio).
export function Logo({ width = 150, className = '' }: { width?: number; className?: string }) {
  return (
    <img
      src={logoUrl}
      width={width}
      height={Math.round((width * 100) / 470.09)}
      alt={BRAND_NAME}
      className={`select-none ${className}`}
      draggable={false}
    />
  )
}
