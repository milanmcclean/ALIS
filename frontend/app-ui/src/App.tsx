import { useAuth } from './state/auth'
import { ChatProvider } from './state/chat'
import { UiProvider } from './state/ui'
import { Login } from './components/Login'
import { AppShell } from './components/AppShell'
import { ErrorBoundary } from './components/ErrorBoundary'

export default function App() {
  const { user, ready, justLoggedIn } = useAuth()

  if (!ready) {
    return (
      <div className="h-full" data-testid="session-resume" aria-busy="true">
        <span className="sr-only">Restoring your session</span>
      </div>
    )
  }

  if (!user) return <Login />

  return (
    <ChatProvider key={user.id}>
      <UiProvider>
        {/* On a fresh sign-in the whole shell eases into view (fade + soft rise
            + faint scale) instead of hard-cutting from the login screen. On a
            resumed session it just mounts. Reduced-motion collapses the anim. */}
        <div className={`h-full ${justLoggedIn ? 'motion-safe:animate-app-enter' : ''}`}>
          <ErrorBoundary>
            <AppShell />
          </ErrorBoundary>
        </div>
      </UiProvider>
    </ChatProvider>
  )
}
