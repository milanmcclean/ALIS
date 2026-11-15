// UI state — sidebar collapse, the find-your-work search MODAL
// (opened from the sidebar Search item / ⌘K — NOT on the landing), the search
// scope row, and the landing's dismissable suggestion cards. Collapse is the
// user's own setting, kept on the server, so a shared PC doesn't mix two people's.
// On a narrow window the sidebar is a rail that opens over the page, because the
// full sidebar beside it would leave the page no room.
import { createContext, useCallback, useContext, useEffect, useState, type ReactNode } from 'react'
import { api } from '../api/client'

const NARROW = '(max-width: 820px)'

interface UiCtx {
  sidebarCollapsed: boolean
  sidebarOverlay: boolean
  toggleSidebar: () => void
  closeSidebarOverlay: () => void
  // find-your-work search modal (off the landing; sidebar Search / ⌘K)
  searchOpen: boolean
  openSearch: () => void
  closeSearch: () => void
  connectorsOpen: boolean
  openConnectors: () => void
  closeConnectors: () => void
  reviewOpen: boolean
  openReview: () => void
  closeReview: () => void
  profileOpen: boolean
  openProfile: () => void
  closeProfile: () => void
  // session-level: search scopes the user removed inside the modal
  removedScopes: string[]
  removeScope: (id: string) => void
  resetScopes: () => void
  // server-backed per-user: landing suggestion cards the user dismissed (×), kept across reload and
  // login and isolated per account; versioned ids let a genuinely revised suggestion reappear
  hiddenSuggestions: string[]
  // false until the saved dismissals are known (or could not be loaded), so a dismissed card never flashes back
  suggestionsReady: boolean
  hideSuggestion: (id: string) => void
  resetSuggestions: () => void
}

const Ctx = createContext<UiCtx | null>(null)

export function UiProvider({ children }: { children: ReactNode }) {
  const [collapsed, setCollapsed] = useState(false)
  const [narrow, setNarrow] = useState(() => window.matchMedia?.(NARROW).matches ?? false)
  const [overlayOpen, setOverlayOpen] = useState(false)
  const [searchOpen, setSearchOpen] = useState(false)
  const [connectorsOpen, setConnectorsOpen] = useState(false)
  const [reviewOpen, setReviewOpen] = useState(false)
  const [profileOpen, setProfileOpen] = useState(false)
  const [removedScopes, setRemovedScopes] = useState<string[]>([])
  const [hiddenSuggestions, setHiddenSuggestions] = useState<string[]>([])
  const [suggestionsReady, setSuggestionsReady] = useState(false)

  useEffect(() => {
    api.settings().then((r) => {
      setCollapsed(r.settings.sidebar_collapsed === true)
      const dismissed = r.settings.dismissed_suggestions
      if (Array.isArray(dismissed)) setHiddenSuggestions(dismissed.filter((x): x is string => typeof x === 'string'))
    }).catch(() => {}).finally(() => setSuggestionsReady(true))
    const query = window.matchMedia?.(NARROW)
    if (!query) return
    const change = () => { setNarrow(query.matches); setOverlayOpen(false) }
    query.addEventListener('change', change)
    return () => query.removeEventListener('change', change)
  }, [])

  const toggleSidebar = useCallback(() => {
    if (narrow) { setOverlayOpen((o) => !o); return }
    setCollapsed((c) => {
      const next = !c
      // Roll the optimistic flip back if the preference can't be saved, so the control reflects what actually
      // persisted instead of showing a change that silently won't survive a reload.
      api.setSetting('sidebar_collapsed', next).catch(() => setCollapsed(c))
      return next
    })
  }, [narrow])
  const closeSidebarOverlay = useCallback(() => setOverlayOpen(false), [])

  const openSearch = useCallback(() => setSearchOpen(true), [])
  const closeSearch = useCallback(() => setSearchOpen(false), [])
  const openConnectors = useCallback(() => setConnectorsOpen(true), [])
  const closeConnectors = useCallback(() => setConnectorsOpen(false), [])
  const openReview = useCallback(() => setReviewOpen(true), [])
  const closeReview = useCallback(() => setReviewOpen(false), [])
  const openProfile = useCallback(() => setProfileOpen(true), [])
  const closeProfile = useCallback(() => setProfileOpen(false), [])
  const removeScope = useCallback((id: string) => setRemovedScopes((s) => (s.includes(id) ? s : [...s, id])), [])
  const resetScopes = useCallback(() => setRemovedScopes([]), [])
  const hideSuggestion = useCallback((id: string) => setHiddenSuggestions((s) => {
    if (s.includes(id)) return s
    const next = [...s, id]
    // Server-backed, per-user; survives reload and login. If it can't be saved the card comes back now,
    // rather than looking dismissed and silently returning on the next reload.
    api.setSetting('dismissed_suggestions', next)
      .catch(() => setHiddenSuggestions((now) => now.filter((x) => x !== id)))
    return next
  }), [])
  const resetSuggestions = useCallback(() => {
    setHiddenSuggestions([])
    api.setSetting('dismissed_suggestions', []).catch(() => {})
  }, [])

  // ⌘K / Ctrl-K opens the find-your-work search modal
  useEffect(() => {
    function onKey(e: KeyboardEvent) {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') {
        e.preventDefault()
        setSearchOpen(true)
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [])

  return (
    <Ctx.Provider
      value={{
        sidebarCollapsed: narrow ? !overlayOpen : collapsed,
        sidebarOverlay: narrow,
        toggleSidebar, closeSidebarOverlay,
        searchOpen, openSearch, closeSearch,
        connectorsOpen, openConnectors, closeConnectors,
        reviewOpen, openReview, closeReview,
        profileOpen, openProfile, closeProfile,
        removedScopes, removeScope, resetScopes,
        hiddenSuggestions, suggestionsReady, hideSuggestion, resetSuggestions,
      }}
    >
      {children}
    </Ctx.Provider>
  )
}

export function useUi() {
  const c = useContext(Ctx)
  if (!c) throw new Error('useUi must be used within UiProvider')
  return c
}
