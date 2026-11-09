// Runs the real upload logic from src/lib/uploads.ts over real sockets, with fetch standing in for XHR
// and a JSON file for localStorage. Driven by orchestrator/scripts/test_resumable_upload.py.
// Usage: node tests/resumable_client.ts '<json options>'
import { openAsBlob, readFileSync, statSync, writeFileSync } from 'node:fs'
import { sendResumable, UploadError, type ResumableInfo, type ResumableTransport, type ResumeStore } from '../src/lib/uploads.ts'

const opts = JSON.parse(process.argv[2]) as {
  base: string; token: string; path: string; filename: string; session_id: string; store_path: string; sha256: string
  backoff_ms: number
}
const auth = { Authorization: `Bearer ${opts.token}` }
const stats = { began_at: -1, begun: false, reconnects: 0, puts: 0, failed_puts: 0, bytes_put: 0 }

async function call<T>(method: string, path: string, init: RequestInit = {}): Promise<T> {
  let res: Response
  try {
    res = await fetch(`${opts.base}${path}`, { method, ...init, headers: { ...auth, ...(init.headers ?? {}) } })
    if (res.ok) return (await res.json()) as T
  } catch (e) {
    if ((e as Error).name === 'AbortError') throw new UploadError(0, 'Upload cancelled.')
    throw new UploadError(0, `the connection dropped: ${String(e)}`)
  }
  let detail = res.statusText
  try {
    detail = (await res.json()).detail ?? detail
  } catch {
    /* keep the status text */
  }
  throw new UploadError(res.status, String(detail))
}

const transport: ResumableTransport<Record<string, unknown>> = {
  begin: async (filename, total) => {
    stats.begun = true
    return call('POST', '/uploads/resumable', {
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ session_id: opts.session_id, filename, total, sha256: opts.sha256 }),
    })
  },
  status: (id) => call('GET', `/uploads/resumable/${id}`),
  put: (id, offset, chunk, sha256) => {
    const stop = new AbortController()
    stats.puts += 1
    stats.bytes_put += chunk.size
    const promise = call<ResumableInfo>('PUT', `/uploads/resumable/${id}?offset=${offset}`, {
      body: chunk, signal: stop.signal,
      headers: { 'Content-Type': 'application/octet-stream', 'X-Chunk-SHA256': sha256 },
    }).catch((e) => {
      stats.failed_puts += 1
      throw e
    })
    return { promise, abort: () => stop.abort() }
  },
  complete: (id) => call('POST', `/uploads/resumable/${id}/complete`),
  discard: (id) => call('DELETE', `/uploads/resumable/${id}`),
}

function fileStore(path: string): ResumeStore {
  const load = (): Record<string, string> => {
    try {
      return JSON.parse(readFileSync(path, 'utf8'))
    } catch {
      return {}
    }
  }
  const save = (all: Record<string, string>) => writeFileSync(path, JSON.stringify(all))
  return {
    getItem: (k) => load()[k] ?? null,
    setItem: (k, v) => save({ ...load(), [k]: v }),
    removeItem: (k) => {
      const all = load()
      delete all[k]
      save(all)
    },
  }
}

const info = statSync(opts.path)
const blob = await openAsBlob(opts.path)
const file = Object.assign(blob, { name: opts.filename, lastModified: Math.floor(info.mtimeMs) })
const ack = await sendResumable({
  file, transport, store: fileStore(opts.store_path), backoffBaseMs: opts.backoff_ms,
  onProgress: (f) => { if (stats.began_at < 0) stats.began_at = Math.round(f * file.size) },
  onReconnecting: (r) => { if (r) stats.reconnects += 1 },
}).promise
console.log(JSON.stringify({ ack, stats }))
