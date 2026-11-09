// Login — the first impression. The mark over a slow daylight
// field, vast warm whitespace, a single hairline-quiet form. Feels like a
// organization's product, not a template. Everything eases in on load.
//
// Two modes: Sign in, and Create account (roster-gated self-registration — only an
// email pre-loaded on the organization roster can register; the user sets their own
// password). The roster check + password policy are enforced SERVER-SIDE; the form
// just surfaces the server's message.
import { BRAND_NAME } from '../brand'
import { useState } from 'react'
import { api } from '../api/client'
import { useAuth } from '../state/auth'
import { registerErrorMessage, signInErrorMessage } from '../lib/auth'
import { Logo } from './Logo'

export function Login() {
  const { login, register } = useAuth()
  const [mode, setMode] = useState<'signin' | 'register' | 'help'>('signin')
  const [username, setUsername] = useState('')
  const [email, setEmail] = useState('')
  const [name, setName] = useState('')
  const [password, setPassword] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [helpNote, setHelpNote] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  const registering = mode === 'register'
  const helping = mode === 'help'

  async function onSubmit(e: React.FormEvent) {
    e.preventDefault()
    setError(null)
    setHelpNote(null)
    setBusy(true)
    try {
      if (helping) {
        const r = await api.recoveryRequest(username.trim())
        setHelpNote(r.message)
      } else if (registering) await register(email.trim(), password, name.trim() || undefined)
      else await login(username.trim(), password)
    } catch (err) {
      setError(registering ? registerErrorMessage(err) : signInErrorMessage(err))
    } finally {
      setBusy(false)
    }
  }

  function switchMode(next: 'signin' | 'register' | 'help') {
    setMode(next); setError(null); setHelpNote(null); setPassword('')
  }

  const canSubmit = helping ? !!username.trim() : registering ? !!(email && password) : !!(username && password)

  return (
    <div className="relative h-full overflow-hidden flex flex-col items-center justify-center px-6">
      {/* light/water signature — a slow daylight wash behind the mark */}
      <div className="pointer-events-none absolute inset-0 flex items-start justify-center">
        <div className="relative w-[640px] h-[520px] -mt-24">
          <div className="daylight-field" />
        </div>
      </div>

      <div className="relative w-full max-w-[360px] animate-settle">
        <div className="mb-14 flex flex-col items-center gap-6">
          <Logo width={210} />
          <div className="label-caps">Grounded document intelligence</div>
        </div>

        <form onSubmit={onSubmit} className="flex flex-col gap-6">
          {registering ? (
            <>
              <Field label="Organization email" value={email} onChange={setEmail} type="email" autoFocus autoComplete="email" />
              <Field label="Your name (optional)" value={name} onChange={setName} autoComplete="name" />
              <Field label="Choose a password" value={password} onChange={setPassword} type="password" autoComplete="new-password" />
              <div className="text-micro text-ink-3 tracking-wide1 -mt-3">
                At least 10 characters. Only organization-roster emails can register.
              </div>
            </>
          ) : helping ? (
            <>
              <Field label="Username or email" value={username} onChange={setUsername} autoFocus autoComplete="username" />
              <div className="text-micro text-ink-3 tracking-wide1 -mt-3">
                No email is sent from here. Whoever looks after this system can reset a password out of band.
              </div>
            </>
          ) : (
            <>
              <Field label="Username or email" value={username} onChange={setUsername} autoFocus autoComplete="username" />
              <Field label="Password" value={password} onChange={setPassword} type="password" autoComplete="current-password" />
            </>
          )}

          <div className="min-h-[1rem] -mt-1">
            {error && <div role="alert" className="text-caption text-ink-2">{error}</div>}
            {helpNote && <div data-testid="recovery-note" className="text-caption text-ink-2">{helpNote}</div>}
          </div>

          <button
            type="submit"
            data-testid={helping ? 'recovery-submit' : 'sign-in'}
            disabled={busy || !canSubmit}
            className="mt-1 h-11 rounded-md bg-ink text-paper uppercase tracking-wide2 text-micro
                       transition-all duration-350 ease-glide hover:bg-white
                       disabled:opacity-40 disabled:hover:bg-ink focus-quiet"
          >
            {busy ? (registering ? 'Creating…' : helping ? 'Requesting…' : 'Signing in…') : (registering ? 'Create account' : helping ? 'Request help' : 'Sign in')}
          </button>
        </form>

        <div className="mt-6 text-center flex flex-col gap-3">
          {registering ? (
            <button onClick={() => switchMode('signin')} className="text-caption text-ink-3 hover:text-ink focus-quiet">
              Have an account? <span className="text-ink-2">Sign in</span>
            </button>
          ) : helping ? (
            <button onClick={() => switchMode('signin')} className="text-caption text-ink-3 hover:text-ink focus-quiet">
              Back to <span className="text-ink-2">sign in</span>
            </button>
          ) : (
            <>
              <button onClick={() => switchMode('register')} className="text-caption text-ink-3 hover:text-ink focus-quiet">
                New here? <span className="text-ink-2">Create your account</span>
              </button>
              <button data-testid="need-help" onClick={() => switchMode('help')} className="text-caption text-ink-3 hover:text-ink focus-quiet">
                Need help signing in?
              </button>
            </>
          )}
        </div>

        <div className="mt-12 flex flex-col items-center gap-3">
          <div className="section-rule w-16" />
          <div className="text-micro text-ink-3 tracking-wide1">{BRAND_NAME}</div>
        </div>
      </div>
    </div>
  )
}

function Field(props: {
  label: string
  value: string
  onChange: (v: string) => void
  type?: string
  autoFocus?: boolean
  autoComplete?: string
}) {
  return (
    <label className="flex flex-col gap-2">
      <span className="label-caps">{props.label}</span>
      <input
        type={props.type ?? 'text'}
        value={props.value}
        autoFocus={props.autoFocus}
        autoComplete={props.autoComplete}
        onChange={(e) => props.onChange(e.target.value)}
        className="h-10 border-b border-line bg-transparent text-ink text-[0.98rem]
                   placeholder:text-ink-3 outline-none transition-colors duration-350 ease-glide
                   focus:border-ink"
      />
    </label>
  )
}
