// Admin Console — the privileged control surface, in its own bundle. Only the admin's sign-in names
// it, and the route that serves it doesn't exist for anyone else. Accounts, the audit log, Operations, and scoped
// Debugging (named-service restarts and logs, with NO free-text command input anywhere). Full-screen overlay.
import { useCallback, useEffect, useState } from 'react'
import { api, ApiError } from './client'
import { CloseIcon } from '../components/icons'
import { engineRuntimeLabel } from '../lib/models'
import type { AccountRequest, AccountRequestCounts, AccountRequestQuery, AdminAiProviders, AdminConnector, AdminConnectorType, AdminUser, AuditArchive, AuditEntry, AuditFilters, AuditPage, ModelPolicy, NodeService, RejectedCandidates, RosterEntry, AdminHealth, ServiceState, UserActivity } from './types'

type Tab = 'accounts' | 'logs' | 'ops' | 'connectors' | 'providers' | 'debug'

// Platform roles shown with a readable, consistent label. Display only: authorization stays with the
// server's role field (admin vs member), which this never rewrites. Firm roles such as Architect are a
// separate concept the backend does not yet model and are intentionally not inferred from this field.
function roleLabel(role: string): string {
  if (role === 'admin') return 'Administrator'
  if (role === 'member') return 'Member'
  return role ? role.charAt(0).toUpperCase() + role.slice(1) : 'Member'
}

// The roster authorizes self-registration; it grants a PLATFORM role, not a firm or professional title.
// Only one admin exists (enforced by the database), so a roster entry registers as a Member. A stray
// firm title in the data (for example "architect") is never shown here as if it were a platform role.
function rosterRoleLabel(role: string): string {
  return role === 'admin' ? 'Administrator' : 'Member'
}

export function AdminConsole({ onClose: closeConsole }: { onClose: () => void }) {
  const [tab, setTab] = useState<Tab>('accounts')

  useEffect(() => {
    function onKey(e: KeyboardEvent) { if (e.key === 'Escape') closeConsole() }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [closeConsole])

  return (
    <div className="fixed inset-0 z-[70] bg-black flex flex-col animate-fade-in">
      <header className="h-16 shrink-0 border-b border-line flex items-center justify-between px-8">
        <div className="flex items-center gap-4">
          <span className="label-caps text-ink">Admin Console</span>
          <span className="text-caption text-ink-3">privileged · server-side admin-gated · sealed</span>
        </div>
        <button onClick={closeConsole} aria-label="Close console"
          className="w-9 h-9 rounded-md flex items-center justify-center text-ink-3 hover:text-ink hover:bg-surface/70 focus-quiet">
          <CloseIcon size={18} />
        </button>
      </header>

      <nav className="shrink-0 flex gap-1 px-8 pt-4">
        {(['accounts', 'logs', 'ops', 'connectors', 'providers', 'debug'] as Tab[]).map((t) => (
          <button key={t} onClick={() => setTab(t)} data-testid={`admin-tab-${t}`}
            className={`px-4 py-2 rounded-md text-caption transition-colors focus-quiet
              ${tab === t ? 'bg-surface text-ink' : 'text-ink-3 hover:text-ink hover:bg-surface/50'}`}>
            {{ accounts: 'Accounts', logs: 'Audit log', ops: 'Operations', connectors: 'Connectors', providers: 'AI providers', debug: 'Debugging' }[t]}
          </button>
        ))}
      </nav>

      <div className="flex-1 overflow-y-auto px-8 py-6">
        {tab === 'accounts' && <AccountsTab />}
        {tab === 'logs' && <LogsTab />}
        {tab === 'ops' && <OpsTab />}
        {tab === 'connectors' && <ConnectorsTab />}
        {tab === 'providers' && <ProvidersTab />}
        {tab === 'debug' && <DebugTab />}
      </div>
    </div>
  )
}

function Banner({ msg }: { msg: { kind: 'ok' | 'err'; text: string } | null }) {
  if (!msg) return null
  return (
    <div className={`mb-4 rounded-md border px-3 py-2 text-caption ${msg.kind === 'ok'
      ? 'border-line text-ink-2' : 'border-[#7a3a3a] text-[#e6a8a8]'}`}>{msg.text}</div>
  )
}

function Section({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <section className="mb-8">
      <div className="label-caps mb-3">{title}</div>
      {children}
    </section>
  )
}

// ── Accounts ─────────────────────────────────────────────────────────────────
type Notice = { kind: 'ok' | 'err'; text: string } | null

function when(ts?: number | null) {
  return ts ? new Date(ts * 1000).toLocaleString() : 'never'
}

// A time on a request: the same readable form everywhere, with the exact UTC value on hover and for assistive
// tech. In a request's details the exact value is also written out beside it.
function isoTime(ts: number) {
  return new Date(ts * 1000).toISOString()
}

function Stamp({ ts, exact }: { ts?: number | null; exact?: boolean }) {
  if (!ts) return <>{exact ? '(none)' : 'never'}</>
  return (
    <>
      <time dateTime={isoTime(ts)} title={isoTime(ts)}>{when(ts)}</time>
      {exact && <span className="text-ink-3"> · {isoTime(ts)}</span>}
    </>
  )
}

function failure(e: unknown, fallback: string) {
  return e instanceof ApiError ? e.message : fallback
}

// A strong password to pass on to someone, who should change it. getRandomValues works over plain http.
function randomPassword() {
  const chars = 'abcdefghjkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789'
  return Array.from(crypto.getRandomValues(new Uint8Array(16)), (n) => chars[n % chars.length]).join('')
}

function requestKind(kind: string) {
  if (kind === 'display_name') return 'Name'
  if (kind === 'email') return 'Email'
  if (kind === 'password_recovery') return 'Password recovery'
  return kind
}

// The request queue opens on what needs doing. Completed requests are a filter away, and archived ones are out
// of every list but their own. The server does the filtering; this only says which view is wanted.
type RequestView = 'pending' | 'approved' | 'rejected' | 'expired' | 'archived' | 'all'
type RequestFilters = { view: RequestView; kind: string; who: string; from: string; to: string }
const NO_REQUEST_FILTERS: RequestFilters = { view: 'pending', kind: '', who: '', from: '', to: '' }

function requestQuery(f: RequestFilters): AccountRequestQuery {
  const narrowed = { kind: f.kind || undefined, user: f.who.trim() || undefined, start: dayStart(f.from), end: dayEnd(f.to) }
  if (f.view === 'archived') return { ...narrowed, archived: 'only' }
  if (f.view === 'all') return { ...narrowed, archived: 'include' }
  return { ...narrowed, state: f.view }
}

function requestState(state: string) {
  return state ? state.charAt(0).toUpperCase() + state.slice(1) : 'Unknown'
}

function AccountsTab() {
  const [users, setUsers] = useState<AdminUser[]>([])
  const [roster, setRoster] = useState<RosterEntry[]>([])
  const [requests, setRequests] = useState<AccountRequest[]>([])
  const [counts, setCounts] = useState<AccountRequestCounts | null>(null)
  const [filters, setFilters] = useState<RequestFilters>(NO_REQUEST_FILTERS)
  const [detail, setDetail] = useState<string | null>(null)
  const [notes, setNotes] = useState<Record<string, string>>({})
  const [msg, setMsg] = useState<Notice>(null)
  const [open, setOpen] = useState<string | null>(null)
  const [newEmail, setNewEmail] = useState('')
  const [newName, setNewName] = useState('')
  const [form, setForm] = useState({ username: '', email: '', display_name: '', password: '' })

  const load = useCallback(async () => {
    try {
      const [u, r, q] = await Promise.all([api.users(), api.roster(), api.accountRequests(requestQuery(filters))])
      setUsers(u.users); setRoster(r.roster); setRequests(q.requests); setCounts(q.counts ?? null)
    } catch (e) { setMsg({ kind: 'err', text: failure(e, 'load failed') }) }
  }, [filters])
  useEffect(() => { load() }, [load])

  async function act<T>(run: () => Promise<T>, ok: string) {
    setMsg(null)
    try { await run(); setMsg({ kind: 'ok', text: ok }); await load(); return true }
    catch (e) { setMsg({ kind: 'err', text: failure(e, 'action failed') }); return false }
  }

  async function create() {
    const made = await act(() => api.createUser({ username: form.username.trim(), password: form.password, email: form.email.trim(),
      display_name: form.display_name.trim() }), `Created ${form.username.trim()}. Pass the password on out of band.`)
    if (made) setForm({ username: '', email: '', display_name: '', password: '' })
  }

  return (
    <div className="max-w-[980px]">
      <Banner msg={msg} />

      <Section title="Account requests">
        <div className="flex flex-wrap items-end gap-3 mb-3">
          <Sel label="Show" value={filters.view} onChange={(v) => setFilters({ ...filters, view: v as RequestView })} testid="account-request-filter" allowEmpty={false}
            options={[['pending', 'Pending'], ['approved', 'Approved'], ['rejected', 'Rejected'], ['expired', 'Expired'], ['archived', 'Archived'], ['all', 'All']]} />
          <Sel label="Type" value={filters.kind} onChange={(v) => setFilters({ ...filters, kind: v })} testid="account-request-kind"
            options={[['display_name', 'Name'], ['email', 'Email'], ['password_recovery', 'Password recovery']]} />
          <Inp label="User" value={filters.who} onChange={(v) => setFilters({ ...filters, who: v })} placeholder="name, username or email" testid="account-request-user" />
          {/* the date range is one control: From and To wrap together, never one alone */}
          <div className="flex flex-wrap items-end gap-3">
            <Inp label="From" type="date" value={filters.from} onChange={(v) => setFilters({ ...filters, from: v })} testid="account-request-from" />
            <Inp label="To" type="date" value={filters.to} onChange={(v) => setFilters({ ...filters, to: v })} testid="account-request-to" />
            <Quiet testid="account-request-reset" onClick={() => setFilters(NO_REQUEST_FILTERS)}>Reset</Quiet>
          </div>
        </div>
        {counts && (
          <div className="text-micro text-ink-3 mb-3" data-testid="account-request-counts">
            {counts.pending} pending · {counts.approved} approved · {counts.rejected} rejected · {counts.expired} expired · {counts.archived} archived
          </div>
        )}
        <div className="rounded-lg border border-line divide-y divide-line-soft" data-testid="account-requests">
          {requests.length === 0 && <Empty>{filters.view === 'pending' ? 'No requests are waiting.' : 'No requests in this view.'}</Empty>}
          {requests.map((r) => (
            <div key={r.id} data-testid={`account-request-${r.id}`} className="px-3 py-3 text-caption">
              <div className="flex flex-wrap items-center gap-2">
                <span className="text-ink">{r.display_name || r.username}</span>
                <span className="text-ink-3">{r.username}</span>
                <span className="px-2 py-0.5 rounded-full border text-micro border-line text-ink-3">{requestKind(r.kind)}</span>
                <span data-testid={`account-request-state-${r.id}`} className={`px-2 py-0.5 rounded-full border text-micro ${r.state === 'pending' ? 'border-accent-soft text-accent' : 'border-line text-ink-3'}`}>{requestState(r.state)}</span>
                {r.archived && <span data-testid={`account-request-archived-${r.id}`} className="px-2 py-0.5 rounded-full border text-micro border-line text-ink-3">Archived</span>}
                <span className="flex-1" />
                <span className="text-ink-3 text-micro">requested <Stamp ts={r.created_at} /></span>
              </div>
              {r.kind !== 'password_recovery' && r.proposed && (
                <div className="text-ink-2 mt-1">Requested: {r.proposed}{r.previous ? ` (was ${r.previous})` : ''}</div>
              )}
              {r.kind === 'password_recovery' && (
                <div className="text-ink-3 mt-1">No password is shown. Approving this does not reset the password and does not send email. On this machine, run reset_password.py and pass the new password to the person in person.</div>
              )}
              {r.requester_note && <div className="text-ink-3 mt-1">{r.requester_note}</div>}
              {r.admin_note && <div className="text-ink-3 mt-1">Note: {r.admin_note}</div>}
              {r.state !== 'pending' && (
                <div className="text-ink-3 text-micro mt-1">
                  {requestState(r.state)}{r.resolved_by_name ? ` by ${r.resolved_by_name}` : ''}{r.resolved_at ? <>, <Stamp ts={r.resolved_at} /></> : ''}
                  {r.archived ? <> · archived{r.archived_by_name ? ` by ${r.archived_by_name}` : ''}{r.archived_at ? <>, <Stamp ts={r.archived_at} /></> : ''}</> : ''}
                </div>
              )}
              {r.state === 'pending' && (
                <div className="flex flex-wrap items-end gap-2 mt-3">
                  <Inp label="Note" value={notes[r.id] ?? ''} onChange={(v) => setNotes((n) => ({ ...n, [r.id]: v }))} />
                  <Btn testid={`account-request-approve-${r.id}`} onClick={() => act(() => api.resolveAccountRequest(r.id, 'approved', notes[r.id]), `Approved ${requestKind(r.kind)} for ${r.username}`)}>Approve</Btn>
                  <Quiet testid={`account-request-reject-${r.id}`} onClick={() => act(() => api.resolveAccountRequest(r.id, 'rejected', notes[r.id]), `Rejected ${requestKind(r.kind)} for ${r.username}`)}>Reject</Quiet>
                </div>
              )}
              <div className="flex flex-wrap items-center gap-2 mt-3">
                <Quiet testid={`account-request-details-${r.id}`} onClick={() => setDetail(detail === r.id ? null : r.id)}>{detail === r.id ? 'Hide details' : 'Details'}</Quiet>
                {r.state !== 'pending' && !r.archived && (
                  <Quiet testid={`account-request-archive-${r.id}`} onClick={() => act(() => api.archiveAccountRequest(r.id), `Archived the ${requestKind(r.kind).toLowerCase()} request from ${r.username}. It is under Archived, in full.`)}>Archive</Quiet>
                )}
                {r.archived && (
                  <Quiet testid={`account-request-unarchive-${r.id}`} onClick={() => act(() => api.unarchiveAccountRequest(r.id), `Returned the ${requestKind(r.kind).toLowerCase()} request from ${r.username} to ${requestState(r.state)}.`)}>Return to list</Quiet>
                )}
              </div>
              {detail === r.id && <RequestDetail r={r} />}
            </div>
          ))}
        </div>
        <div className="text-micro text-ink-3 mt-3 leading-relaxed" data-testid="account-request-policy">
          Archiving takes a completed request out of the working lists and keeps it, with every detail, under Archived.
          Nothing here deletes a request, and an archived one can't return as pending. Approvals, rejections, archiving and
          returning are each recorded in the audit log.
        </div>
      </Section>

      <Section title="Create a user">
        <div className="flex flex-wrap items-end gap-3">
          <Inp label="Username" value={form.username} onChange={(v) => setForm({ ...form, username: v })} placeholder="a.person" />
          <Inp label="Email" value={form.email} onChange={(v) => setForm({ ...form, email: v })} placeholder="name@example.com" />
          <Inp label="Name" value={form.display_name} onChange={(v) => setForm({ ...form, display_name: v })} />
          <Inp label="Password" value={form.password} onChange={(v) => setForm({ ...form, password: v })} />
          <Quiet onClick={() => setForm({ ...form, password: randomPassword() })}>Generate</Quiet>
          <Btn onClick={create} disabled={!form.username.trim() || !form.password}>Create</Btn>
        </div>
      </Section>

      <Section title={`Users (${users.length})`}>
        <div className="rounded-lg border border-line divide-y divide-line-soft" data-testid="users">
          {users.map((u) => (
            <div key={u.id}>
              <button onClick={() => setOpen(open === u.id ? null : u.id)} data-testid={`user-${u.username}`} aria-expanded={open === u.id}
                className="w-full flex items-center gap-3 px-3 py-2.5 text-caption text-left hover:bg-surface/40 focus-quiet">
                <span className="text-ink w-[170px] truncate">{u.display_name || u.username}</span>
                <span className="text-ink-2 w-[150px] truncate">{u.username}</span>
                <span className="text-ink-3 flex-1 truncate">{u.email || 'no email'}</span>
                <span data-testid={`user-role-${u.username}`} className={`inline-flex items-center justify-center px-2 py-0.5 rounded-full border text-micro ${u.role === 'admin' ? 'border-accent-soft text-accent' : 'border-line text-ink-3'}`}>{roleLabel(u.role)}</span>
                {u.disabled ? <span className="text-[#e6a8a8] text-micro">disabled</span> : null}
                {u.locked ? <span className="text-accent text-micro">locked out</span> : null}
                <span className="text-ink-3 text-micro w-[170px] truncate text-right">last in: {when(u.last_login)}</span>
              </button>
              {open === u.id && <UserDetail user={u} act={act} onGone={() => setOpen(null)} />}
            </div>
          ))}
        </div>
      </Section>

      <Section title={`Roster — authorizes self-registration (${roster.length})`}>
        <div className="flex flex-wrap items-end gap-3 mb-3">
          <Inp label="Email" value={newEmail} onChange={setNewEmail} placeholder="user1@example.com" />
          <Inp label="Name" value={newName} onChange={setNewName} />
          <Btn onClick={() => act(() => api.rosterAdd(newEmail.trim(), newName.trim() || undefined)
            .then(() => { setNewEmail(''); setNewName('') }), `Authorized ${newEmail}`)} disabled={!newEmail}>Add</Btn>
        </div>
        <div className="rounded-lg border border-line divide-y divide-line-soft">
          {roster.map((r) => (
            <div key={r.email} className="flex items-center gap-3 px-3 py-2.5 text-caption">
              <span className="text-ink flex-1 truncate">{r.email}</span>
              <span data-testid={`roster-role-${r.email}`} className="inline-flex items-center justify-center min-w-[92px] px-2 py-0.5 rounded-full border text-micro border-line text-ink-3">{rosterRoleLabel(r.role)}</span>
              <span className="text-ink-3 text-micro w-[72px] text-center">{r.registered ? 'registered' : 'pending'}</span>
              <button onClick={() => act(() => api.rosterRemove(r.email), `Removed ${r.email} from roster`)}
                className="text-micro text-ink-3 hover:text-ink focus-quiet">Remove</button>
            </div>
          ))}
        </div>
      </Section>
    </div>
  )
}

function UserDetail({ user, act, onGone }: { user: AdminUser; act: <T>(run: () => Promise<T>, ok: string) => Promise<boolean>; onGone: () => void }) {
  const [edit, setEdit] = useState({ username: user.username, email: user.email ?? '', display_name: user.display_name ?? '' })
  const [password, setPassword] = useState('')
  const [confirmDelete, setConfirmDelete] = useState('')
  const [activity, setActivity] = useState<UserActivity | null>(null)
  const [activityFailed, setActivityFailed] = useState(false)
  const isAdmin = user.role === 'admin'

  const loadActivity = useCallback(async (before?: number) => {
    const page = await api.activity(user.username, before)
    setActivity((prev) => (before && prev ? { ...page, audit: [...prev.audit, ...page.audit] } : page))
  }, [user.username])
  useEffect(() => { loadActivity().catch(() => setActivityFailed(true)) }, [loadActivity, user.sessions, user.disabled, user.locked])

  return (
    <div className="px-4 py-4 bg-paper-2/30 flex flex-col gap-5" data-testid="user-detail">
      <div>
        <div className="label-caps mb-2">Edit (username, email, name)</div>
        <div className="flex flex-wrap items-end gap-3">
          <Inp label="Username" value={edit.username} onChange={(v) => setEdit({ ...edit, username: v })} />
          <Inp label="Email" value={edit.email} onChange={(v) => setEdit({ ...edit, email: v })} />
          <Inp label="Name" value={edit.display_name} onChange={(v) => setEdit({ ...edit, display_name: v })} />
          <Btn onClick={() => act(() => api.editUser(user.username, edit), `Saved ${edit.username}`)}>Save</Btn>
        </div>
      </div>

      <div>
        <div className="label-caps mb-2">Reset password. Ends their sessions; pass it on out of band</div>
        <div className="flex flex-wrap items-end gap-3">
          <Inp label="New password" value={password} onChange={setPassword} />
          <Quiet onClick={() => setPassword(randomPassword())}>Generate</Quiet>
          <Btn disabled={!password} onClick={() => act(() => api.reset(user.username, password), `Password reset for ${user.username}. Sessions ended.`).then((ok) => { if (ok) setPassword('') })}>Reset</Btn>
        </div>
      </div>

      <div className="flex flex-wrap items-center gap-2">
        {!isAdmin && (
          <Quiet onClick={() => act(() => api.setDisabled(user.username, !user.disabled), `${user.disabled ? 'Enabled' : 'Disabled'} ${user.username}`)}>
            {user.disabled ? 'Enable' : 'Disable'}
          </Quiet>
        )}
        <Quiet onClick={() => act(() => api.unlock(user.username), `Cleared sign-in failures for ${user.username}`)}>Clear lockout</Quiet>
        <Quiet onClick={() => act(() => api.signOut(user.username), `Ended ${user.username}'s sessions`)}>Sign out everywhere</Quiet>
        <span className="text-micro text-ink-3 ml-2">{user.sessions ?? 0} active session(s) · {user.conversations ?? 0} conversation(s) · joined {when(user.created_at)}</span>
      </div>

      {!isAdmin && (
        <div>
          <div className="label-caps mb-2">Delete. Removes the account, conversations, and uploads. The audit log stays</div>
          <div className="flex flex-wrap items-end gap-3">
            <Inp label={`Type ${user.username} to confirm`} value={confirmDelete} onChange={setConfirmDelete} />
            <Btn disabled={confirmDelete !== user.username} onClick={() => act(() => api.deleteUser(user.username), `Deleted ${user.username}`).then((ok) => { if (ok) onGone() })}>Delete</Btn>
          </div>
        </div>
      )}

      <div>
        <div className="label-caps mb-2">Activity</div>
        {activity ? (
          <>
            <div className="text-micro text-ink-3 mb-2">
              Jobs: {Object.entries(activity.jobs).map(([k, v]) => `${k} ${v}`).join(', ') || 'none'} · uploads: {activity.uploads}
              {activity.conversations.length > 0 && ` · recent: ${activity.conversations.slice(0, 3).map((c) => c.title).join('; ')}`}
            </div>
            <div className="rounded-lg border border-line divide-y divide-line-soft max-h-[32vh] overflow-y-auto">
              {activity.audit.length === 0 && <Empty>Nothing recorded for this account.</Empty>}
              {activity.audit.map((e) => <AuditRow key={e.id} e={e} />)}
            </div>
            {activity.next && <div className="mt-2"><Quiet onClick={() => loadActivity(activity.next ?? undefined)}>Older</Quiet></div>}
          </>
        ) : <Empty>{activityFailed ? "Couldn't load this account's activity." : 'Loading…'}</Empty>}
      </div>
    </div>
  )
}

// Everything a request holds, as it was made and resolved. The same for an archived request as for any other.
function RequestDetail({ r }: { r: AccountRequest }) {
  const rows: [string, React.ReactNode][] = [
    ['Request', r.id],
    ['Type', requestKind(r.kind)],
    ['Status', `${requestState(r.state)}${r.archived ? ' · archived' : ''}`],
    ['Requested by', [r.display_name, r.username, r.email].filter(Boolean).join(' · ') || '(account removed)'],
    ['Requested', r.kind === 'password_recovery' ? 'Help signing in. No password is held on a request.' : r.proposed || '(none)'],
    ['Replaced', r.kind === 'password_recovery' ? '(not applicable)' : r.previous || (r.state === 'approved' ? '(not recorded for this request)' : '(nothing was changed)')],
    ['Their note', r.requester_note || '(none)'],
    ['Admin note', r.admin_note || '(none)'],
    ['Made', <Stamp ts={r.created_at} exact />],
    ['Resolved', r.resolved_at ? <><Stamp ts={r.resolved_at} exact />{r.resolved_by_name ? ` by ${r.resolved_by_name}` : ''}</> : '(not resolved)'],
    ['Expiry', <Stamp ts={r.expires_at} exact />],
    ['Archived', r.archived ? <><Stamp ts={r.archived_at} exact />{r.archived_by_name ? ` by ${r.archived_by_name}` : ''}</> : '(not archived)'],
  ]
  return (
    <dl data-testid={`account-request-detail-${r.id}`} className="mt-3 grid grid-cols-[110px_1fr] gap-x-3 gap-y-1 text-micro">
      {rows.map(([k, v]) => (
        <div key={k} className="contents"><dt className="text-ink-3">{k}</dt><dd className="text-ink-2 break-all whitespace-pre-wrap">{v}</dd></div>
      ))}
    </dl>
  )
}

// ── External AI providers (read-only) ────────────────────────────────────────
// The switch is the UI API service's own configuration, so this shows it and has nothing to change it with.
// Opening the tab reads one admin route on this server. It contacts no provider.
function ProvidersTab() {
  const [info, setInfo] = useState<AdminAiProviders | null>(null)
  const [failed, setFailed] = useState(false)

  const load = useCallback(async () => {
    try { setInfo(await api.aiProviders()); setFailed(false) }
    catch { setInfo(null); setFailed(true) }
  }, [])
  useEffect(() => { load() }, [load])

  if (failed) {
    return (
      <div className="max-w-[920px]" data-testid="admin-providers">
        <Banner msg={{ kind: 'err', text: "This server didn't report its external-provider state, so nothing is shown here as on or off." }} />
        <Quiet onClick={load}>Check again</Quiet>
      </div>
    )
  }
  if (!info) return <div className="max-w-[920px]" data-testid="admin-providers"><Empty>Loading…</Empty></div>

  const on = info.enabled
  return (
    <div className="max-w-[920px]" data-testid="admin-providers">
      <div data-testid="provider-state" data-enabled={on ? 'true' : 'false'}
        className={`mb-6 rounded-md border px-3 py-2.5 text-caption leading-relaxed ${on ? 'border-[#7a3a3a] text-[#e6a8a8]' : 'border-line text-ink-2'}`}>
        {on
          ? 'External AI providers are ON for this deployment. A user who adds their own provider can send a request outside the building, one request at a time, with their consent.'
          : 'External AI providers are OFF for this deployment. Nothing a user asks is sent outside the building. Answers come from the local models.'}
      </div>

      <Section title="State">
        <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 mb-3">
          <Fact label="External providers" value={on ? 'On' : 'Off'} testid="provider-fact-enabled" />
          <Fact label="Default inference" value={info.default_inference === 'local' ? 'Local models, on-premises' : info.default_inference} />
          <Fact label="Managed by" value={info.managed_by === 'server_configuration' ? 'Server configuration' : info.managed_by} testid="provider-fact-managed" />
          <Fact label="A change takes effect" value={info.restart_required ? `After ${info.setting.service} restarts` : 'Immediately'} />
        </div>
        <Quiet onClick={load}>Check now</Quiet>
      </Section>

      <Section title="How this is changed, and by whom">
        <div className="rounded-lg border border-line bg-paper-2/30 px-3 py-3 text-caption text-ink-2 leading-relaxed" data-testid="provider-authority">
          <p>
            There is no switch for this in the console. It belongs to the configuration of {info.setting.service}: the
            setting <code className="text-ink">{info.setting.name}</code>, which is on only when it is exactly <code className="text-ink">{info.setting.on_value}</code>.
            Right now it is {info.setting.present ? (on ? 'set to that value' : 'set to another value, which counts as off') : 'not set, which is off'}.
          </p>
          <p className="mt-2">
            Whoever administers the application server changes that setting there and restarts {info.setting.service}. Until then this page, and
            the notice users see under Connectors, stay as they are.
          </p>
          <p className="mt-2">
            Turning it on allows office content to leave the building, so it is the system owner's decision. The console's admin account can
            see the state here and cannot change it.
          </p>
        </div>
      </Section>

      <Section title={`Approved provider types (${info.kinds.length})`}>
        <div className="rounded-lg border border-line divide-y divide-line-soft" data-testid="provider-kinds">
          {info.kinds.length === 0 && <Empty>No provider type is supported.</Empty>}
          {info.kinds.map((k) => (
            <div key={k.id} className="flex flex-wrap items-center gap-3 px-3 py-2.5 text-caption">
              <span className="text-ink w-[200px]">{k.label}</span>
              <span className="text-ink-3 flex-1 min-w-[240px]">{k.description}</span>
            </div>
          ))}
        </div>
      </Section>

      <Section title="Data leaving the building">
        <div className="rounded-md border border-[#7a3a3a] bg-paper-2/40 px-3 py-2.5 text-caption text-ink-2 leading-relaxed mb-3" data-testid="provider-egress">
          {info.disclosure}
        </div>
        <ul className="text-caption text-ink-3 leading-relaxed list-disc pl-5 space-y-1" data-testid="provider-protections">
          <li>While providers are off, the server refuses to add one, to check one, and to send anything to one. It contacts nothing.</li>
          <li>When on, each user adds their own provider with their own key. The key is stored encrypted for that user and is never shown again, to them or to the admin.</li>
          <li>Each message to a provider needs that user's consent for that one request. The local models stay the default.</li>
          <li>
            A provider's address must resolve to public internet addresses. Addresses on this network are refused
            {info.private_hosts.length ? `, except the hosts the server's configuration names: ${info.private_hosts.join(', ')}.` : '; the server names no exceptions.'}
          </li>
          <li>Adding, checking, using and removing a provider are recorded in the audit log, without the message or the key.</li>
        </ul>
      </Section>

      <Section title={`Stored by users (${info.usage.providers})`}>
        <div className="rounded-lg border border-line divide-y divide-line-soft" data-testid="provider-usage">
          {info.usage.users.length === 0 && <Empty>Nobody has a provider stored.</Empty>}
          {info.usage.users.map((u) => (
            <div key={u.username} className="flex items-center gap-3 px-3 py-2.5 text-caption">
              <span className="text-ink flex-1 truncate">{u.username}</span>
              <span className="text-ink-3">{u.providers} stored</span>
            </div>
          ))}
        </div>
        <div className="text-micro text-ink-3 mt-3 leading-relaxed">
          {info.usage.stored_keys} encrypted key(s) held. Counts only: names, addresses and keys are not shown here. A user can remove
          their own stored provider at any time, also while providers are off{on ? '' : '; a stored one cannot be used until they are on'}.
        </div>
      </Section>
    </div>
  )
}

function Fact({ label, value, testid }: { label: string; value: string; testid?: string }) {
  return (
    <div className="rounded-lg border border-line bg-paper-2/30 px-3 py-2.5">
      <div className="label-caps mb-1">{label}</div>
      <div className="text-caption text-ink" data-testid={testid}>{value}</div>
    </div>
  )
}

// ── Audit log ────────────────────────────────────────────────────────────────
function dayStart(value: string) { return value ? new Date(`${value}T00:00:00`).getTime() / 1000 : undefined }
function dayEnd(value: string) { return value ? new Date(`${value}T23:59:59.999`).getTime() / 1000 : undefined }

function LogsTab() {
  const [page, setPage] = useState<AuditPage | null>(null)
  const [rows, setRows] = useState<AuditEntry[]>([])
  const [archives, setArchives] = useState<AuditArchive[]>([])
  const [msg, setMsg] = useState<Notice>(null)
  const [f, setF] = useState({ action: '', level: '', user: '', from: '', to: '', text: '' })
  const [clearing, setClearing] = useState(false)
  const [typed, setTyped] = useState('')

  const filters: AuditFilters = { action: f.action || undefined, level: f.level || undefined, user: f.user || undefined,
    start: dayStart(f.from), end: dayEnd(f.to), text: f.text || undefined }

  const load = useCallback(async () => {
    try {
      const [p, a] = await Promise.all([api.audit(filters), api.archives()])
      setPage(p); setRows(p.audit); setArchives(a.archives)
    } catch (e) { setMsg({ kind: 'err', text: failure(e, 'load failed') }) }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [f])
  useEffect(() => { load() }, [load])

  async function older() {
    if (!page?.next) return
    try {
      const p = await api.audit(filters, page.next)
      setPage(p); setRows((prev) => [...prev, ...p.audit])
    } catch (e) { setMsg({ kind: 'err', text: failure(e, 'load failed') }) }
  }
  async function exportAs(format: 'csv' | 'jsonl') {
    try { await api.exportAudit(format, filters); setMsg({ kind: 'ok', text: `Exported as ${format}. The export is recorded in the log.` }); await load() }
    catch (e) { setMsg({ kind: 'err', text: failure(e, 'export failed') }) }
  }
  async function clear() {
    try {
      const r = await api.clearAudit(typed)
      setMsg({ kind: 'ok', text: `Cleared ${r.entries} entries, archived first as ${r.archive}. The clear itself is in the log.` })
      setClearing(false); setTyped(''); await load()
    } catch (e) { setMsg({ kind: 'err', text: failure(e, 'clear failed') }) }
  }

  const facets = page?.facets
  return (
    <div className="max-w-[1100px]" data-testid="logs">
      <Banner msg={msg} />
      <div className="flex flex-wrap items-end gap-3 mb-4">
        <Sel label="Type" value={f.action} onChange={(v) => setF({ ...f, action: v })} testid="log-type"
          options={[...(facets?.families ?? []).map((a) => [a, `${a}.*`]), ...(facets?.actions ?? []).map((a) => [a, a])] as [string, string][]} />
        <Sel label="Level" value={f.level} onChange={(v) => setF({ ...f, level: v })} testid="log-level" options={[['info', 'info'], ['warn', 'warn'], ['error', 'error']]} />
        <Sel label="User" value={f.user} onChange={(v) => setF({ ...f, user: v })} testid="log-user" options={(facets?.actors ?? []).map((a) => [a, a]) as [string, string][]} />
        <Inp label="From" type="date" value={f.from} onChange={(v) => setF({ ...f, from: v })} />
        <Inp label="To" type="date" value={f.to} onChange={(v) => setF({ ...f, to: v })} />
        <Inp label="Contains" value={f.text} onChange={(v) => setF({ ...f, text: v })} />
        <Quiet onClick={() => setF({ action: '', level: '', user: '', from: '', to: '', text: '' })}>Reset</Quiet>
      </div>

      <div className="flex flex-wrap items-center gap-2 mb-3">
        <span className="text-caption text-ink-3" data-testid="log-count">{page?.total ?? 0} matching · showing {rows.length}</span>
        <span className="flex-1" />
        <Quiet onClick={() => load()}>Refresh</Quiet>
        <Quiet onClick={() => exportAs('csv')}>Export CSV</Quiet>
        <Quiet onClick={() => exportAs('jsonl')}>Export JSONL</Quiet>
        <Quiet onClick={() => setClearing(!clearing)}>Clear…</Quiet>
      </div>

      {clearing && (
        <div className="mb-4 rounded-md border border-[#7a3a3a] bg-paper-2/40 px-3 py-3 flex flex-wrap items-end gap-3">
          <span className="text-caption text-ink-2 flex-1 min-w-[260px]">
            This archives the whole log to a checksummed file first, then empties it. It records that you cleared it, and when, and that can't be removed from here.
          </span>
          <Inp label="Type CLEAR" value={typed} onChange={setTyped} />
          <Btn disabled={typed !== 'CLEAR'} onClick={clear}>Archive and clear</Btn>
        </div>
      )}

      <div className="rounded-lg border border-line divide-y divide-line-soft" data-testid="log-rows">
        {rows.length === 0 && <Empty>Nothing matches.</Empty>}
        {rows.map((e) => <AuditRow key={e.id} e={e} expandable />)}
      </div>
      {page?.next && <div className="mt-3"><Quiet onClick={older}>Older entries</Quiet></div>}

      <Section title={`Archives (${archives.length})`}>
        <div className="rounded-lg border border-line divide-y divide-line-soft mt-6" data-testid="archives">
          {archives.length === 0 && <Empty>The log has never been cleared.</Empty>}
          {archives.map((a) => (
            <div key={a.name} className="flex items-center gap-3 px-3 py-2 text-micro">
              <span className="text-ink-2 flex-1 truncate">{a.name}</span>
              <span className="text-ink-3">{a.entries} entries</span>
              <span className="text-ink-3">cleared by {a.cleared_by}, {when(a.cleared_at)}</span>
              <span className={a.intact ? 'text-ink-3' : 'text-[#e6a8a8]'}>{a.intact ? 'checksum ok' : 'FILE MISSING OR CHANGED'}</span>
              <button onClick={() => api.downloadArchive(a.name).catch((e) => setMsg({ kind: 'err', text: failure(e, 'download failed') }))} className="text-ink-3 hover:text-ink focus-quiet">Download</button>
            </div>
          ))}
        </div>
      </Section>
    </div>
  )
}

// ── Operations ───────────────────────────────────────────────────────────────
function OpsTab() {
  const [health, setHealth] = useState<AdminHealth | null>(null)
  const [errors, setErrors] = useState<AuditEntry[]>([])
  const [lockouts, setLockouts] = useState<{ scope: string; who: string; failures: number; wait: number }[]>([])
  const [checked, setChecked] = useState('')
  const [msg, setMsg] = useState<Notice>(null)

  const load = useCallback(async () => {
    try {
      const [h, e, l] = await Promise.all([api.health(), api.errors(), api.lockouts()])
      setHealth(h); setErrors(e.errors); setLockouts(l.lockouts); setChecked(new Date().toLocaleTimeString())
    } catch (e) { setMsg({ kind: 'err', text: failure(e, 'load failed') }) }
  }, [])
  useEffect(() => { load(); const t = setInterval(load, 10000); return () => clearInterval(t) }, [load])

  const orch = (health?.orchestrator || {}) as Record<string, unknown>
  const orchStatus = String(orch.status ?? 'unknown')
  const services = (orch.services || {}) as Record<string, ServiceState>
  const queue = (orch.queue || {}) as Record<string, unknown>

  return (
    <div className="max-w-[920px]" data-testid="ops">
      <Banner msg={msg} />
      <Section title="Service health">
        <div className="flex items-center gap-3 mb-3">
          <Quiet onClick={load}>Check now</Quiet>
          <span className="text-micro text-ink-3">Checked {checked}. Refreshes every 10 seconds.</span>
          {'pending' in queue && <span className="text-micro text-ink-3">· {String(queue.pending)} job(s) queued</span>}
        </div>
        <div className="grid grid-cols-2 sm:grid-cols-3 gap-3">
          <HealthCard label="BFF · UI API" state={health?.bff === 'ok' ? 'active' : 'down'} />
          {Object.entries(health?.system.services || {}).filter(([k]) => k !== 'bff').map(([k, v]) => (
            <HealthCard key={k} label={k} state={v} detail="this PC" />
          ))}
          <HealthCard label="Orchestrator" state={orchStatus === 'ok' ? 'active' : orchStatus} detail="compute node" />
          {Object.entries(services).map(([k, s]) => (
            <HealthCard key={k} label={k} state={s.state} detail={s.detail} />
          ))}
        </div>
      </Section>

      <ModelsSection setMsg={setMsg} />

      <Section title={`Sign-in lockouts (${lockouts.length})`}>
        <div data-testid="lockouts">
          {lockouts.length === 0 ? <Empty>Nobody is locked out.</Empty> : (
            <>
              <div className="rounded-lg border border-line divide-y divide-line-soft mb-3">
                {lockouts.map((l) => (
                  <div key={`${l.scope}${l.who}`} className="flex items-center gap-3 px-3 py-2 text-micro">
                    <span className="text-ink-3 w-[80px]">{l.scope}</span>
                    <span className="text-ink-2 flex-1 truncate">{l.who}</span>
                    <span className="text-ink-3">{l.failures} failures · {Math.ceil(l.wait / 60)} min left</span>
                  </div>
                ))}
              </div>
              <Quiet onClick={() => api.clearLockouts().then(() => { setMsg({ kind: 'ok', text: 'Cleared every lockout.' }); return load() }, (e) => setMsg({ kind: 'err', text: failure(e, 'clear failed') }))}>Clear all lockouts</Quiet>
            </>
          )}
        </div>
      </Section>

      <Section title={`Recent errors / warnings (${errors.length})`}>
        {errors.length === 0 ? <Empty>No recent warnings or errors.</Empty> : (
          <div className="rounded-lg border border-line divide-y divide-line-soft max-h-[40vh] overflow-y-auto">
            {errors.map((e) => <AuditRow key={e.id} e={e} expandable />)}
          </div>
        )}
      </Section>
    </div>
  )
}

function ModelsSection({ setMsg }: { setMsg: (n: Notice) => void }) {
  const [policy, setPolicy] = useState<ModelPolicy | null>(null)
  const [allowed, setAllowed] = useState<string[]>([])
  const [def, setDef] = useState('')
  const [busyOp, setBusyOp] = useState<string | null>(null)
  const load = useCallback(async () => {
    try { const p = await api.models(); setPolicy(p); setAllowed(p.allowed); setDef(p.default ?? '') }
    catch (e) { setMsg({ kind: 'err', text: failure(e, "couldn't read the models") }) }
  }, [setMsg])
  useEffect(() => { load() }, [load])
  if (!policy) return null
  function toggle(name: string) {
    setAllowed(allowed.includes(name) ? allowed.filter((n) => n !== name) : [...allowed, name])
  }
  async function save() {
    try { await api.setModels({ default: def, allowed }); setMsg({ kind: 'ok', text: `Models saved. Default ${def}; ${allowed.length} allowed.` }); await load() }
    catch (e) { setMsg({ kind: 'err', text: failure(e, 'save failed') }) }
  }
  // Load/unload are server-admitted (fit, policy, conflict) and only ever report residency the node
  // confirms. Load is confirmed explicitly because it consumes GPU memory on the compute node.
  async function runOp(op: 'load' | 'unload', name: string) {
    if (op === 'load' && !window.confirm(`Load ${name}? This consumes GPU memory on the compute node.`)) return
    setBusyOp(name)
    try {
      const r = op === 'load' ? await api.loadModel(name) : await api.unloadModel(name)
      setMsg({ kind: r.resident === (op === 'load') ? 'ok' : 'err', text: `${name}: ${r.detail}` })
      await load()
    } catch (e) {
      setMsg({ kind: 'err', text: failure(e, `${op} failed`) })
    } finally {
      setBusyOp(null)
    }
  }
  return (
    <Section title={`Models (${policy.memory_available_gb} of ${policy.memory_total_gb} GB free)`}>
      <div className="rounded-lg border border-line divide-y divide-line-soft mb-3" data-testid="admin-models">
        {policy.models.map((m) => (
          <div key={m.name} className="flex items-center gap-3 px-3 py-2 text-caption">
            <input type="checkbox" aria-label={`Allow ${m.name}`} checked={allowed.includes(m.name)} disabled={!m.fits_ever} onChange={() => toggle(m.name)} data-testid={`allow-${m.name}`} />
            <input type="radio" name="default-model" aria-label={`Make ${m.name} the default`} checked={def === m.name} disabled={!allowed.includes(m.name)} onChange={() => setDef(m.name)} data-testid={`default-${m.name}`} />
            <span className="text-ink flex-1 truncate">{m.name}</span>
            <span className="text-micro text-ink-3">{m.size_gb} GB{m.needs_gb != null ? `, needs ${m.needs_gb}` : ''}</span>
            <span className={`text-micro ${m.loaded ? 'text-accent' : 'text-ink-3'}`} data-testid={`model-state-${m.name}`}>{engineRuntimeLabel(m)}{m.last_load_seconds ? ` · last load ${m.last_load_seconds} s` : ''}</span>
            {m.loaded ? (
              <button onClick={() => runOp('unload', m.name)} disabled={busyOp === m.name} data-testid={`unload-${m.name}`}
                className="text-micro text-ink-3 hover:text-ink focus-quiet disabled:opacity-40">{busyOp === m.name ? '…' : 'Unload'}</button>
            ) : (
              <button onClick={() => runOp('load', m.name)} disabled={busyOp === m.name || !m.fits_now || !allowed.includes(m.name)} data-testid={`load-${m.name}`}
                title={!m.fits_ever ? 'Too big for this machine' : !m.fits_now ? 'Not enough free memory right now' : !allowed.includes(m.name) ? 'Allow it first' : 'Load onto the compute node'}
                className="text-micro text-ink-3 hover:text-ink focus-quiet disabled:opacity-40">{busyOp === m.name ? '…' : 'Load'}</button>
            )}
            {!m.fits_ever && <span className="text-micro text-[#e6a8a8]">too big for this machine</span>}
          </div>
        ))}
      </div>
      <Btn disabled={!def || !allowed.includes(def)} onClick={save}>Save models</Btn>
    </Section>
  )
}

function listedConnectorState(enabled: boolean, disabledBy?: string | null): string {
  if (enabled) return 'on'
  if (disabledBy) return `off · ${disabledBy}`
  return 'off'
}

function ConnectorsTab() {
  const [types, setTypes] = useState<AdminConnectorType[]>([])
  const [connectors, setConnectors] = useState<AdminConnector[]>([])
  const [msg, setMsg] = useState<Notice>(null)

  const load = useCallback(async () => {
    try {
      const r = await api.connectors()
      setTypes(r.types)
      setConnectors(r.connectors)
    } catch (e) { setMsg({ kind: 'err', text: failure(e, 'load failed') }) }
  }, [])
  useEffect(() => { load() }, [load])

  async function act<T>(run: () => Promise<T>, ok: string) {
    setMsg(null)
    try { await run(); setMsg({ kind: 'ok', text: ok }); await load() }
    catch (e) { setMsg({ kind: 'err', text: failure(e, 'action failed') }) }
  }

  function setOffered(t: AdminConnectorType, offered: boolean) {
    const ok = offered
      ? `${t.label} is now offered to users.`
      : `${t.label} withdrawn. Existing connectors of this type are off.`
    return act(() => api.setConnectorTypeApproved(t.id, offered), ok)
  }

  function setEnabled(c: AdminConnector, enabled: boolean) {
    const ok = enabled
      ? `Enabled ${c.name} for ${c.username}.`
      : `Disabled ${c.name} for ${c.username}.`
    return act(() => api.setConnectorEnabled(c.id, enabled), ok)
  }

  return (
    <div className="max-w-[980px]" data-testid="admin-connectors">
      <Banner msg={msg} />
      <div className="mb-6 rounded-md border border-line bg-paper-2/30 px-3 py-2 text-caption text-ink-3 leading-relaxed">
        Offering a type lets users record a workstation MCP server of that kind. Withdrawing it turns their
        connectors off. Configuration and secrets are never shown here. These records are not live sessions.
      </div>

      <Section title={`Types (${types.length})`}>
        <div className="rounded-lg border border-line divide-y divide-line-soft" data-testid="connector-types">
          {types.length === 0 && <Empty>No connector types are defined.</Empty>}
          {types.map((t) => {
            const on = Boolean(t.approved)
            return (
              <div key={t.id} className="flex items-center gap-3 px-3 py-2.5 text-caption">
                <span className="text-ink w-[180px] truncate">{t.label}</span>
                <span className="text-ink-3 flex-1 truncate">{t.description}</span>
                <span className={`px-2 py-0.5 rounded-full border text-micro ${on ? 'border-accent-soft text-accent' : 'border-line text-ink-3'}`}>
                  {on ? 'offered' : 'not offered'}
                </span>
                {on && t.approved_by && <span className="text-micro text-ink-3 truncate">by {t.approved_by}</span>}
                <Quiet onClick={() => setOffered(t, !on)} testid={`admin-type-${t.id}`}>{on ? 'Withdraw' : 'Offer'}</Quiet>
              </div>
            )
          })}
        </div>
      </Section>

      <Section title={`User connectors (${connectors.length})`}>
        <div className="rounded-lg border border-line divide-y divide-line-soft" data-testid="admin-connector-list">
          {connectors.length === 0 && <Empty>Nobody has recorded a connector.</Empty>}
          {connectors.map((c) => (
            <div key={c.id} data-testid={`admin-connector-${c.id}`} className="flex items-center gap-3 px-3 py-2.5 text-caption">
              <span className="text-ink w-[140px] truncate">{c.username}</span>
              <span className="text-ink-2 w-[160px] truncate">{c.name}</span>
              <span className="text-ink-3 flex-1 truncate">{c.type_id}</span>
              <span className="text-micro text-ink-3">{listedConnectorState(c.enabled, c.disabled_by)}</span>
              <Quiet onClick={() => setEnabled(c, !c.enabled)} testid={`admin-connector-toggle-${c.id}`}>{c.enabled ? 'Disable' : 'Enable'}</Quiet>
            </div>
          ))}
        </div>
      </Section>
    </div>
  )
}

// ── Debugging (scoped) ───────────────────────────────────────────────────────
function DebugTab() {
  const [state, setState] = useState<{ services: Record<string, string>; ports_listening: Record<string, boolean> } | null>(null)
  const [restartable, setRestartable] = useState<string[]>([])
  const [node, setNode] = useState<NodeService[]>([])
  const [logService, setLogService] = useState<string>('')
  const [logCount, setLogCount] = useState(120)
  const [logLines, setLogLines] = useState<string[]>([])
  const [logNote, setLogNote] = useState<string>('')
  const [confirm, setConfirm] = useState<{ key: string; label: string } | null>(null)
  const [msg, setMsg] = useState<Notice>(null)

  const load = useCallback(async () => {
    try { const s = await api.state(); setState(s.state); setRestartable(s.restartable); setNode(s.node) }
    catch (e) { setMsg({ kind: 'err', text: failure(e, 'load failed') }) }
  }, [])
  useEffect(() => { load() }, [load])

  const targets = [
    ...restartable.map((k) => ({ key: k, label: `${k} (this PC)` })),
    ...node.map((s) => ({ key: `node:${s.key}`, label: `${s.key} (compute node)` })),
  ]

  async function viewLogs(svc: string, count = logCount) {
    setLogService(svc)
    try { const r = await api.logs(svc, count); setLogLines(r.lines); setLogNote(r.note || (r.lines.length ? '' : 'The journal has nothing for this service.')) }
    catch (e) { setMsg({ kind: 'err', text: failure(e, 'log read failed') }) }
  }
  async function doRestart(key: string, label: string) {
    setConfirm(null)
    try {
      const r = await api.restart(key)
      setMsg({ kind: r.ok ? 'ok' : 'err', text: `Restart ${label}: ${r.detail}` })
      setTimeout(load, 3000)
    } catch (e) {
      // Restarting the BFF or the UI cuts its own connection, which isn't a failure.
      setMsg({ kind: 'ok', text: `Restart ${label} sent. The connection dropped, as expected if this was the service answering. Checking again shortly.` })
      setTimeout(load, 6000)
    }
  }

  return (
    <div className="max-w-[920px]" data-testid="debug">
      <Banner msg={msg} />
      <div className="mb-5 rounded-md border border-line bg-paper-2/30 px-3 py-2 text-caption text-ink-3">
        Named services only: read their logs and restart them. There's no command input, so the console can't run anything else.
      </div>

      <Section title="State">
        <div className="mb-3"><Quiet onClick={load}>Check now</Quiet></div>
        <div className="grid grid-cols-2 sm:grid-cols-3 gap-3">
          {Object.entries(state?.services || {}).map(([k, v]) => <HealthCard key={k} label={k} state={v} detail="this PC" />)}
          {Object.entries(state?.ports_listening || {}).map(([k, v]) => <HealthCard key={`p-${k}`} label={`port · ${k}`} state={v ? 'active' : 'down'} detail="this PC" />)}
          {node.map((s) => <HealthCard key={`n-${s.key}`} label={s.key} state={s.state} detail={`compute node · ${s.unit}`} />)}
        </div>
      </Section>

      <Section title="Restart a named service">
        <div className="flex flex-wrap gap-2">
          {targets.map((t) => (
            <button key={t.key} onClick={() => setConfirm(t)} data-testid={`restart-${t.key}`}
              className="px-3 py-1.5 rounded-md border border-line text-caption text-ink-2 hover:text-ink hover:border-line-strong focus-quiet">
              Restart {t.label}
            </button>
          ))}
        </div>
        {confirm && (
          <div className="mt-3 rounded-md border border-[#7a3a3a] bg-paper-2/40 px-3 py-2.5 flex items-center gap-3">
            <span className="text-caption text-ink-2">Restart <b className="text-ink">{confirm.label}</b>? Work in progress on it stops.</span>
            <button onClick={() => doRestart(confirm.key, confirm.label)} data-testid="restart-confirm" className="text-micro uppercase tracking-wide2 px-3 py-1 rounded bg-ink text-paper hover:bg-white focus-quiet">Restart</button>
            <button onClick={() => setConfirm(null)} className="text-micro text-ink-3 hover:text-ink focus-quiet">Cancel</button>
          </div>
        )}
      </Section>

      <ReviewDiagnostics />

      <Section title="Service logs">
        <div className="flex flex-wrap items-end gap-2 mb-3">
          {targets.map((t) => (
            <button key={t.key} onClick={() => viewLogs(t.key)} data-testid={`logs-${t.key}`}
              className={`px-3 py-1.5 rounded-md border text-caption focus-quiet ${logService === t.key ? 'border-line-strong text-ink' : 'border-line text-ink-3 hover:text-ink'}`}>{t.label}</button>
          ))}
          <Sel label="Lines" value={String(logCount)} testid="log-lines" allowEmpty={false}
            onChange={(v) => { setLogCount(Number(v)); if (logService) viewLogs(logService, Number(v)) }}
            options={[['50', '50'], ['120', '120'], ['250', '250'], ['500', '500']]} />
          {logService && <Quiet onClick={() => viewLogs(logService)}>Reload</Quiet>}
        </div>
        {logNote && <div className="text-caption text-ink-3 mb-2">{logNote}</div>}
        <pre data-testid="log-output" className="rounded-lg border border-line bg-black/60 p-3 text-micro text-ink-2 max-h-[40vh] overflow-auto whitespace-pre-wrap">
          {logLines.length ? logLines.join('\n') : '(choose a service to see its recent journal)'}
        </pre>
      </Section>
    </div>
  )
}

// What a plan review's vision read raised and the review did not keep, for one job. Read-only, and each read is
// recorded in the audit log. These were not confirmed, so they are shown here and not in the conversation.
function ReviewDiagnostics() {
  const [id, setId] = useState('')
  const [found, setFound] = useState<RejectedCandidates | null>(null)
  const [msg, setMsg] = useState<Notice>(null)

  async function load() {
    setMsg(null); setFound(null)
    try { setFound(await api.rejectedCandidates(id.trim())) }
    catch (e) { setMsg({ kind: 'err', text: failure(e, 'could not read that review') }) }
  }

  return (
    <Section title="Plan review: discarded candidates">
      <div className="text-caption text-ink-3 mb-3 leading-relaxed">
        What a review's vision read raised and the review did not keep. They were not confirmed and are not findings. Users see only how many there were.
      </div>
      <Banner msg={msg} />
      <div className="flex flex-wrap items-end gap-3 mb-3">
        <Inp label="Job or result message id" value={id} onChange={setId} placeholder="job-… or msg-…" testid="diagnostics-id" />
        <Btn testid="diagnostics-load" disabled={!id.trim()} onClick={load}>Show</Btn>
      </div>
      {found && (
        <div data-testid="diagnostics-result">
          <div className="text-micro text-ink-3 mb-2">
            {found.count} discarded · review by {found.owner || 'a removed account'} · job {found.job_id ?? '(unknown)'}
          </div>
          <div className="rounded-lg border border-line divide-y divide-line-soft">
            {found.rejected_candidates.length === 0 && <Empty>This review discarded nothing.</Empty>}
            {found.rejected_candidates.map((c) => (
              <div key={c.candidate_id} className="px-3 py-2.5 text-caption" data-testid={`diagnostics-${c.candidate_id}`}>
                <div className="flex flex-wrap items-center gap-2">
                  <span className="text-ink-2">{c.file}, page {c.page}{c.sheet ? ` (${c.sheet})` : ''}</span>
                  <span className="px-2 py-0.5 rounded-full border text-micro border-line text-ink-3">not kept</span>
                </div>
                <div className="text-ink-3 mt-1">{c.reason_text}</div>
                <div className="text-ink-2 mt-1">Unconfirmed claim: {c.claim}</div>
                {c.quote && <div className="text-ink-3 mt-1">It read: {c.quote}{c.second_quote ? ` · ${c.second_quote}` : ''}</div>}
                {c.verifier_note && <div className="text-ink-3 mt-1">Second look: {c.verifier_note}</div>}
              </div>
            ))}
          </div>
        </div>
      )}
    </Section>
  )
}

// ── small shared bits ────────────────────────────────────────────────────────
function HealthCard({ label, state, detail }: { label: string; state: string; detail?: string }) {
  const good = state === 'active' || state === 'ok'
  return (
    <div className="rounded-lg border border-line bg-paper-2/30 px-3 py-2.5 flex items-center gap-2.5">
      <span className={`w-2 h-2 rounded-full ${good ? 'bg-[#6fbf73]' : 'bg-[#c46a6a]'}`} />
      <span className="flex-1 min-w-0">
        <span className="block text-caption text-ink-2 truncate">{label}</span>
        {detail && <span className="block text-micro text-ink-3 truncate" title={detail}>{detail}</span>}
      </span>
      <span className="text-micro text-ink-3">{state}</span>
    </div>
  )
}

function AuditRow({ e, expandable }: { e: AuditEntry; expandable?: boolean }) {
  const [open, setOpen] = useState(false)
  const color = e.level === 'error' ? 'text-[#e6a8a8]' : e.level === 'warn' ? 'text-accent' : 'text-ink-3'
  const row = (
    <>
      <span className="text-ink-3 w-[150px] shrink-0">{new Date((e.ts || 0) * 1000).toLocaleString()}</span>
      <span className={`w-[170px] shrink-0 truncate ${color}`}>{e.action}</span>
      <span className="text-ink-2 w-[150px] shrink-0 truncate">{e.actor}</span>
      <span className="text-ink-3 flex-1 truncate">{e.target} {e.detail ? `· ${e.detail}` : ''}</span>
    </>
  )
  if (!expandable) return <div className="flex items-center gap-3 px-3 py-2 text-micro">{row}</div>
  return (
    <div data-testid="log-row">
      <button onClick={() => setOpen(!open)} aria-expanded={open} className="w-full text-left flex items-center gap-3 px-3 py-2 text-micro hover:bg-surface/40 focus-quiet">{row}</button>
      {open && (
        <dl data-testid="log-detail" className="px-4 pb-3 grid grid-cols-[90px_1fr] gap-x-3 gap-y-1 text-micro">
          <dt className="text-ink-3">Time</dt><dd className="text-ink-2">{new Date((e.ts || 0) * 1000).toISOString()}</dd>
          <dt className="text-ink-3">Level</dt><dd className="text-ink-2">{e.level}</dd>
          <dt className="text-ink-3">Action</dt><dd className="text-ink-2">{e.action}</dd>
          <dt className="text-ink-3">Actor</dt><dd className="text-ink-2 break-all">{e.actor}</dd>
          <dt className="text-ink-3">Target</dt><dd className="text-ink-2 break-all">{e.target || '(none)'}</dd>
          <dt className="text-ink-3">Detail</dt><dd className="text-ink-2 break-all whitespace-pre-wrap">{e.detail || '(none)'}</dd>
          <dt className="text-ink-3">Entry</dt><dd className="text-ink-3 break-all">{e.id}</dd>
        </dl>
      )}
    </div>
  )
}

function Quiet({ children, onClick, testid }: { children: React.ReactNode; onClick: () => void; testid?: string }) {
  return (
    <button onClick={onClick} data-testid={testid} className="h-10 px-3 rounded-md border border-line text-caption text-ink-2 hover:text-ink hover:border-line-strong transition-colors focus-quiet">
      {children}
    </button>
  )
}

function Sel(props: { label: string; value: string; onChange: (v: string) => void; options: [string, string][]; testid?: string; allowEmpty?: boolean }) {
  return (
    <label className="flex flex-col gap-1.5">
      <span className="label-caps">{props.label}</span>
      <select value={props.value} onChange={(e) => props.onChange(e.target.value)} data-testid={props.testid}
        className="h-10 pl-3 pr-9 rounded-md bg-paper border border-line text-[0.85rem] text-ink outline-none focus-quiet max-w-[190px] select-field">
        {props.allowEmpty !== false && <option value="">All</option>}
        {props.options.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
      </select>
    </label>
  )
}

function Empty({ children }: { children: React.ReactNode }) {
  return <div className="text-caption text-ink-3 px-1">{children}</div>
}

function Inp(props: { label: string; value: string; onChange: (v: string) => void; type?: string; placeholder?: string; testid?: string }) {
  return (
    <label className="flex flex-col gap-1.5">
      <span className="label-caps">{props.label}</span>
      <input type={props.type ?? 'text'} value={props.value} placeholder={props.placeholder} data-testid={props.testid}
        onChange={(e) => props.onChange(e.target.value)}
        className="h-10 px-3 rounded-md bg-paper border border-line text-[0.9rem] text-ink placeholder:text-ink-3 outline-none focus:border-ink min-w-[220px]" />
    </label>
  )
}

function Btn({ children, onClick, disabled, testid }: { children: React.ReactNode; onClick: () => void; disabled?: boolean; testid?: string }) {
  return (
    <button onClick={onClick} disabled={disabled} data-testid={testid}
      className="h-10 px-5 rounded-md bg-ink text-paper text-micro uppercase tracking-wide2 hover:bg-white disabled:opacity-40 transition-all focus-quiet">
      {children}
    </button>
  )
}
