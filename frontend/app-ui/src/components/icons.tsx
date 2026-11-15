// Thin-line icons for the capability cards — precise, monochrome,
// drawn on a 24×24 grid with a hairline stroke. Keyed by mode id; a quiet
// fallback for anything unmapped.
import type { ReactNode } from 'react'

const S = {
  width: 26,
  height: 26,
  viewBox: '0 0 24 24',
  fill: 'none',
  stroke: 'currentColor',
  strokeWidth: 1.1,
  strokeLinecap: 'round' as const,
  strokeLinejoin: 'round' as const,
}

const ICONS: Record<string, ReactNode> = {
  // Document Extraction — a sheet grid
  document_read: (
    <svg {...S}>
      <rect x="3" y="4" width="18" height="16" />
      <line x1="13" y1="4" x2="13" y2="20" />
      <line x1="3" y1="12" x2="13" y2="12" />
      <line x1="13" y1="9" x2="21" y2="9" />
    </svg>
  ),
  // Checklist Drafting — a document with a folded corner
  checklist_draft: (
    <svg {...S}>
      <path d="M6 3h7l5 5v13H6z" />
      <path d="M13 3v5h5" />
      <line x1="9" y1="13" x2="15" y2="13" />
      <line x1="9" y1="16.5" x2="15" y2="16.5" />
    </svg>
  ),
  // Grounded Q&A — an open book
  knowledge_qa: (
    <svg {...S}>
      <path d="M12 6c-1.6-1.4-5-1.6-7-1v13c2-.6 5.4-.4 7 1" />
      <path d="M12 6c1.6-1.4 5-1.6 7-1v13c-2-.6-5.4-.4-7 1" />
      <line x1="12" y1="6" x2="12" y2="19" />
    </svg>
  ),
  // Research — a measuring compass / divider
  plan_review: (
    <svg {...S}>
      <path d="M5 3.5h9l4 4V20.5H5z" />
      <circle cx="11" cy="13" r="3.2" />
      <line x1="13.4" y1="15.4" x2="16.5" y2="18.5" />
    </svg>
  ),
  research: (
    <svg {...S}>
      <circle cx="12" cy="5" r="1.4" />
      <path d="M12 6.4 7 20" />
      <path d="M12 6.4 17 20" />
      <line x1="9.2" y1="14" x2="14.8" y2="14" />
    </svg>
  ),
  // Image Refinement — light over a horizon
  rendering_refinement: (
    <svg {...S}>
      <circle cx="12" cy="13" r="3.4" />
      <line x1="3" y1="20" x2="21" y2="20" />
      <line x1="12" y1="5" x2="12" y2="7" />
      <line x1="5.5" y1="8" x2="6.8" y2="9.3" />
      <line x1="18.5" y1="8" x2="17.2" y2="9.3" />
    </svg>
  ),
  // Assistant — a quiet four-point light
  general_assist: (
    <svg {...S}>
      <path d="M12 3.5c.4 4.6 3.9 8.1 8.5 8.5-4.6.4-8.1 3.9-8.5 8.5-.4-4.6-3.9-8.1-8.5-8.5 4.6-.4 8.1-3.9 8.5-8.5z" />
    </svg>
  ),
}

export function CapabilityIcon({ id }: { id: string }) {
  return (
    ICONS[id] ?? (
      <svg {...S}>
        <circle cx="12" cy="12" r="8" />
      </svg>
    )
  )
}

// ── UI icons (sidebar, search) — same hairline grammar, sized via `size` ──────
function ui(size: number) {
  return { ...S, width: size, height: size }
}

export function PlusIcon({ size = 18 }: { size?: number }) {
  return (
    <svg {...ui(size)}>
      <line x1="12" y1="5" x2="12" y2="19" />
      <line x1="5" y1="12" x2="19" y2="12" />
    </svg>
  )
}
export function ChevronIcon({ size = 18, dir = 'left' }: { size?: number; dir?: 'left' | 'right' }) {
  return (
    <svg {...ui(size)} style={{ transform: dir === 'right' ? 'scaleX(-1)' : undefined }}>
      <polyline points="14 6 8 12 14 18" />
    </svg>
  )
}
// A small disclosure caret: points right when closed, down when open.
export function CaretIcon({ open = false, size = 10 }: { open?: boolean; size?: number }) {
  return (
    <svg {...ui(size)} strokeWidth={2} aria-hidden="true" className="shrink-0">
      <polyline points={open ? '5 9 12 16 19 9' : '9 5 16 12 9 19'} />
    </svg>
  )
}
export function SearchIcon({ size = 18 }: { size?: number }) {
  return (
    <svg {...ui(size)}>
      <circle cx="11" cy="11" r="6" />
      <line x1="20" y1="20" x2="15.5" y2="15.5" />
    </svg>
  )
}
export function HistoryIcon({ size = 18 }: { size?: number }) {
  return (
    <svg {...ui(size)}>
      <path d="M4 12a8 8 0 1 0 2.3-5.6" />
      <polyline points="4 4 4 8 8 8" />
      <polyline points="12 8 12 12 15 14" />
    </svg>
  )
}
export function PersonIcon({ size = 16 }: { size?: number }) {
  return (
    <svg {...ui(size)}>
      <circle cx="12" cy="8" r="3.2" />
      <path d="M5.5 19c1.2-3.2 3.4-4.8 6.5-4.8S16.8 15.8 18.5 19" />
    </svg>
  )
}
export function SignOutIcon({ size = 16 }: { size?: number }) {
  return (
    <svg {...ui(size)}>
      <path d="M14 8V5a1 1 0 0 0-1-1H5a1 1 0 0 0-1 1v14a1 1 0 0 0 1 1h8a1 1 0 0 0 1-1v-3" />
      <line x1="10" y1="12" x2="21" y2="12" />
      <polyline points="18 9 21 12 18 15" />
    </svg>
  )
}
export function CloseIcon({ size = 16 }: { size?: number }) {
  return (
    <svg {...ui(size)}>
      <line x1="6" y1="6" x2="18" y2="18" />
      <line x1="18" y1="6" x2="6" y2="18" />
    </svg>
  )
}
export function MoreIcon({ size = 16 }: { size?: number }) {
  // horizontal 3-dot ⋯
  return (
    <svg {...ui(size)} strokeWidth={0} fill="currentColor">
      <circle cx="5" cy="12" r="1.5" />
      <circle cx="12" cy="12" r="1.5" />
      <circle cx="19" cy="12" r="1.5" />
    </svg>
  )
}
export function StarIcon({ size = 15, filled = false }: { size?: number; filled?: boolean }) {
  return (
    <svg {...ui(size)} fill={filled ? 'currentColor' : 'none'}>
      <path d="M12 3.6l2.6 5.27 5.82.85-4.21 4.1.99 5.8L12 17.9l-5.2 2.72.99-5.8-4.21-4.1 5.82-.85L12 3.6z" />
    </svg>
  )
}
export function PencilIcon({ size = 15 }: { size?: number }) {
  return (
    <svg {...ui(size)}>
      <path d="M14.5 5.5l4 4M4 20l1.2-4.2 9.3-9.3 4 4-9.3 9.3L4 20z" />
    </svg>
  )
}
export function TrashIcon({ size = 15 }: { size?: number }) {
  return (
    <svg {...ui(size)}>
      <path d="M5 7h14M10 7V5h4v2M7 7l1 13h8l1-13" />
    </svg>
  )
}
export function RecentsIcon({ size = 18 }: { size?: number }) {
  return (
    <svg {...ui(size)}>
      <circle cx="12" cy="12" r="8.5" />
      <path d="M12 7.5V12l3 1.8" />
    </svg>
  )
}
export function PlugIcon({ size = 18 }: { size?: number }) {
  return (
    <svg {...ui(size)}>
      <path d="M9 7V3" />
      <path d="M15 7V3" />
      <path d="M7 7h10v4a5 5 0 0 1-10 0V7z" />
      <line x1="12" y1="16" x2="12" y2="21" />
    </svg>
  )
}
