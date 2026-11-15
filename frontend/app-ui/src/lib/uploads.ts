// document upload logic with no React in it, so it can be tested on its own (tests/uploads.test.ts).
import type { Citation, UploadSheet } from '../types'

export const UPLOAD_EXTENSIONS = ['.pdf', '.dwg', '.dxf', '.png', '.jpg', '.jpeg', '.tif', '.tiff']
export const UPLOAD_ACCEPT = UPLOAD_EXTENSIONS.join(',')
export const UPLOAD_TYPES_LABEL = 'PDF, DXF, PNG, JPEG, or TIFF'
export const UPLOAD_STORED_UNREAD = 'DWG is stored, not read — convert to DXF or PDF first.'

export function isAllowedUpload(name: string): boolean {
  const lower = name.toLowerCase()
  return UPLOAD_EXTENSIONS.some((ext) => lower.endsWith(ext))
}

export function isStoredUnreadUpload(name: string): boolean {
  return name.toLowerCase().endsWith('.dwg')
}

// `capability` is declared only by an upload that creates its conversation: the server records it once as the
// conversation's capability. A server that predates this ignores the parameter.
export function uploadUrl(filename: string, conversationId?: string | null, capability?: string | null): string {
  const q = new URLSearchParams({ filename })
  if (conversationId) q.set('conversation_id', conversationId)
  else if (capability) q.set('capability', capability)
  return `/api/uploads?${q.toString()}`
}

export function formatBytes(n: number): string {
  if (n < 1024) return `${n} B`
  const units = ['KB', 'MB', 'GB']
  let v = n
  let i = -1
  do {
    v /= 1024
    i += 1
  } while (v >= 1024 && i < units.length - 1)
  return `${v >= 10 ? v.toFixed(0) : v.toFixed(1)} ${units[i]}`
}

const STAGE_LABELS: Record<string, string> = {
  queued: 'Waiting its turn',
  starting: 'Starting',
  extracting: 'Reading sheets',
  ocr: 'Reading scanned sheets',
  waiting_for_gpu: 'Waiting for the heavy model to finish before reading scans',
  reviewing: 'Checking the plan',
  marking: 'Marking up the plan',
  loading: 'Loading the model',
  admission: 'Waiting for model capacity',
  complete: 'Done',
}

export function stageLabel(stage?: string): string {
  return (stage && STAGE_LABELS[stage]) || 'Working'
}

export function sheetCountLabel(indexed: number, total?: number | null): string {
  if (!total) return indexed ? `${indexed} sheets readable so far` : 'Counting sheets'
  return `${indexed} of ${total} sheet${total === 1 ? '' : 's'} readable`
}

export function unreadSheets(sheets: UploadSheet[]): UploadSheet[] {
  return sheets.filter((s) => s.state !== 'indexed')
}

// Keep the uploaded document and the organization's records visibly apart.
export function groupCitations(citations: Citation[] | null | undefined): {
  session: Citation[]
  curated: Citation[]
  unknown: Citation[]
} {
  const all = citations ?? []
  return {
    session: all.filter((c) => c.scope === 'session'),
    curated: all.filter((c) => c.scope === 'curated'),
    unknown: all.filter((c) => c.scope !== 'session' && c.scope !== 'curated'),
  }
}

export function citationQualifier(c: Citation): string | undefined {
  const status = (c.status || '').toLowerCase()
  if (c.missing === true || status === 'missing') return 'source missing'
  if (c.expired === true || status === 'expired') return 'source expired'
  if (c.unverified === true || status === 'unverified') return 'unverified source'
  if (c.conflicting === true || status === 'conflicting') return 'conflicts with another source'
  if (c.outside_session === true || status === 'outside_session') return 'outside this session'
  return undefined
}

export function citationLabel(c: Citation): string {
  let base: string
  if (c.scope === 'session') {
    const sheet = c.sheet ? `sheet ${c.sheet}` : c.page ? `page ${c.page}` : ''
    const ocr = c.note?.includes('(OCR)') ? ' (read by OCR)' : ''
    base = [c.filename, sheet].filter(Boolean).join(', ') + ocr
  } else if (c.scope === 'curated') {
    base = c.filename || c.relpath || c.note || 'Organization record'
  } else {
    base = c.filename || c.relpath || c.note || 'Source not identified'
  }
  const qualifier = citationQualifier(c)
  return qualifier ? `${base} (${qualifier})` : base
}

// A saved thread replacing the screen must not wipe a send still in flight, or its error message.
export function mergeFresh<T extends { id: string; role: string; content: string; pending?: boolean }>(fresh: T[], current: T[]): T[] {
  const saved = new Set(fresh.filter((m) => m.role === 'user').map((m) => m.content))
  const inFlight = current.filter((m) => m.id.startsWith('tmp-') && !(m.role === 'user' && saved.has(m.content)))
  return [...fresh, ...inFlight]
}

export interface XhrLike {
  open(method: string, url: string): void
  setRequestHeader(name: string, value: string): void
  send(body: unknown): void
  abort(): void
  status: number
  responseText: string
  upload: { onprogress: ((e: { lengthComputable: boolean; loaded: number; total: number }) => void) | null }
  onload: (() => void) | null
  onerror: (() => void) | null
  onabort: (() => void) | null
}

export class UploadError extends Error {
  status: number
  constructor(status: number, message: string) {
    super(message)
    this.status = status
  }
}

// XMLHttpRequest, because fetch can't report upload progress. The browser streams the File from
// disk, so the file is never read into memory here.
export function sendUpload<T>(opts: {
  url: string
  file: Blob
  token: string | null
  onProgress: (fraction: number) => void
  makeXhr?: () => XhrLike
}): { promise: Promise<T>; abort: () => void } {
  const xhr = (opts.makeXhr ?? (() => new XMLHttpRequest() as unknown as XhrLike))()
  const promise = new Promise<T>((resolve, reject) => {
    xhr.open('POST', opts.url)
    xhr.setRequestHeader('Content-Type', 'application/octet-stream')
    if (opts.token) xhr.setRequestHeader('Authorization', `Bearer ${opts.token}`)
    xhr.upload.onprogress = (e) => {
      if (e.lengthComputable && e.total > 0) opts.onProgress(e.loaded / e.total)
    }
    xhr.onload = () => {
      if (xhr.status >= 200 && xhr.status < 300) {
        resolve(JSON.parse(xhr.responseText) as T)
        return
      }
      let detail = 'The upload failed. Please try again.'
      try {
        detail = JSON.parse(xhr.responseText).detail ?? detail
      } catch {
        /* keep the default */
      }
      reject(new UploadError(xhr.status, String(detail)))
    }
    xhr.onerror = () => reject(new UploadError(0, 'The connection dropped during the upload. Please try again.'))
    xhr.onabort = () => reject(new UploadError(0, 'Upload cancelled.'))
    xhr.send(opts.file)
  })
  return { promise, abort: () => xhr.abort() }
}

// --- chunked, resumable upload -------------------------------------------------------------------
// Large files go a chunk at a time, so a dropped connection costs at most the chunk it was carrying.
// The server decides what has been received. This side only ever asks and continues from there.

export const RESUMABLE_THRESHOLD = 256 * 1024 ** 2
export const DEFAULT_CHUNK_BYTES = 32 * 1024 ** 2
const MAX_ATTEMPTS = 10 // failures in a row, about 3 minutes of backoff, before asking the user to re-select the file
const BACKOFF_CAP_MS = 30_000
const STALL_MS = 120_000 // no bytes moving for this long means the connection is dead, whatever the socket says
const STATUS_STALL_MS = 30_000
const COMPLETE_STALL_MS = 15 * 60_000 // the server reads the whole file back before it answers
const RESUME_PREFIX = 'alis.upload.'

export function usesChunks(size: number): boolean {
  return size > RESUMABLE_THRESHOLD
}

export function backoffMs(failures: number, baseMs = 1000): number {
  return Math.min(BACKOFF_CAP_MS, baseMs * 2 ** (failures - 1))
}

export function transferLabel(fraction: number, reconnecting?: boolean): string {
  const percent = `${Math.round(fraction * 100)}%`
  return reconnecting ? `Reconnecting · ${percent}` : `Sending to the compute node · ${percent}`
}

export type ResumableFile = Pick<File, 'name' | 'size' | 'lastModified' | 'slice'>

// The conversation is part of the key: the same file picked in another conversation is a new upload.
export function resumeKey(file: Pick<File, 'name' | 'size' | 'lastModified'>, conversationId?: string | null): string {
  return `${RESUME_PREFIX}${conversationId ? `${conversationId}|` : ''}${file.name}|${file.size}|${file.lastModified}`
}

export interface ResumeStore {
  getItem(key: string): string | null
  setItem(key: string, value: string): void
  removeItem(key: string): void
}

// Storage can be missing or throw in a private window. Then the upload still works, it just can't
// be picked up again after a reload.
function browserStore(): ResumeStore | null {
  try {
    return globalThis.localStorage ?? null
  } catch {
    return null
  }
}
function recall(store: ResumeStore | null, key: string): string | null {
  try {
    return store?.getItem(key) ?? null
  } catch {
    return null
  }
}
function remember(store: ResumeStore | null, key: string, value: string) {
  try {
    store?.setItem(key, value)
  } catch {
    /* not resumable after a reload, nothing worse */
  }
}
function forget(store: ResumeStore | null, key: string) {
  try {
    store?.removeItem(key)
  } catch {
    /* an entry left behind just gets a 404 next time, and is replaced */
  }
}

export function forgetResumableUploads(store: ResumeStore | null = browserStore()) {
  try {
    const held = (store as Storage | null)
    const keys = held ? Array.from({ length: held.length }, (_, i) => held.key(i)) : []
    for (const key of keys) if (key?.startsWith(RESUME_PREFIX)) held?.removeItem(key)
  } catch {
    /* nothing to clear, or no storage to clear it from */
  }
}

const SHA256_K = new Uint32Array([
  0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
  0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
  0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
  0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
  0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
  0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
  0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
  0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2,
])

function sha256Block(h: Uint32Array, w: Uint32Array, view: DataView, at: number) {
  for (let i = 0; i < 16; i++) w[i] = view.getUint32(at + i * 4)
  for (let i = 16; i < 64; i++) {
    const a = w[i - 15]
    const b = w[i - 2]
    const s0 = ((a >>> 7) | (a << 25)) ^ ((a >>> 18) | (a << 14)) ^ (a >>> 3)
    const s1 = ((b >>> 17) | (b << 15)) ^ ((b >>> 19) | (b << 13)) ^ (b >>> 10)
    w[i] = (w[i - 16] + s0 + w[i - 7] + s1) | 0
  }
  let a = h[0], b = h[1], c = h[2], d = h[3], e = h[4], f = h[5], g = h[6], x = h[7]
  for (let i = 0; i < 64; i++) {
    const s1 = ((e >>> 6) | (e << 26)) ^ ((e >>> 11) | (e << 21)) ^ ((e >>> 25) | (e << 7))
    const t1 = (x + s1 + ((e & f) ^ (~e & g)) + SHA256_K[i] + w[i]) | 0
    const s0 = ((a >>> 2) | (a << 30)) ^ ((a >>> 13) | (a << 19)) ^ ((a >>> 22) | (a << 10))
    const t2 = (s0 + ((a & b) ^ (a & c) ^ (b & c))) | 0
    x = g; g = f; f = e; e = (d + t1) | 0; d = c; c = b; b = a; a = (t1 + t2) | 0
  }
  h[0] += a; h[1] += b; h[2] += c; h[3] += d; h[4] += e; h[5] += f; h[6] += g; h[7] += x
}

// crypto.subtle exists only on https or localhost, and the UI is usually reached over plain http on
// the LAN, so this has to work without it. It gives the page a turn every few megabytes.
export async function sha256HexPortable(data: ArrayBuffer): Promise<string> {
  const h = new Uint32Array([0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19])
  const w = new Uint32Array(64)
  const view = new DataView(data)
  const whole = data.byteLength - (data.byteLength % 64)
  for (let at = 0; at < whole; at += 64) {
    sha256Block(h, w, view, at)
    if (at % (4 * 1024 ** 2) === 0 && at > 0) await new Promise((r) => setTimeout(r))
  }
  const rest = data.byteLength - whole
  const tail = new Uint8Array(rest < 56 ? 64 : 128)
  tail.set(new Uint8Array(data, whole, rest))
  tail[rest] = 0x80
  const tailView = new DataView(tail.buffer)
  tailView.setUint32(tail.length - 8, Math.floor(data.byteLength / 2 ** 29))
  tailView.setUint32(tail.length - 4, (data.byteLength << 3) >>> 0)
  for (let at = 0; at < tail.length; at += 64) sha256Block(h, w, tailView, at)
  return Array.from(h, (v) => v.toString(16).padStart(8, '0')).join('')
}

export async function sha256Hex(data: ArrayBuffer): Promise<string> {
  const subtle = globalThis.crypto?.subtle
  if (!subtle) return sha256HexPortable(data)
  return Array.from(new Uint8Array(await subtle.digest('SHA-256', data)), (b) => b.toString(16).padStart(2, '0')).join('')
}

export interface ResumableInfo {
  upload_id: string
  total: number
  received: number
  chunk_size: number
}

// Everything that touches the network, so the logic below can run against a fake.
export interface ResumableTransport<T> {
  begin(filename: string, total: number): Promise<ResumableInfo>
  status(uploadId: string): Promise<ResumableInfo>
  put(uploadId: string, offset: number, chunk: Blob, sha256: string, onProgress: (loaded: number) => void):
    { promise: Promise<ResumableInfo>; abort: () => void }
  complete(uploadId: string): Promise<T>
  discard(uploadId: string): Promise<unknown>
}

const inFlight = new Set<string>() // the same file selected twice in one page would only fight itself

export function sendResumable<T>(opts: {
  conversationId?: string | null
  file: ResumableFile
  transport: ResumableTransport<T>
  onProgress: (fraction: number) => void
  onReconnecting?: (reconnecting: boolean) => void
  store?: ResumeStore | null
  hash?: (data: ArrayBuffer) => Promise<string>
  sleep?: (ms: number) => Promise<unknown>
  maxAttempts?: number
  backoffBaseMs?: number
}): { promise: Promise<T>; abort: () => void } {
  const { file, transport } = opts
  const store = opts.store === undefined ? browserStore() : opts.store
  const key = resumeKey(file, opts.conversationId)
  const hash = opts.hash ?? sha256Hex
  const sleep = opts.sleep ?? ((ms: number) => new Promise((r) => setTimeout(r, ms)))
  const maxAttempts = opts.maxAttempts ?? MAX_ATTEMPTS
  const cancelled = () => new UploadError(0, 'Upload cancelled.')
  let aborted = false
  let abortChunk = () => {}
  let wake = () => {}
  let failures = 0

  const pause = (ms: number) => new Promise<unknown>((resolve) => {
    wake = () => resolve(undefined)
    void sleep(ms).then(resolve)
  })

  // A step that failed for a reason that can pass is tried again, waiting longer each time. Any
  // success resets the count, so a long transfer over a poor link can survive many drops.
  async function retrying<R>(step: () => Promise<R>, canRetry: (status: number) => boolean): Promise<R> {
    for (;;) {
      if (aborted) throw cancelled()
      try {
        const result = await step()
        if (failures) opts.onReconnecting?.(false)
        failures = 0
        return result
      } catch (e) {
        if (aborted) throw cancelled()
        if (!(e instanceof UploadError) || !canRetry(e.status)) throw e
        failures += 1
        if (failures >= maxAttempts) {
          opts.onReconnecting?.(false)
          throw new UploadError(0, 'The connection kept dropping. Select the same file again to continue from where it stopped.')
        }
        opts.onReconnecting?.(true)
        await pause(backoffMs(failures, opts.backoffBaseMs))
      }
    }
  }
  const passing = (status: number) => status === 0 || status === 408 || status === 429 || (status >= 500 && status !== 507)
  // 409: our idea of the offset was wrong, so ask again. 422: this chunk arrived damaged, so send it again.
  const passingForChunk = (status: number) => passing(status) || status === 409 || status === 422

  async function run(): Promise<T> {
    let uploadId = recall(store, key)
    try {
      let info: ResumableInfo | null = null
      if (uploadId) {
        const stored = uploadId
        try {
          info = await retrying(() => transport.status(stored), passing)
        } catch (e) {
          // Swept, discarded, or someone else's: start over.
          if (!(e instanceof UploadError) || e.status !== 404) throw e
        }
        if (!info || info.total !== file.size) {
          forget(store, key)
          uploadId = null
          info = null
        }
      }
      if (!info) {
        info = await retrying(() => transport.begin(file.name, file.size), passing)
        uploadId = info.upload_id
        remember(store, key, uploadId)
      }
      const id = info.upload_id
      const chunkBytes = info.chunk_size || DEFAULT_CHUNK_BYTES
      let received = info.received
      let unsure = false // after a failure, only the server knows how far the last chunk got
      const report = (at: number) => opts.onProgress(Math.min(1, at / file.size))
      report(received)
      while (received < file.size) {
        await retrying(async () => {
          if (unsure) {
            received = (await transport.status(id)).received
            report(received)
            unsure = false
            if (received >= file.size) return
          }
          const chunk = file.slice(received, Math.min(received + chunkBytes, file.size))
          const sha256 = await hash(await chunk.arrayBuffer()) // only this chunk is ever in memory
          const put = transport.put(id, received, chunk, sha256, (loaded) => report(received + loaded))
          abortChunk = put.abort
          try {
            received = (await put.promise).received
          } catch (e) {
            unsure = true
            throw e
          } finally {
            abortChunk = () => {}
          }
          report(received)
        }, passingForChunk)
      }
      const ack = await retrying(() => transport.complete(id), passing)
      forget(store, key)
      return ack
    } catch (e) {
      if (aborted) {
        forget(store, key)
        if (uploadId) await transport.discard(uploadId).catch(() => {})
      } else if (e instanceof UploadError && [404, 413, 415, 422].includes(e.status)) {
        forget(store, key) // the server no longer has it, or has refused it for good
      }
      throw e
    }
  }

  let promise: Promise<T>
  if (inFlight.has(key)) {
    promise = Promise.reject(new UploadError(409, 'This file is already uploading.'))
  } else {
    inFlight.add(key)
    promise = run().finally(() => inFlight.delete(key))
  }
  return {
    promise,
    abort: () => {
      aborted = true
      abortChunk()
      wake()
    },
  }
}

function xhrRequest<T>(opts: {
  method: string
  url: string
  token: string | null
  body?: unknown
  headers?: Record<string, string>
  stallMs: number
  onProgress?: (loaded: number) => void
  makeXhr?: () => XhrLike
}): { promise: Promise<T>; abort: () => void } {
  const xhr = (opts.makeXhr ?? (() => new XMLHttpRequest() as unknown as XhrLike))()
  let stalled = false
  let timer: ReturnType<typeof setTimeout> | undefined
  const watch = () => {
    clearTimeout(timer)
    timer = setTimeout(() => {
      stalled = true
      xhr.abort()
    }, opts.stallMs)
  }
  const promise = new Promise<T>((resolve, reject) => {
    xhr.open(opts.method, opts.url)
    if (opts.token) xhr.setRequestHeader('Authorization', `Bearer ${opts.token}`)
    for (const [k, v] of Object.entries(opts.headers ?? {})) xhr.setRequestHeader(k, v)
    xhr.upload.onprogress = (e) => {
      watch()
      opts.onProgress?.(e.loaded)
    }
    xhr.onload = () => {
      clearTimeout(timer)
      if (xhr.status >= 200 && xhr.status < 300) {
        resolve(JSON.parse(xhr.responseText) as T)
        return
      }
      let detail = 'The upload failed. Please try again.'
      try {
        detail = JSON.parse(xhr.responseText).detail ?? detail
      } catch {
        /* keep the default */
      }
      reject(new UploadError(xhr.status, String(detail)))
    }
    xhr.onerror = () => {
      clearTimeout(timer)
      reject(new UploadError(0, 'The connection dropped during the upload.'))
    }
    xhr.onabort = () => {
      clearTimeout(timer)
      reject(new UploadError(0, stalled ? 'The connection stalled during the upload.' : 'Upload cancelled.'))
    }
    watch()
    xhr.send(opts.body ?? null)
  })
  return { promise, abort: () => xhr.abort() }
}

// The real transport: the BFF's /api/uploads/resumable routes, by XHR for upload progress. The
// browser streams each slice from disk.
export function xhrResumableTransport<T>(opts: {
  token: string | null
  conversationId?: string | null
  capability?: string | null // declared only when the upload creates its conversation
  makeXhr?: () => XhrLike
  stallMs?: number
}): ResumableTransport<T> {
  const base = '/api/uploads/resumable'
  const { token, makeXhr } = opts
  const call = <R>(method: string, url: string, stallMs: number, body?: unknown) => xhrRequest<R>({
    method, url, token, makeXhr, stallMs,
    body: body === undefined ? undefined : JSON.stringify(body),
    headers: body === undefined ? undefined : { 'Content-Type': 'application/json' },
  }).promise
  const path = (uploadId: string) => `${base}/${encodeURIComponent(uploadId)}`
  return {
    begin: (filename, total) => call('POST', base, STATUS_STALL_MS, {
      filename, total, conversation_id: opts.conversationId ?? null,
      ...(!opts.conversationId && opts.capability ? { capability: opts.capability } : {}),
    }),
    status: (uploadId) => call('GET', path(uploadId), STATUS_STALL_MS),
    put: (uploadId, offset, chunk, sha256, onProgress) => xhrRequest<ResumableInfo>({
      method: 'PUT', url: `${path(uploadId)}?offset=${offset}`, token, makeXhr, onProgress, body: chunk,
      stallMs: opts.stallMs ?? STALL_MS,
      headers: { 'Content-Type': 'application/octet-stream', 'X-Chunk-SHA256': sha256 },
    }),
    complete: (uploadId) => call('POST', `${path(uploadId)}/complete`, COMPLETE_STALL_MS),
    discard: (uploadId) => call('DELETE', path(uploadId), STATUS_STALL_MS),
  }
}
