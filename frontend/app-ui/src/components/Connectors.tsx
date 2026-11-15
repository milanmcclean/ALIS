// Personal connectors: this user's own workstation MCP records. Types only appear after
// they are offered on this system. Config is a URL and labels, never a secret. Saving a
// record does not open a live session — the compute path for that is not in this UI.
import { useCallback, useEffect, useRef, useState } from 'react'
import { api } from '../api/client'
import {
  configForSave, connectorStateLabel, isAllowedConnectorUrl, normalizeConnectors,
  type ConnectorView, type PublicConnectorConfig,
} from '../lib/connectors'
import { sessionAwareError } from '../lib/request'
import { useUi } from '../state/ui'
import type { ConnectorType } from '../types'
import { AiProviders } from './AiProviders'
import { Modal } from './Modal'
import { PlugIcon } from './icons'

function blankForm(type = '') {
  return { type, name: '', url: '', workstation: '', scopes: '' }
}

function configLine(cfg: PublicConnectorConfig): string {
  return [cfg.workstation, cfg.url || 'no address', cfg.scopes?.join(', ')].filter(Boolean).join(' · ')
}

export function ConnectorsModal() {
  const { connectorsOpen, closeConnectors } = useUi()
  const box = useRef<HTMLDivElement>(null)

  useEffect(() => {
    function onKey(e: KeyboardEvent) {
      if (e.key === 'Escape') {
        closeConnectors()
        return
      }
      if (e.key !== 'Tab' || !box.current) return
      const nodes = [...box.current.querySelectorAll<HTMLElement>('button, [href], input, textarea, select, [tabindex]:not([tabindex="-1"])')]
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
    if (connectorsOpen) window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [connectorsOpen, closeConnectors])

  useEffect(() => {
    if (!connectorsOpen) return
    const id = window.requestAnimationFrame(() => {
      box.current?.querySelector<HTMLElement>('input, select, textarea, button')?.focus()
    })
    return () => window.cancelAnimationFrame(id)
  }, [connectorsOpen])

  if (!connectorsOpen) return null

  return (
    <Modal boxRef={box} testid="connectors-modal" label="Connectors" maxW="max-w-[640px]" closeLabel="Close connectors" onClose={closeConnectors}>
      <ConnectorsPanel />
    </Modal>
  )
}

function ConnectorsPanel() {
  const [connectors, setConnectors] = useState<ConnectorView[]>([])
  const [types, setTypes] = useState<ConnectorType[]>([])
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [removing, setRemoving] = useState<string | null>(null)
  const [form, setForm] = useState(blankForm())
  // Whether this deployment allows external AI providers (null until the provider section has loaded).
  const [providersEnabled, setProvidersEnabled] = useState<boolean | null>(null)

  const load = useCallback(async () => {
    try {
      const r = await api.connectors()
      setConnectors(normalizeConnectors(r.connectors))
      setTypes(r.types)
      setForm((f) => ({ ...f, type: f.type || r.types[0]?.id || '' }))
      setError(null)
    } catch (e) {
      setError(sessionAwareError(e, 'The connectors could not be loaded.'))
    }
  }, [])
  useEffect(() => { load() }, [load])

  async function add() {
    const type = form.type.trim()
    const name = form.name.trim()
    const url = form.url.trim()
    if (!type || !name || !url || busy) return
    if (!isAllowedConnectorUrl(url)) {
      setError('Use an http or https address for the workstation server.')
      return
    }
    setBusy(true)
    setError(null)
    try {
      await api.addConnector({
        type,
        name,
        config: configForSave({ url, workstation: form.workstation, scopes: form.scopes }),
      })
      setForm(blankForm(types[0]?.id || ''))
      await load()
    } catch (e) {
      setError(sessionAwareError(e, 'That connector could not be saved.'))
    } finally {
      setBusy(false)
    }
  }

  async function remove(id: string) {
    if (removing !== id) { setRemoving(id); return }
    setBusy(true)
    setError(null)
    try {
      await api.deleteConnector(id)
      setRemoving(null)
      await load()
    } catch (e) {
      setError(sessionAwareError(e, 'That connector could not be removed.'))
    } finally {
      setBusy(false)
    }
  }

  const canAdd = Boolean(types.length && form.type && form.name.trim() && form.url.trim() && !busy)
  const selectedType = types.find((t) => t.id === form.type)

  return (
    <div data-testid="connectors-panel" className="relative rounded-xl border border-line bg-paper overflow-y-auto max-h-[80vh] modal-scroll">
      <div className="p-7">
        <div className="flex items-center gap-3 border-b border-line pb-4 pr-8">
          <span className="text-ink-3"><PlugIcon size={20} /></span>
          <div>
            <div className="label-caps">Connectors</div>
            <p className="text-caption text-ink-3 mt-1">Your own records of workstation MCP servers. Nobody else sees them.</p>
          </div>
        </div>

        <div className="mt-5 rounded-lg border border-line bg-paper-2/40 px-4 py-3 text-caption text-ink-2 leading-relaxed">
          A connector records where a server is. Saving one does not sign in or open a live session from
          here, and tokens and passwords are never stored in these fields.
        </div>

        {error && <p role="alert" className="mt-4 text-caption text-[#e6a8a8]">{error}</p>}

        <section className="mt-6">
          <div className="label-caps mb-2">Yours ({connectors.length})</div>
          {connectors.length === 0 ? (
            <p className="text-caption text-ink-3">None yet.</p>
          ) : (
            <div className="rounded-lg border border-line divide-y divide-line-soft" data-testid="connector-list">
              {connectors.map((c) => {
                const type = types.find((t) => t.id === c.type_id)
                return (
                  <div key={c.id} data-testid={`connector-${c.id}`} className="px-3 py-3 flex flex-col gap-1.5">
                    <div className="flex items-baseline gap-3">
                      <span className="text-[0.92rem] text-ink truncate">{c.name}</span>
                      <span className="text-caption text-ink-3 truncate">{type?.label || c.type_id}</span>
                      <span className="flex-1" />
                      <span data-testid="connector-state" className="text-micro text-ink-3 shrink-0">
                        {connectorStateLabel(c)}
                      </span>
                    </div>
                    <div className="text-caption text-ink-3 truncate" data-testid="connector-detail">
                      {c.readable ? configLine(c.config) : (c.status_detail || 'This record is stored, but it cannot be read.')}
                    </div>
                    {!c.enabled && (
                      <p className="text-caption text-ink-3">
                        Disabled on this system{c.disabled_by ? ` (${c.disabled_by})` : ''}. Whoever looks after it has to turn it back on.
                      </p>
                    )}
                    <div>
                      <button
                        onClick={() => remove(c.id)}
                        disabled={busy}
                        data-testid={`connector-remove-${c.id}`}
                        className="text-micro text-ink-3 hover:text-ink focus-quiet disabled:opacity-40"
                      >
                        {removing === c.id ? 'Confirm remove' : 'Remove'}
                      </button>
                    </div>
                  </div>
                )
              })}
            </div>
          )}
        </section>

        <section className="mt-6">
          <div className="label-caps mb-2">Add a connector</div>
          {types.length === 0 ? (
            <p data-testid="connectors-none-offered" className="text-caption text-ink-2">
              No connector types are offered here yet. Whoever looks after this system has to turn them on.
            </p>
          ) : (
            <form
              data-testid="connector-form"
              onSubmit={(e) => { e.preventDefault(); add() }}
              className="flex flex-col gap-3"
            >
              <label className="flex flex-col gap-1.5">
                <span className="label-caps">Type</span>
                <select
                  value={form.type}
                  onChange={(e) => setForm({ ...form, type: e.target.value })}
                  data-testid="connector-type"
                  className="h-10 pl-3 pr-9 rounded-md bg-paper-2 border border-line text-[0.9rem] text-ink outline-none focus-quiet select-field"
                >
                  {types.map((t) => (
                    <option key={t.id} value={t.id}>{t.label}</option>
                  ))}
                </select>
                {selectedType?.description && (
                  <span className="text-caption text-ink-3">{selectedType.description}</span>
                )}
              </label>
              <Field label="Name" value={form.name} testid="connector-name"
                onChange={(v) => setForm({ ...form, name: v })} />
              <Field label="Workstation server" value={form.url} testid="connector-url"
                placeholder="http://desk:9000" onChange={(v) => setForm({ ...form, url: v })} />
              <Field label="Workstation name (optional)" value={form.workstation} testid="connector-workstation"
                onChange={(v) => setForm({ ...form, workstation: v })} />
              <Field label="Scopes (optional)" value={form.scopes} testid="connector-scopes"
                placeholder="read, markup" onChange={(v) => setForm({ ...form, scopes: v })}
                hint="Labels you keep with this record. They are not enforced yet." />
              <button
                type="submit"
                disabled={!canAdd}
                data-testid="connector-save"
                className="h-10 px-5 rounded-md bg-ink text-paper text-micro uppercase tracking-wide2
                           hover:bg-white disabled:opacity-40 transition-all focus-quiet self-start"
              >
                {busy ? 'Saving…' : 'Save connector'}
              </button>
            </form>
          )}
        </section>

        <AiProviders onEnabled={setProvidersEnabled} />

        <SecretsSection canAdd={providersEnabled === true} />
      </div>
    </div>
  )
}

const SECRET_NAME = /^[A-Za-z0-9._:-]{1,80}$/

// What a stored secret is for, from the name the server files it under. One encrypted store holds
// three kinds: the key of a linked AI provider, connector settings carried over when connector
// records were moved to encrypted storage, and anything saved from the form below.
function secretKind(name: string): string {
  if (name.startsWith('aiprovider:')) return 'AI provider key'
  if (name.startsWith('connector-legacy:')) return 'Earlier connector settings'
  if (name.startsWith('connector:')) return 'Connector secret'
  return 'Saved by you'
}

// Listing and removal are always available. Adding is offered only while external AI providers are
// enabled: a secret typed in here is read by nothing in this release, so with providers off the form
// would only invite storing values that have no use.
function SecretsSection({ canAdd }: { canAdd: boolean }) {
  const [secrets, setSecrets] = useState<Array<{ name: string; created_at: number; updated_at: number }>>([])
  const [name, setName] = useState('')
  const [value, setValue] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [removing, setRemoving] = useState<string | null>(null)

  const load = useCallback(async () => {
    try {
      const r = await api.secrets()
      setSecrets(r.secrets)
      setError(null)
    } catch (e) {
      setError(sessionAwareError(e, 'Stored secrets could not be loaded.'))
    }
  }, [])
  useEffect(() => { load() }, [load])

  async function save() {
    const n = name.trim()
    if (!SECRET_NAME.test(n) || !value || busy) {
      if (!SECRET_NAME.test(n)) setError('Use letters, numbers, dots, underscores, colons, or dashes for the name.')
      return
    }
    setBusy(true)
    setError(null)
    try {
      const r = await api.putSecret(n, value)
      setSecrets(r.secrets)
      setName('')
      setValue('')
    } catch (e) {
      setError(sessionAwareError(e, 'That secret could not be saved.'))
    } finally {
      setBusy(false)
    }
  }

  async function remove(secretName: string) {
    if (removing !== secretName) { setRemoving(secretName); return }
    setBusy(true)
    setError(null)
    try {
      const r = await api.deleteSecret(secretName)
      setSecrets(r.secrets)
      setRemoving(null)
    } catch (e) {
      setError(sessionAwareError(e, 'That secret could not be removed.'))
    } finally {
      setBusy(false)
    }
  }

  return (
    <section className="mt-6" data-testid="secrets-section">
      <div className="label-caps mb-2">Stored secrets ({secrets.length})</div>
      <p className="text-caption text-ink-3 mb-3">
        Encrypted values kept for your account: keys for linked AI providers, connector settings carried over
        from an earlier version, and anything saved from this window. Only names are shown; a value cannot be
        read back. Nothing is removed unless you remove it.
      </p>
      {error && <p role="alert" className="mb-3 text-caption text-[#e6a8a8]">{error}</p>}
      {secrets.length === 0 ? (
        <p className="text-caption text-ink-3">None stored.</p>
      ) : (
        <ul className="rounded-lg border border-line divide-y divide-line-soft" data-testid="secret-list">
          {secrets.map((s) => (
            <li key={s.name} data-testid={`secret-${s.name}`} className="px-3 py-2.5 flex items-center gap-3">
              <span className="text-[0.92rem] text-ink truncate flex-1">{s.name}</span>
              <span data-testid="secret-kind" className="text-micro text-ink-3 shrink-0">{secretKind(s.name)}</span>
              <button
                type="button"
                onClick={() => remove(s.name)}
                disabled={busy}
                data-testid={`secret-remove-${s.name}`}
                className="text-micro text-ink-3 hover:text-ink focus-quiet disabled:opacity-40"
              >
                {removing === s.name ? 'Confirm remove' : 'Remove'}
              </button>
            </li>
          ))}
        </ul>
      )}
      {!canAdd ? (
        <p data-testid="secrets-add-off" className="mt-4 text-caption text-ink-3">
          New secrets can’t be added while external AI providers are turned off: nothing in this release
          would use one.
        </p>
      ) : (
      <form
        data-testid="secret-form"
        onSubmit={(e) => { e.preventDefault(); save() }}
        className="mt-4 flex flex-col gap-3"
      >
        <Field label="Name" value={name} testid="secret-name" placeholder="Name this secret" onChange={setName} />
        <label className="flex flex-col gap-1.5">
          <span className="label-caps">Value</span>
          <input
            type="password"
            autoComplete="new-password"
            value={value}
            onChange={(e) => setValue(e.target.value)}
            data-testid="secret-value"
            className="h-10 px-3 rounded-md bg-paper-2 border border-line text-[0.9rem] text-ink placeholder:text-ink-3 outline-none focus:border-ink"
          />
          <span className="text-caption text-ink-3">
            It is stored encrypted and never shown again in this window. A secret saved here is only stored: it
            does not sign you in, and no connector uses it yet.
          </span>
        </label>
        <button
          type="submit"
          disabled={busy || !name.trim() || !value}
          data-testid="secret-save"
          className="h-10 px-5 rounded-md bg-ink text-paper text-micro uppercase tracking-wide2
                     hover:bg-white disabled:opacity-40 transition-all focus-quiet self-start"
        >
          {busy ? 'Saving…' : 'Save secret'}
        </button>
      </form>
      )}
    </section>
  )
}

function Field(props: {
  label: string
  value: string
  onChange: (v: string) => void
  testid: string
  placeholder?: string
  hint?: string
}) {
  return (
    <label className="flex flex-col gap-1.5">
      <span className="label-caps">{props.label}</span>
      <input
        value={props.value}
        onChange={(e) => props.onChange(e.target.value)}
        placeholder={props.placeholder}
        data-testid={props.testid}
        className="h-10 px-3 rounded-md bg-paper-2 border border-line text-[0.9rem] text-ink placeholder:text-ink-3 outline-none focus:border-ink"
      />
      {props.hint && <span className="text-caption text-ink-3">{props.hint}</span>}
    </label>
  )
}
