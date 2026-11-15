import { useEffect, useRef, useState } from 'react'
import { api } from '../api/client'
import { sessionAwareError } from '../lib/request'
import { useAuth } from '../state/auth'
import { useUi } from '../state/ui'
import type { AccountRequest } from '../types'
import { Modal } from './Modal'

const FOCUSABLE = 'button, [href], input, textarea, select, [tabindex]:not([tabindex="-1"])'

function kindLabel(kind: string) {
  if (kind === 'display_name') return 'Name'
  if (kind === 'email') return 'Email'
  if (kind === 'password_recovery') return 'Password recovery'
  return kind
}

function stateLabel(state: string) {
  if (state === 'pending') return 'Waiting for approval'
  if (state === 'approved') return 'Approved'
  if (state === 'rejected') return 'Not approved'
  if (state === 'expired') return 'Expired — submit it again if you still need this'
  return state
}

export function ProfileModal() {
  const { profileOpen, closeProfile } = useUi()
  const box = useRef<HTMLDivElement>(null)

  useEffect(() => {
    function onKey(e: KeyboardEvent) {
      if (e.key === 'Escape') {
        closeProfile()
        return
      }
      if (e.key !== 'Tab' || !box.current) return
      const nodes = [...box.current.querySelectorAll<HTMLElement>(FOCUSABLE)]
        .filter((el) => !el.hasAttribute('disabled') && el.tabIndex !== -1)
      if (nodes.length === 0) return
      const first = nodes[0]
      const last = nodes[nodes.length - 1]
      if (e.shiftKey && document.activeElement === first) {
        e.preventDefault()
        last.focus()
      } else if (!e.shiftKey && document.activeElement === last) {
        e.preventDefault()
        first.focus()
      }
    }
    if (profileOpen) window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [profileOpen, closeProfile])

  useEffect(() => {
    if (!profileOpen) return
    const id = window.requestAnimationFrame(() => {
      box.current?.querySelector<HTMLElement>(FOCUSABLE)?.focus()
    })
    return () => window.cancelAnimationFrame(id)
  }, [profileOpen])

  if (!profileOpen) return null

  return (
    <Modal boxRef={box} testid="profile-modal" label="Account" maxW="max-w-[520px]" rounded="rounded-lg" closeLabel="Close account" onClose={closeProfile}>
      <ProfilePanel />
    </Modal>
  )
}

function ProfilePanel() {
  const { user, refresh } = useAuth()
  const { sidebarCollapsed, toggleSidebar } = useUi()
  const [requests, setRequests] = useState<AccountRequest[]>([])
  const [error, setError] = useState<string | null>(null)
  const [note, setNote] = useState<string | null>(null)
  const [name, setName] = useState(user?.display_name ?? '')
  const [email, setEmail] = useState(user?.email ?? '')
  const [current, setCurrent] = useState('')
  const [next, setNext] = useState('')
  const [busy, setBusy] = useState(false)

  function load() {
    api.accountRequests().then((r) => { setRequests(r.requests); setError(null) })
      .catch((e) => setError(sessionAwareError(e, 'Could not load account requests.')))
  }

  useEffect(() => { load() }, [])

  async function run(action: () => Promise<void>, ok: string) {
    setBusy(true); setError(null); setNote(null)
    try {
      await action()
      setNote(ok)
      load()
      await refresh().catch(() => {})
    } catch (e) {
      setError(sessionAwareError(e, 'That change was not saved.'))
    } finally {
      setBusy(false)
    }
  }

  const username = (user?.username ?? '').trim()
  const email_ = (user?.email ?? '').trim()
  const sameSignIn = Boolean(email_) && username.toLowerCase() === email_.toLowerCase()

  return (
    <div data-testid="profile-panel" className="rounded-lg border border-line bg-paper-2 px-6 py-6 overflow-y-auto max-h-[80vh] modal-scroll">
      <div className="label-caps mb-4">Account</div>
      <div data-testid="profile-identity">
        <div className="text-[0.95rem] text-ink">{user?.display_name}</div>
        {/* The username and the email are separate fields. An account registered by email has the
            same value in both, so it is shown once and said to be both; otherwise each gets its label. */}
        <dl className="mt-2 grid grid-cols-[auto_minmax(0,1fr)] gap-x-4 gap-y-1 text-caption">
          {sameSignIn ? (
            <>
              <dt className="text-ink-3">Email</dt>
              <dd className="text-ink-2 min-w-0">
                <span data-testid="profile-email" className="break-all">{email_}</span>
                <span className="block text-ink-3">Also your username.</span>
              </dd>
            </>
          ) : (
            <>
              <dt className="text-ink-3">Username</dt>
              <dd data-testid="profile-username" className="text-ink-2 min-w-0 break-all">{username}</dd>
              <dt className="text-ink-3">Email</dt>
              <dd data-testid="profile-email" className={`min-w-0 break-all ${email_ ? 'text-ink-2' : 'text-ink-3'}`}>
                {email_ || 'None on this account'}
              </dd>
            </>
          )}
          <dt className="text-ink-3">Role</dt>
          <dd data-testid="profile-role" className="text-ink-2">{user?.role === 'admin' ? 'Administrator' : 'Member'}</dd>
        </dl>
      </div>

      <div className="section-rule my-5" />
      <div className="label-caps mb-3">Display</div>
      <label className="flex items-center gap-3 text-caption text-ink-2">
        <input type="checkbox" checked={sidebarCollapsed} onChange={toggleSidebar} data-testid="profile-sidebar"
          className="h-4 w-4 shrink-0 accent-accent [color-scheme:dark] focus-quiet" />
        Collapse the sidebar
      </label>

      <div className="section-rule my-5" />
      <div className="label-caps mb-3">Request a name change</div>
      <div className="flex flex-col gap-3">
        <input data-testid="profile-display-name" value={name} onChange={(e) => setName(e.target.value)}
          className="h-10 border-b border-line bg-transparent text-ink outline-none focus:border-ink" />
        <button data-testid="profile-request-name" disabled={busy || !name.trim()}
          onClick={() => run(() => api.createAccountRequest('display_name', name.trim()).then(() => {}), 'Name change submitted for approval.')}
          className="self-start h-9 px-4 rounded-md border border-line text-caption text-ink-2 hover:text-ink focus-quiet disabled:opacity-40">
          Request approval
        </button>
      </div>

      <div className="section-rule my-5" />
      <div className="label-caps mb-3">Request an email change</div>
      <div className="flex flex-col gap-3">
        <input data-testid="profile-email" value={email} onChange={(e) => setEmail(e.target.value)}
          className="h-10 border-b border-line bg-transparent text-ink outline-none focus:border-ink" />
        <button data-testid="profile-request-email" disabled={busy || !email.trim()}
          onClick={() => run(() => api.createAccountRequest('email', email.trim()).then(() => {}), 'Email change submitted for approval.')}
          className="self-start h-9 px-4 rounded-md border border-line text-caption text-ink-2 hover:text-ink focus-quiet disabled:opacity-40">
          Request approval
        </button>
      </div>

      <div className="section-rule my-5" />
      <div className="label-caps mb-3">Change password</div>
      <p className="text-micro text-ink-3 mb-3">Changing it ends other signed-in sessions on this account. This one stays until you sign out.</p>
      <div className="flex flex-col gap-3">
        <input data-testid="profile-current-password" type="password" autoComplete="current-password" placeholder="Current password"
          value={current} onChange={(e) => setCurrent(e.target.value)}
          className="h-10 border-b border-line bg-transparent text-ink outline-none focus:border-ink placeholder:text-ink-3" />
        <input data-testid="profile-new-password" type="password" autoComplete="new-password" placeholder="New password"
          value={next} onChange={(e) => setNext(e.target.value)}
          className="h-10 border-b border-line bg-transparent text-ink outline-none focus:border-ink placeholder:text-ink-3" />
        <button data-testid="profile-change-password" disabled={busy || !current || !next}
          onClick={() => run(async () => {
            await api.changePassword(current, next)
            setCurrent(''); setNext('')
          }, 'Password changed. Other sessions on this account have ended.')}
          className="self-start h-9 px-4 rounded-md border border-line text-caption text-ink-2 hover:text-ink focus-quiet disabled:opacity-40">
          Change password
        </button>
      </div>

      <div className="section-rule my-5" />
      <div className="label-caps mb-3">Requests</div>
      {requests.length === 0 && <div className="text-caption text-ink-3">No account requests.</div>}
      <div className="flex flex-col gap-2" data-testid="profile-requests">
        {requests.map((r) => (
          <div key={r.id} data-testid={`profile-request-${r.id}`} className="rounded-md border border-line-soft px-3 py-2 text-caption">
            <div className="text-ink">{kindLabel(r.kind)}{r.proposed ? ` → ${r.proposed}` : ''}</div>
            <div className="text-ink-3 mt-0.5">{stateLabel(r.state)}</div>
            {r.admin_note && <div className="text-ink-2 mt-1">{r.admin_note}</div>}
          </div>
        ))}
      </div>

      <div className="min-h-[1rem] mt-4">
        {error && <div role="alert" className="text-caption text-ink-2">{error}</div>}
        {note && <div className="text-caption text-ink-2">{note}</div>}
      </div>
    </div>
  )
}
