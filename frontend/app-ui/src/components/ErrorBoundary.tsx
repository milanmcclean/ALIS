// If a view fails to draw, say so and offer a way out, rather than leaving a blank page. `resetKey` lets moving to
// another conversation try again.
import { Component, type ErrorInfo, type ReactNode } from 'react'

interface Props { children: ReactNode; resetKey?: string | null; onLeave?: () => void }
interface State { failed: boolean }

export class ErrorBoundary extends Component<Props, State> {
  state: State = { failed: false }

  static getDerivedStateFromError(): State {
    return { failed: true }
  }

  componentDidCatch(error: Error, info: ErrorInfo) {
    console.error('view failed to draw', error, info.componentStack)
  }

  componentDidUpdate(prev: Props) {
    if (this.state.failed && prev.resetKey !== this.props.resetKey) this.setState({ failed: false })
  }

  render() {
    if (!this.state.failed) return this.props.children
    return (
      <div role="alert" data-testid="view-failed" className="flex-1 h-full bg-paper flex flex-col items-center justify-center gap-4 px-8 text-center">
        <div className="text-body text-ink">This view couldn't be drawn.</div>
        <div className="text-caption text-ink-3 max-w-[420px]">Your conversations and documents are safe. Reload the page, and if it keeps happening, tell whoever looks after this system.</div>
        <div className="flex gap-2">
          <button onClick={() => window.location.reload()} className="h-9 px-4 rounded-md border border-line text-caption text-ink hover:bg-surface/60 transition-colors focus-quiet">Reload</button>
          {this.props.onLeave && (
            <button onClick={() => { this.setState({ failed: false }); this.props.onLeave?.() }} className="h-9 px-4 rounded-md border border-line text-caption text-ink-2 hover:text-ink hover:bg-surface/60 transition-colors focus-quiet">New conversation</button>
          )}
        </div>
      </div>
    )
  }
}
