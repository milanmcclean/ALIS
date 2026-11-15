// Personal external AI providers. The supported method is a user-owned API key against an
// OpenAI-compatible endpoint. A consumer Claude / ChatGPT / Cursor subscription is NOT an API key and
// cannot be linked here; there is no OAuth "Connect Claude/ChatGPT/Cursor" flow, so this never shows a
// fake one. A request routed to a provider leaves the building; local inference stays the default.
import { useCallback, useEffect, useState } from 'react'
import { api } from '../api/client'
import { sessionAwareError } from '../lib/request'

type Provider = { id: string; name: string; base_url: string; kind: string; external: boolean }

// What each product actually supports, stated truthfully (no invented OAuth).
const GUIDANCE: Array<{ name: string; how: string }> = [
  { name: 'Anthropic (Claude)', how: 'Add an Anthropic API key from console.anthropic.com with its OpenAI-compatible base URL. A Claude.ai subscription is not an API key.' },
  { name: 'OpenAI (ChatGPT)', how: 'Add an OpenAI API key from platform.openai.com. A ChatGPT Plus subscription does not grant API access.' },
  { name: 'OpenAI-compatible', how: 'Any endpoint that speaks the OpenAI /v1 API: base URL plus a key.' },
  { name: 'Cursor', how: 'Not supported here. Cursor uses its own account, not an OpenAI-compatible API key; there is no supported linking method.' },
]

// `onEnabled` reports the deployment switch (null until known) to the dialog that hosts this section.
export function AiProviders({ onEnabled }: { onEnabled?: (enabled: boolean | null) => void } = {}) {
  const [providers, setProviders] = useState<Provider[]>([])
  // null = not yet loaded; the add-provider form is shown ONLY when the deployment opts external providers in
  // (BFF `enabled`), so a disabled deployment never presents a form whose submit the backend would reject.
  const [enabled, setEnabled] = useState<boolean | null>(null)
  const [disclosure, setDisclosure] = useState('')
  const [form, setForm] = useState({ name: '', base_url: '', api_key: '' })
  const [busy, setBusy] = useState(false)
  const [note, setNote] = useState<{ kind: 'ok' | 'err'; text: string } | null>(null)
  const [removing, setRemoving] = useState<string | null>(null)

  const load = useCallback(async () => {
    try {
      const r = await api.aiProviders()
      setProviders(r.providers || [])
      setEnabled(!!r.enabled)
      setDisclosure(r.disclosure || '')
    } catch (e) {
      setNote({ kind: 'err', text: sessionAwareError(e, 'Could not load providers.') })
    }
  }, [])
  useEffect(() => { load() }, [load])
  useEffect(() => { onEnabled?.(enabled) }, [enabled, onEnabled])

  async function add() {
    if (!form.name.trim() || !form.base_url.trim() || !form.api_key.trim()) return
    setBusy(true); setNote(null)
    try {
      const r = await api.addAiProvider({ name: form.name.trim(), base_url: form.base_url.trim(), api_key: form.api_key })
      const v = r.verification
      setNote({ kind: v.status === 'connected' ? 'ok' : 'err',
        text: v.status === 'connected' ? `Connected. ${v.models?.length ?? 0} model(s) available.` : `Saved, but not verified: ${v.error || 'unverified'}.` })
      setForm({ name: '', base_url: '', api_key: '' })
      await load()
    } catch (e) {
      setNote({ kind: 'err', text: sessionAwareError(e, 'Could not add the provider.') })
    } finally { setBusy(false) }
  }

  async function verify(id: string) {
    setBusy(true); setNote(null)
    try {
      const r = await api.verifyAiProvider(id)
      setNote({ kind: r.status === 'connected' ? 'ok' : 'err',
        text: r.status === 'connected' ? `Verified. ${r.models?.length ?? 0} model(s).` : `Not verified: ${r.error || 'unreachable'}.` })
    } catch (e) {
      setNote({ kind: 'err', text: sessionAwareError(e, 'Verify failed.') })
    } finally { setBusy(false) }
  }

  async function remove(id: string) {
    if (removing !== id) { setRemoving(id); return }
    setBusy(true)
    try { await api.removeAiProvider(id); setRemoving(null); await load() }
    catch (e) { setNote({ kind: 'err', text: sessionAwareError(e, 'Remove failed.') }) }
    finally { setBusy(false) }
  }

  return (
    <section className="mt-8" data-testid="ai-providers">
      <div className="label-caps mb-2">Personal AI providers</div>
      {/* Turned off: say so once, in one place. The external-service disclosure and the empty list only
          matter when a provider can be added, so they wait until then. */}
      {enabled === false ? (
        <p className="rounded-lg border border-line bg-paper-2/40 px-4 py-3 text-caption text-ink-2 leading-relaxed"
           data-testid="providers-disabled-note">
          External AI providers are turned off in this deployment's server configuration, so requests stay on
          local inference and none can be added here. The current state is shown to administrators in the Admin Console.
          {providers.length > 0 && ' The providers you linked earlier are kept below, unused, so you can disconnect them.'}
        </p>
      ) : (
        <div className="rounded-lg border border-line bg-paper-2/40 px-4 py-3 text-caption text-ink-2 leading-relaxed">
          {disclosure || 'These are external services. Selecting one routes that request outside the building; local inference stays the default.'}
        </div>
      )}

      {(enabled !== false || providers.length > 0) && (
      <div className="mt-4 rounded-lg border border-line divide-y divide-line-soft" data-testid="provider-list">
        {providers.length === 0 ? (
          <p className="px-3 py-3 text-caption text-ink-3">None linked. Add an API-key provider below.</p>
        ) : providers.map((p) => (
          <div key={p.id} data-testid={`provider-${p.id}`} className="px-3 py-3 flex items-center gap-3">
            <span className="flex-1 min-w-0">
              <span className="block text-[0.92rem] text-ink truncate">{p.name}</span>
              <span className="block text-caption text-ink-3 truncate">{p.base_url}</span>
            </span>
            <span className="text-micro text-ink-3 shrink-0 px-2 py-0.5 rounded-full border border-line">External</span>
            {enabled !== false && <button onClick={() => verify(p.id)} disabled={busy} className="text-micro text-ink-3 hover:text-ink focus-quiet disabled:opacity-40">Test</button>}
            <button onClick={() => remove(p.id)} disabled={busy} data-testid={`provider-remove-${p.id}`} className="text-micro text-ink-3 hover:text-ink focus-quiet disabled:opacity-40">{removing === p.id ? 'Confirm' : 'Disconnect'}</button>
          </div>
        ))}
      </div>
      )}

      {note && <p role="alert" className={`mt-3 text-caption ${note.kind === 'ok' ? 'text-ink-2' : 'text-[#e6a8a8]'}`}>{note.text}</p>}

      {enabled === true && (
      <form className="mt-4 flex flex-col gap-3" data-testid="provider-form" onSubmit={(e) => { e.preventDefault(); add() }}>
        <label className="flex flex-col gap-1.5"><span className="label-caps">Name</span>
          <input value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} data-testid="provider-name"
            placeholder="My Anthropic key" className="h-10 px-2 rounded-md bg-paper-2 border border-line text-[0.9rem] text-ink outline-none focus-quiet" /></label>
        <label className="flex flex-col gap-1.5"><span className="label-caps">OpenAI-compatible base URL</span>
          <input value={form.base_url} onChange={(e) => setForm({ ...form, base_url: e.target.value })} data-testid="provider-url"
            placeholder="https://api.anthropic.com/v1" className="h-10 px-2 rounded-md bg-paper-2 border border-line text-[0.9rem] text-ink outline-none focus-quiet" /></label>
        <label className="flex flex-col gap-1.5"><span className="label-caps">API key</span>
          <input value={form.api_key} onChange={(e) => setForm({ ...form, api_key: e.target.value })} data-testid="provider-key" type="password" autoComplete="off"
            placeholder="A provider API key — not a consumer login" className="h-10 px-2 rounded-md bg-paper-2 border border-line text-[0.9rem] text-ink outline-none focus-quiet" /></label>
        <button type="submit" disabled={busy || !form.name || !form.base_url || !form.api_key}
          className="self-start h-10 px-6 rounded-md bg-ink text-paper text-micro uppercase tracking-wide2 hover:bg-white disabled:opacity-40 focus-quiet">
          {busy ? 'Working…' : 'Add & verify'}</button>
      </form>
      )}

      <div className="mt-5 text-caption text-ink-3 leading-relaxed">
        <div className="label-caps mb-1 text-ink-3">Supported methods</div>
        <ul className="flex flex-col gap-1">
          {GUIDANCE.map((g) => <li key={g.name}><span className="text-ink-2">{g.name}:</span> {g.how}</li>)}
        </ul>
      </div>
    </section>
  )
}
