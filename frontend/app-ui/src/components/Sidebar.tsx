// Restrained sidebar: thin-line icons on every item and a smooth
// collapse to a slim icon rail (labels hide), expanding back to the full width.
// Collapsed state is the user's own setting (UiProvider). Both states stay
// premium: the MD monogram adapts to the rail, tooltips appear on the icons.
import { useEffect } from 'react'
import { useAuth } from '../state/auth'
import { useChat } from '../state/chat'
import { useUi } from '../state/ui'
import { ConsoleSlot } from './ConsoleSlot'
import { Logo, Mark } from './Logo'
import { ModeSwitcher } from './ModeSwitcher'
import { Recents } from './Recents'
import { ChevronIcon, PersonIcon, PlugIcon, PlusIcon, RecentsIcon, SearchIcon, SignOutIcon, StarIcon } from './icons'

const EXPANDED = 284
const COLLAPSED = 64

export function Sidebar() {
  const { user, logout } = useAuth()
  const { newConversation: startNew, mode, currentId } = useChat()
  const { sidebarCollapsed: c, sidebarOverlay: overlay, toggleSidebar, closeSidebarOverlay, openSearch: search, openConnectors: connectors, openReview: review, openProfile: profile } = useUi()
  // opened over the page, choosing something closes it, so the page is what you see next
  useEffect(() => { closeSidebarOverlay() }, [mode?.id, currentId, closeSidebarOverlay])
  const newConversation = () => { startNew(); closeSidebarOverlay() }
  const openSearch = () => { search(); closeSidebarOverlay() }
  const openConnectors = () => { connectors(); closeSidebarOverlay() }
  const openReview = () => { review(); closeSidebarOverlay() }
  const openProfile = () => { profile(); closeSidebarOverlay() }

  const aside = (
    <aside
      data-testid="sidebar"
      style={{ width: c ? COLLAPSED : EXPANDED }}
      className={`shrink-0 border-r border-line flex flex-col overflow-hidden
                 transition-[width] duration-300 ease-glide
                 ${overlay ? 'absolute inset-y-0 left-0 z-30 bg-paper-2' : 'bg-paper-2/70'}`}
    >
      {/* header — mark + collapse toggle. The logo returns to the neutral home
          (the general assistant), in a mode-neutral state. */}
      <div className={`h-16 flex items-center border-b border-line-soft ${c ? 'justify-center px-0' : 'justify-between px-5'}`}>
        <button
          onClick={newConversation}
          title="Home"
          aria-label="Go to home"
          className="flex items-center rounded-md focus-quiet hover:opacity-80 transition-opacity duration-250 ease-glide"
        >
          {c ? <Mark width={26} /> : <Logo width={168} />}
        </button>
        {!c && (
          <RailButton title="Collapse sidebar" onClick={toggleSidebar}>
            <ChevronIcon dir="left" />
          </RailButton>
        )}
      </div>

      {/* expand affordance when collapsed */}
      {c && (
        <div className="flex justify-center pt-3">
          <RailButton title="Expand sidebar" onClick={toggleSidebar}>
            <ChevronIcon dir="right" />
          </RailButton>
        </div>
      )}

      {/* primary actions */}
      <div className={`flex flex-col gap-1 ${c ? 'items-center px-2 pt-3' : 'px-4 pt-5'}`}>
        <Item collapsed={c} icon={<PlusIcon />} label="New conversation" onClick={newConversation} testid="nav-new-conversation" />
        <Item collapsed={c} icon={<SearchIcon />} label="Search" onClick={openSearch} hint="⌘K" testid="nav-search" />
        <Item collapsed={c} icon={<PlugIcon />} label="Connectors" onClick={openConnectors} testid="nav-connectors" />
        <Item collapsed={c} icon={<StarIcon />} label="Review" onClick={openReview} testid="nav-review" />
      </div>

      {/* capabilities */}
      <div className={`pt-5 ${c ? 'px-2' : 'px-4'}`}>
        {!c && <div className="label-caps px-2 mb-2">Capabilities</div>}
        <ModeSwitcher collapsed={c} />
      </div>

      {/* Recents (date-grouped; labels needed → only when expanded) */}
      <div className={`pt-6 pb-2 flex-1 min-h-0 flex flex-col ${c ? 'px-2 items-center' : 'px-4'}`}>
        {c ? (
          <RailButton title="Recents — expand to browse" onClick={toggleSidebar}>
            <RecentsIcon />
          </RailButton>
        ) : (
          <>
            <div className="label-caps px-2 mb-2 flex items-center gap-1.5">
              <RecentsIcon size={13} />
              Recents
            </div>
            <Recents />
          </>
        )}
      </div>

      {/* account */}
      <div className={`border-t border-line-soft ${c ? 'py-4 flex flex-col items-center gap-1' : 'px-5 py-4 flex items-center justify-between'}`}>
        {!c && (
          <button
            onClick={openProfile}
            data-testid="nav-profile"
            title="Account"
            className="text-caption text-ink-2 truncate hover:text-ink focus-quiet text-left min-w-0 flex-1 mr-2"
          >
            {user?.display_name ?? user?.username}
          </button>
        )}
        <div className={c ? 'flex flex-col items-center gap-1' : 'flex items-center gap-1'}>
          {c && (
            <RailButton title="Account" onClick={openProfile} testid="nav-profile">
              <PersonIcon />
            </RailButton>
          )}
          {user?.console && <ConsoleSlot url={user.console} />}
          <RailButton title="Sign out" onClick={logout} testid="nav-signout">
            <SignOutIcon />
          </RailButton>
        </div>
      </div>
    </aside>
  )
  if (!overlay) return aside
  return (
    <div style={{ width: COLLAPSED }} className="relative shrink-0 h-full">
      {!c && <div data-testid="sidebar-scrim" onClick={closeSidebarOverlay} className="fixed inset-0 z-20 bg-black/60" />}
      {aside}
    </div>
  )
}

// A full-width labelled row (expanded) or a centered icon button (collapsed).
function Item({
  collapsed, icon, label, onClick, hint, testid,
}: {
  collapsed: boolean
  icon: React.ReactNode
  label: string
  onClick: () => void
  hint?: string
  testid?: string
}) {
  if (collapsed) {
    return (
      <RailButton title={label} onClick={onClick} testid={testid}>
        {icon}
      </RailButton>
    )
  }
  return (
    <button
      onClick={onClick}
      data-testid={testid}
      className="group w-full h-9 px-2.5 rounded-md flex items-center gap-3 text-ink-2
                 hover:text-ink hover:bg-surface/70 transition-colors duration-250 ease-glide focus-quiet"
    >
      <span className="shrink-0">{icon}</span>
      <span className="text-[0.85rem] flex-1 text-left">{label}</span>
      {hint && <span className="text-micro text-ink-3 tracking-wide1">{hint}</span>}
    </button>
  )
}

// A square icon button for the slim rail (and small affordances).
function RailButton({
  title, onClick, children, testid,
}: {
  title: string
  onClick: () => void
  children: React.ReactNode
  testid?: string
}) {
  return (
    <button
      onClick={onClick}
      title={title}
      aria-label={title}
      data-testid={testid}
      className="w-9 h-9 rounded-md flex items-center justify-center text-ink-2
                 hover:text-ink hover:bg-surface/70 transition-colors duration-250 ease-glide focus-quiet"
    >
      {children}
    </button>
  )
}
