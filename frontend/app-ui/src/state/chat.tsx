// Chat/history state: modes, conversation list, the active thread, and the
// submit→poll→render job lifecycle against the BFF.
//
// What is on screen is one WORKSPACE: the neutral home, a capability's empty entry view, or one conversation.
// A conversation belongs to one capability for its whole life, so the capability shown is always the open
// conversation's own, and choosing a different capability opens that capability's fresh workspace instead of
// relabelling the conversation. Every move between workspaces goes through enterFresh / openConversation,
// which reset what must not carry over (draft, checklist choice, busy state) and record the place in the
// browser history, so refresh and back/forward land on the same workspace.
import {
  createContext, useCallback, useContext, useEffect, useMemo, useRef, useState,
  type ReactNode, type RefObject,
} from 'react'
import { api } from '../api/client'
import { useAuth } from './auth'
import {
  CURRENT_CONVERSATION_KEY, cleanedSearch, conversationCapability, conversationChecklistId, forgetWorkspace, isConversationId, parseRoute, rememberWorkspace,
  routeSearch,
  sameRoute, staysInConversation, workspaceRecord, type Route,
} from '../lib/workspace'
import { cancelFeedback, fetchJobResult, isCancelUnsupported, isStatusOutage, parseTaskProgress, pendingJobNote, publicFailureText } from '../lib/jobs'
import { errorStatus, requestErrorMessage, sessionAwareError } from '../lib/request'
import { mergeFresh, UploadError } from '../lib/uploads'
import type { ActiveUpload, ChecklistRun, Conversation, Message, Mode, PlanReviewRun, RefinementRun } from '../types'

interface ChatCtx {
  modes: Mode[]
  mode: Mode | null
  // names the capability of a workspace that has no conversation yet (a document dropped on the neutral home).
  // It never relabels an open conversation.
  setMode: (m: Mode) => void
  // pick a capability: opens that capability's own fresh workspace, unless the open conversation already
  // belongs to it. Nothing from another capability's conversation is carried over.
  selectMode: (m: Mode) => void
  conversations: Conversation[]
  currentId: string | null
  messages: Message[]
  busy: boolean
  draft: string
  setDraft: (v: string) => void
  composerRef: RefObject<HTMLTextAreaElement>
  focusComposer: () => void
  newConversation: () => void
  openConversation: (cid: string) => Promise<void>
  send: (instruction: string, files?: string[], modeId?: string, conversationId?: string, run?: ChecklistRun | RefinementRun | PlanReviewRun) => Promise<void>
  retryFailed: (assistant: Message) => Promise<void>
  cancelJob: (jobId: string) => Promise<void>
  modesError: string | null
  // the checklist chosen for this session, kept while an upload moves the view into the conversation
  checklistId: string | null
  setChecklistId: (id: string | null) => void
  // document uploads run beside the chat: a user can ask questions while sheets are still being read
  uploads: ActiveUpload[]
  // the uploads that belong to the workspace on screen
  workspaceUploads: ActiveUpload[]
  // resolves when the file is spooled on the compute node; firstSheet resolves when any of it is searchable
  startUpload: (file: File) => Promise<{ conversationId: string; firstSheet: Promise<boolean> } | null>
  dismissUpload: (key: string) => void
  // Recents actions (per-user, persisted)
  starConversation: (cid: string, starred: boolean) => Promise<void>
  renameConversation: (cid: string, title: string) => Promise<void>
  deleteConversation: (cid: string) => Promise<void>
  clearConversations: () => Promise<void>
}

const Ctx = createContext<ChatCtx | null>(null)

const POLL_MS = 1200
const POLL_SLOW_AFTER = 90 // about two minutes at POLL_MS, then every POLL_SLOW_MS
const POLL_SLOW_MS = 3000
const POLL_FOR_MS = 45 * 60 * 1000 // a plan review of a large set can take this long
const UPLOAD_POLL_MS = 1500
const UPLOAD_POLL_FAILURES = 80 // about 2 minutes of failed polls: a redeploy shouldn't look like a failure
const TERMINAL = ['completed', 'needs_review', 'failed']
const CURRENT_KEY = CURRENT_CONVERSATION_KEY

function sleep(ms: number): Promise<void> {
  return new Promise((r) => setTimeout(r, ms))
}

function rememberedConversation(): string | null {
  // Held to the same shape as an id from the address: what is stored goes into a request path.
  try { const id = sessionStorage.getItem(CURRENT_KEY); return isConversationId(id) ? id : null } catch { return null }
}

function rememberConversation(cid: string | null) {
  try {
    if (cid) sessionStorage.setItem(CURRENT_KEY, cid)
    else sessionStorage.removeItem(CURRENT_KEY)
  } catch { /* private window */ }
}

function showRoute(route: Route, how: 'push' | 'replace' | 'none') {
  if (how === 'none' || typeof window === 'undefined') return
  try {
    if (sameRoute(parseRoute(window.location.search), route)) return
    const url = window.location.pathname + routeSearch(route, window.location.search)
    if (how === 'push') window.history.pushState(null, '', url)
    else window.history.replaceState(null, '', url)
  } catch { /* history unavailable (sandboxed frame): the workspace still changes on screen */ }
}

// An address naming something that is not a workspace (a malformed conversation id, an unknown capability) has
// that part taken out, and is then read as the plain address it has become.
function dropUnknownRoute() {
  if (typeof window === 'undefined') return
  try {
    const cleaned = cleanedSearch(window.location.search)
    if (cleaned !== null) window.history.replaceState(null, '', window.location.pathname + cleaned + window.location.hash)
  } catch { /* history unavailable */ }
}

export function ChatProvider({ children }: { children: ReactNode }) {
  const username = useAuth().user?.username
  const [modes, setModes] = useState<Mode[]>([])
  // The capability of the workspace on screen, by id. The mode shown is derived from it, so a conversation
  // restored before the mode list has loaded still resolves, and an unknown id shows the neutral header
  // rather than a stale one.
  const [capabilityId, setCapabilityState] = useState<string | null>(null)
  const capabilityRef = useRef<string | null>(null)
  const setCapability = useCallback((id: string | null) => {
    capabilityRef.current = id
    setCapabilityState(id)
  }, [])
  const mode = useMemo(() => modes.find((m) => m.id === capabilityId) ?? null, [modes, capabilityId])
  // Counts every move to a different workspace. Work that outlives the render it started in (an upload, a
  // send) compares it before touching the screen, so a result never lands on a workspace the user has left.
  const workspace = useRef(0)
  const [workspaceKey, setWorkspaceKey] = useState(0)
  // each conversation's capability, as last seen, for work that finishes after the user has moved on
  const capabilities = useRef(new Map<string, string | null>())
  const [conversations, setConversations] = useState<Conversation[]>([])
  const [currentId, setCurrentId] = useState<string | null>(null)
  const [messages, setMessages] = useState<Message[]>([])
  const [busy, setBusy] = useState(false)
  const [draft, setDraft] = useState('')
  const [uploads, setUploads] = useState<ActiveUpload[]>([])
  const [checklistId, setChecklistState] = useState<string | null>(null)
  const checklistRef = useRef<string | null>(null)
  const [modesError, setModesError] = useState<string | null>(null)
  // the newest conversation id, for async work that outlives the render it started in
  const currentRef = useRef<string | null>(null)
  currentRef.current = currentId
  const watching = useRef(new Set<string>())
  const watchingJobs = useRef(new Set<string>())
  const inflight = useRef(new Map<string, { conversationId: string; userMsg: Message; pending: Message }>())
  const sendingConvs = useRef(new Set<string>())
  const mounted = useRef(true)
  const abandoned = useRef(new Set<string>())
  const stopSending = useRef(new Map<string, () => void>())
  const composerRef = useRef<HTMLTextAreaElement>(null)
  const openGeneration = useRef(0)
  const setChecklistId = useCallback((id: string | null) => {
    checklistRef.current = id
    setChecklistState(id)
    // the choice belongs to the conversation it was made in
    if (currentRef.current) rememberWorkspace(username, currentRef.current, { checklistId: id })
  }, [username])
  // The workspace on screen is now this conversation (it was just created here, or was opened).
  const adopt = useCallback((cid: string, how: 'push' | 'replace' | 'none') => {
    currentRef.current = cid
    capabilities.current.set(cid, capabilityRef.current)
    rememberConversation(cid)
    setCurrentId(cid)
    showRoute({ kind: 'conversation', id: cid }, how)
  }, [])
  useEffect(() => {
    mounted.current = true
    return () => { mounted.current = false }
  }, [])
  const focusComposer = useCallback(() => {
    // next frame so a freshly-mounted/visible composer is focusable
    requestAnimationFrame(() => composerRef.current?.focus())
  }, [])

  const refreshConversations = useCallback(async () => {
    const r = await api.conversations()
    setConversations(r.conversations)
  }, [])

  useEffect(() => {
    // Load modes but DON'T pre-select one — the landing is mode-neutral (a
    // capability is only set when the user explicitly picks one in the sidebar).
    api.modes().then((r) => {
      setModes(r.modes)
      setModesError(null)
    }).catch(() => {
      setModes([])
      setModesError('Capabilities could not be loaded from the compute node.')
    })
    refreshConversations().catch(() => {})
  }, [refreshConversations])

  const patchUpload = useCallback((key: string, patch: Partial<ActiveUpload>) => {
    setUploads((all) => all.map((u) => (u.key === key ? { ...u, ...patch } : u)))
  }, [])

  // Dismissing a card that's still sending cancels the transfer.
  const dismissUpload = useCallback((key: string) => {
    stopSending.current.get(key)?.()
    setUploads((all) => all.filter((u) => u.key !== key))
  }, [])

  // Follow an upload's job until it finishes, publishing each sheet as it's read.
  const watchUpload = useCallback(
    async (key: string, jobId: string, conversationId: string, onFirstSheet: (ready: boolean) => void) => {
      if (watching.current.has(jobId)) return
      watching.current.add(jobId)
      let failures = 0
      let status = 'queued'
      try {
        for (;;) {
          if (abandoned.current.has(conversationId) || !mounted.current) return
          try {
            const s = await api.jobStatus(jobId)
            failures = 0
            status = s.status
            patchUpload(key, { progress: s.progress })
            if ((s.progress?.sheets_indexed ?? 0) > 0) onFirstSheet(true)  // a sheet is actually readable now
            if (TERMINAL.includes(s.status)) break
          } catch {
            failures += 1
            if (failures >= UPLOAD_POLL_FAILURES) {
              patchUpload(key, { phase: 'failed', error: 'Lost touch with the compute node. Reopen this conversation to check on it.' })
              return
            }
          }
          await sleep(UPLOAD_POLL_MS)
        }
        let result
        try {
          result = await fetchJobResult((id) => api.jobResult(id), jobId, sleep)
        } catch (e) {
          patchUpload(key, { phase: 'failed', error: requestErrorMessage(e, 'Lost touch with the compute node. Reopen this conversation to check on it.') })
          return
        }
        if (status === 'failed' || result.status === 'failed') {
          patchUpload(key, {
            phase: 'failed',
            error: publicFailureText(result) || 'The document could not be processed.',
          })
        } else {
          patchUpload(key, { phase: 'done' })
        }
        if (currentRef.current === conversationId) {
          const fresh = await api.conversation(conversationId)
          if (currentRef.current === conversationId) setMessages((now) => mergeFresh(fresh.messages, now))
        }
        await refreshConversations()
      } finally {
        // Release any composer waiting on the first sheet so it never hangs. Pass ready=false: this fires on
        // every terminal exit (incl. failure/abandon/lost-touch). If a sheet HAD indexed, onFirstSheet(true) was
        // already called and the promise resolved true (resolve is once-only), so a real upload still reports
        // ready; only an upload that never produced a readable sheet resolves false, and the composer then does
        // not send the question grounded on a document that failed to index.
        onFirstSheet(false)
        watching.current.delete(jobId)
      }
    },
    [patchUpload, dismissUpload, refreshConversations],
  )

  const startUpload = useCallback(
    async (file: File) => {
      const key = `up-${Date.now()}-${file.name}`
      const startedIn = currentRef.current
      const startedWorkspace = workspace.current
      const startedCapability = capabilityRef.current
      setUploads((all) => [...all, { key, filename: file.name, size: file.size, phase: 'sending', fraction: 0, startedIn, workspace: startedWorkspace }])
      try {
        const sending = api.uploadDocument(file, startedIn, (fraction) => patchUpload(key, { fraction }),
          (reconnecting) => patchUpload(key, { reconnecting }), startedIn ? null : startedCapability)
        stopSending.current.set(key, sending.abort)
        const ack = await sending.promise
        stopSending.current.delete(key)
        patchUpload(key, { phase: 'processing', fraction: 1, reconnecting: false, jobId: ack.job_id, conversationId: ack.conversation_id, uploadId: ack.upload_id })
        if (!startedIn) {
          // The upload created this conversation. The server stores every such conversation as Document
          // Extraction, so the capability it was really started in is remembered here.
          capabilities.current.set(ack.conversation_id, startedCapability)
          if (startedCapability) rememberWorkspace(username, ack.conversation_id, { capability: startedCapability, checklistId: checklistRef.current })
        }
        // Don't pull the user back if they moved to another workspace while it was sending. Two empty
        // workspaces both have no conversation id, so the workspace counter is what tells them apart.
        if (workspace.current === startedWorkspace && currentRef.current === startedIn) {
          adopt(ack.conversation_id, 'replace')
          const fresh = await api.conversation(ack.conversation_id)
          if (currentRef.current === ack.conversation_id) setMessages((now) => mergeFresh(fresh.messages, now))
        }
        await refreshConversations()
        let release: (ready: boolean) => void = () => {}
        const firstSheet = new Promise<boolean>((r) => { release = r })
        void watchUpload(key, ack.job_id, ack.conversation_id, release)
        return { conversationId: ack.conversation_id, firstSheet }
      } catch (e) {
        stopSending.current.delete(key)
        patchUpload(key, { phase: 'failed', reconnecting: false, error: e instanceof UploadError ? e.message : 'The upload failed. Please try again.' })
        return null
      }
    },
    [patchUpload, refreshConversations, watchUpload, adopt, username],
  )

  // Move to an empty workspace: a capability's entry view, or the neutral home (null). The conversation that
  // was open is untouched and stays in Recents; only the screen moves. Nothing is carried across.
  const enterFresh = useCallback((capability: string | null, how: 'push' | 'replace' | 'none') => {
    workspace.current += 1
    setWorkspaceKey(workspace.current)
    openGeneration.current += 1 // a conversation still loading must not land on this workspace
    rememberConversation(null)
    currentRef.current = null
    setCurrentId(null)
    setMessages([])
    setDraft('')
    setBusy(false)
    checklistRef.current = null
    setChecklistState(null)
    setCapability(capability)
    showRoute(capability ? { kind: 'capability', id: capability } : { kind: 'home' }, how)
  }, [setCapability])

  const newConversation = useCallback(() => enterFresh(null, 'push'), [enterFresh])

  const selectMode = useCallback((m: Mode) => {
    // the open conversation already belongs to this capability, or its empty workspace is already showing
    if (staysInConversation(currentRef.current, capabilityRef.current, m.id)) return
    if (!currentRef.current && capabilityRef.current === m.id) return
    enterFresh(m.id, 'push')
  }, [enterFresh])

  const setMode = useCallback((m: Mode) => {
    if (currentRef.current) return // a conversation keeps the capability it was created in
    setCapability(m.id)
    showRoute({ kind: 'capability', id: m.id }, 'replace')
  }, [setCapability])

  const patchPending = useCallback((jobId: string, patch: Partial<Message>) => {
    setMessages((mm) => mm.map((x) => (x.meta?.job_id === jobId && x.pending ? { ...x, ...patch } : x)))
    const rec = inflight.current.get(jobId)
    if (rec) rec.pending = { ...rec.pending, ...patch }
  }, [])

  const watchJob = useCallback(
    async (jobId: string, conversationId: string, placeholder: { userMsg: Message; pending: Message }) => {
      if (watchingJobs.current.has(jobId)) return
      watchingJobs.current.add(jobId)
      inflight.current.set(jobId, { conversationId, ...placeholder })
      try {
        const until = Date.now() + POLL_FOR_MS
        let status = 'queued'
        let pollFailures = 0
        for (let i = 0; Date.now() < until; i++) {
          if (abandoned.current.has(conversationId) || !mounted.current) return
          try {
            const s = await api.jobStatus(jobId)
            pollFailures = 0
            status = s.status
            const cancelRequested = s.cancel_requested === true
            patchPending(jobId, {
              status: s.status,
              note: pendingJobNote(s),
              cancelRequested,
              task: parseTaskProgress(s.progress) ?? undefined,
            })
            if (TERMINAL.includes(s.status)) break
          } catch (e) {
            if (errorStatus(e) === 401) return
            if (isStatusOutage(e)) {
              patchPending(jobId, {
                note: 'The compute node is unavailable. Waiting to reconnect. This job is not finished.',
              })
            } else {
              pollFailures += 1
              if (pollFailures >= 8) {
                patchPending(jobId, {
                  note: 'Lost touch with the compute node. Reopen this conversation to check on it.',
                })
                return
              }
            }
          }
          await sleep(i < POLL_SLOW_AFTER ? POLL_MS : POLL_SLOW_MS)
        }
        if (abandoned.current.has(conversationId) || !mounted.current) return
        if (!TERMINAL.includes(status)) {
          patchPending(jobId, {
            note: 'This is still running on the compute node. Reopen this conversation to check on it.',
          })
          return
        }
        await fetchJobResult((id) => api.jobResult(id), jobId, sleep)
        inflight.current.delete(jobId)
        if (!mounted.current || abandoned.current.has(conversationId)) return
        const fresh = await api.conversation(conversationId)
        if (currentRef.current === conversationId) {
          setMessages((now) => mergeFresh(
            fresh.messages,
            now.filter((x) => x.id !== placeholder.pending.id && x.id !== placeholder.userMsg.id),
          ))
          setBusy(false)
        }
        await refreshConversations()
      } catch (e) {
        if (errorStatus(e) === 401) return
        if (abandoned.current.has(conversationId)) return
        const content = sessionAwareError(e, requestErrorMessage(e))
        patchPending(jobId, { pending: false, status: 'failed', content })
        if (currentRef.current === conversationId) setBusy(false)
      } finally {
        watchingJobs.current.delete(jobId)
        sendingConvs.current.delete(conversationId)
        sendingConvs.current.delete('new')
        // Release the composer lock on EVERY exit from the watcher — including the give-up returns above (8
        // consecutive poll failures, or the poll window elapsing with a non-terminal status). Those paths used
        // to skip setBusy(false), leaving `busy` stuck true and the composer permanently disabled for this
        // conversation until the user navigated away or reloaded. Guarded by currentRef so a background
        // conversation's watcher never re-enables the composer the user is now typing in elsewhere.
        if (currentRef.current === conversationId) setBusy(false)
      }
    },
    [patchPending, refreshConversations],
  )

  const openAt = useCallback(async (cid: string, how: 'push' | 'replace' | 'none') => {
    const gen = ++openGeneration.current
    const r = await api.conversation(cid)
    const extras: Message[] = []
    for (const rec of inflight.current.values()) {
      if (rec.conversationId === cid) extras.push(rec.userMsg, rec.pending)
    }
    for (const job of r.active_jobs ?? []) {
      if (watchingJobs.current.has(job.job_id) || inflight.current.has(job.job_id)) continue
      const pending: Message = {
        id: `tmp-a-${job.job_id}`,
        conversation_id: cid,
        role: 'assistant',
        content: '',
        meta: { job_id: job.job_id },
        created_at: Date.now() / 1000,
        pending: true,
        status: 'queued',
      }
      extras.push(pending)
      void watchJob(job.job_id, cid, { userMsg: pending, pending })
    }
    // pick back up any upload still being read, e.g. after a page reload
    for (const u of r.active_uploads ?? []) {
      if (watching.current.has(u.job_id)) continue
      const key = `up-${u.job_id}`
      setUploads((all) => [
        ...all.filter((x) => x.jobId !== u.job_id), // replaces a card that had lost touch
        { key, filename: u.filename, size: u.size, phase: 'processing', fraction: 1, jobId: u.job_id, conversationId: cid, uploadId: u.upload_id },
      ])
      void watchUpload(key, u.job_id, cid, () => {})
    }
    if (gen !== openGeneration.current) return
    const leaving = currentRef.current !== cid
    if (leaving) {
      workspace.current += 1
      setWorkspaceKey(workspace.current)
      setDraft('') // text typed in another workspace is not this conversation's
    }
    // The conversation comes back as itself: its own capability and its own checklist, never the ones that
    // happened to be on screen.
    const record = workspaceRecord(username, cid)
    setCapability(conversationCapability(r.conversation.mode, r.messages, record?.capability, r.conversation.capability))
    const checklist = conversationChecklistId(r.messages) ?? record?.checklistId ?? null
    checklistRef.current = checklist
    setChecklistState(checklist)
    adopt(cid, how)
    setMessages(mergeFresh(r.messages, extras))
    setBusy(extras.some((m) => m.pending) || (r.active_jobs ?? []).length > 0)
  }, [watchJob, watchUpload, adopt, setCapability, username])

  const openConversation = useCallback((cid: string) => openAt(cid, 'push'), [openAt])

  // A conversation that no longer exists (deleted elsewhere, or another account's link) falls back to the
  // home. Any other failure leaves the address alone, so a reload tries again.
  const openOrHome = useCallback((cid: string, how: 'replace' | 'none') => {
    void openAt(cid, how).catch((e) => { if (errorStatus(e) === 404) enterFresh(null, 'replace') })
  }, [openAt, enterFresh])

  // On load, return to the workspace the address names; failing that, the conversation this tab last showed.
  const restoredThread = useRef(false)
  useEffect(() => {
    if (restoredThread.current) return
    restoredThread.current = true
    dropUnknownRoute()
    const route = parseRoute(window.location.search)
    const cid = route.kind === 'conversation' ? route.id : route.kind === 'home' ? rememberedConversation() : null
    if (cid) openOrHome(cid, 'replace')
    else if (route.kind === 'capability') enterFresh(route.id, 'replace')
  }, [openOrHome, enterFresh])

  // Back and forward move between workspaces.
  useEffect(() => {
    function onPop() {
      dropUnknownRoute()
      const route = parseRoute(window.location.search)
      const here: Route = currentRef.current
        ? { kind: 'conversation', id: currentRef.current }
        : capabilityRef.current ? { kind: 'capability', id: capabilityRef.current } : { kind: 'home' }
      if (sameRoute(route, here)) return // an in-page anchor, not a move
      if (route.kind === 'conversation') openOrHome(route.id, 'none')
      else enterFresh(route.kind === 'capability' ? route.id : null, 'none')
    }
    window.addEventListener('popstate', onPop)
    return () => window.removeEventListener('popstate', onPop)
  }, [openOrHome, enterFresh])

  const send = useCallback(
    async (instruction: string, files?: string[], modeId?: string, conversationId?: string, run?: ChecklistRun | RefinementRun | PlanReviewRun) => {
      const target = conversationId ?? currentRef.current // null: this send creates the conversation
      const threadKey = target ?? 'new'
      if (sendingConvs.current.has(threadKey)) return
      // A send aimed at a conversation that is no longer on screen (a question queued behind an upload, sent
      // after the user moved on) runs as that conversation's own capability, and stays off this screen.
      const onScreen = target === currentRef.current
      const capability = onScreen ? capabilityRef.current : (capabilities.current.get(target as string) ?? null)
      // Mode resolution. Inside a conversation the job runs as that conversation's capability, whatever was
      // asked for (a retry of an older turn carries that turn's mode): the conversation's capability does not
      // change, and the server refuses a job of any other. With no conversation yet an explicit mode wins
      // (a capability's own run control); else the workspace's capability; else neutral → general assist.
      const m =
        (target && capability ? modes.find((x) => x.id === capability) : null) ??
        (modeId ? modes.find((x) => x.id === modeId) : null) ??
        modes.find((x) => x.id === capability) ??
        modes.find((x) => x.id === 'general_assist') ??
        modes[0]
      if (!m) return
      sendingConvs.current.add(threadKey)
      if (!onScreen) {
        try {
          const { job_id, conversation_id } = await api.submitJob(m.id, instruction, target ?? undefined, files, run)
          const at = Date.now() / 1000
          // placeholders for when that conversation is reopened while the job still runs
          const asked: Message = { id: `tmp-u-${at}`, conversation_id, role: 'user', content: instruction, meta: { mode: m.id }, created_at: at }
          const waiting: Message = { id: `tmp-a-${at}`, conversation_id, role: 'assistant', content: '', meta: { job_id }, created_at: at + 0.001, pending: true, status: 'queued' }
          sendingConvs.current.delete(threadKey)
          await refreshConversations()
          await watchJob(job_id, conversation_id, { userMsg: asked, pending: waiting })
        } catch {
          sendingConvs.current.delete(threadKey)
          await refreshConversations().catch(() => {}) // the refusal is saved in that conversation by the server
        }
        return
      }
      const startedWorkspace = workspace.current
      setBusy(true)
      // optimistic user message + a pending assistant placeholder
      const now = Date.now() / 1000
      const userMsg: Message = {
        id: `tmp-u-${now}`, conversation_id: currentId ?? 'new', role: 'user',
        content: instruction, meta: { mode: m.id }, created_at: now,
      }
      const pending: Message = {
        id: `tmp-a-${now}`, conversation_id: currentId ?? 'new', role: 'assistant',
        content: '', meta: {}, created_at: now + 0.001, pending: true, status: 'queued',
      }
      setMessages((mm) => [...mm, userMsg, pending])

      try {
        const startedIn = currentRef.current
        const { job_id, conversation_id } = await api.submitJob(m.id, instruction, conversationId ?? startedIn ?? undefined, files, run)
        const stamped = { ...pending, meta: { ...pending.meta, job_id } }
        const stillHere = workspace.current === startedWorkspace && currentRef.current === startedIn
        if (stillHere) setMessages((mm) => mm.map((x) => (x.id === pending.id ? stamped : x)))
        sendingConvs.current.delete(threadKey)
        sendingConvs.current.add(conversation_id)
        if (!startedIn) capabilities.current.set(conversation_id, capability)
        // Two empty workspaces both have no conversation id, so the workspace counter is what tells them apart:
        // an answer to a question asked in one capability must not open inside another.
        if (stillHere) adopt(conversation_id, 'replace')
        await refreshConversations()
        await watchJob(job_id, conversation_id, { userMsg, pending: stamped })
      } catch (e) {
        // A refusal is the server's answer, not an outage, and it says why in its own words.
        // 503 "shared model capacity is busy" is an admission refusal, not a down orchestrator.
        sendingConvs.current.delete(threadKey)
        if (errorStatus(e) === 401) {
          if (workspace.current === startedWorkspace) setBusy(false)
          return
        }
        const content = sessionAwareError(e, requestErrorMessage(e))
        if (workspace.current === startedWorkspace) {
          setMessages((mm) => mm.map((x) => (x.id === pending.id ? { ...x, pending: false, status: 'failed', content } : x)))
          setBusy(false)
        }
        await refreshConversations()
      }
    },
    [modes, currentId, watchJob, refreshConversations, adopt],
  )

  const retryFailed = useCallback(async (assistant: Message) => {
    const idx = messages.findIndex((m) => m.id === assistant.id)
    let userMsg: Message | undefined
    for (let i = idx - 1; i >= 0; i--) {
      if (messages[i].role === 'user') {
        userMsg = messages[i]
        break
      }
    }
    const instruction = userMsg?.content.trim()
    if (!instruction) return
    const modeId = typeof userMsg?.meta?.mode === 'string' ? userMsg.meta.mode : undefined
    await send(instruction, undefined, modeId, assistant.conversation_id || currentId || undefined)
  }, [messages, send, currentId])

  const cancelJob = useCallback(async (jobId: string) => {
    try {
      const ack = await api.cancelJob(jobId)
      patchPending(jobId, {
        note: cancelFeedback(ack),
        cancelRequested: ack.state === 'requested',
      })
    } catch (e) {
      const note = isCancelUnsupported(e)
        ? 'This job cannot be cancelled from here.'
        : requestErrorMessage(e, 'Cancellation was not confirmed.')
      patchPending(jobId, { note, cancelUnsupported: isCancelUnsupported(e) })
    }
  }, [patchPending])

  // --- Recents actions (persist per-user, then refresh the list) -----------
  const starConversation = useCallback(async (cid: string, starred: boolean) => {
    await api.patchConversation(cid, { starred })
    await refreshConversations()
  }, [refreshConversations])

  const renameConversation = useCallback(async (cid: string, title: string) => {
    await api.patchConversation(cid, { title })
    await refreshConversations()
  }, [refreshConversations])

  const dropConversationLocally = useCallback((cid: string | '*') => {
    forgetWorkspace(username, cid)
    if (cid === '*') {
      abandoned.current = new Set([...abandoned.current, ...conversations.map((c) => c.id)])
      inflight.current.clear()
      watchingJobs.current.clear()
      watching.current.clear()
      sendingConvs.current.clear()
      setUploads([])
    } else {
      abandoned.current.add(cid)
      for (const [jobId, rec] of inflight.current) {
        if (rec.conversationId === cid) inflight.current.delete(jobId)
      }
      sendingConvs.current.delete(cid)
      setUploads((all) => all.filter((u) => u.conversationId !== cid && u.startedIn !== cid))
    }
  }, [conversations, username])

  const deleteConversation = useCallback(async (cid: string) => {
    dropConversationLocally(cid)
    await api.deleteConversation(cid)
    if (currentRef.current === cid) enterFresh(null, 'replace')
    await refreshConversations()
  }, [dropConversationLocally, refreshConversations, enterFresh])

  const clearConversations = useCallback(async () => {
    dropConversationLocally('*')
    await api.clearConversations()
    enterFresh(null, 'replace')
    await refreshConversations()
  }, [dropConversationLocally, refreshConversations, enterFresh])

  // An upload belongs to its conversation; one still sending has none yet and belongs to the workspace it
  // was started in, so it never shows up inside another capability's empty workspace.
  const workspaceUploads = useMemo(
    () => uploads.filter((u) => (u.conversationId ? u.conversationId === currentId : u.workspace === workspaceKey)),
    [uploads, currentId, workspaceKey],
  )

  return (
    <Ctx.Provider
      value={{
        modes, mode, setMode, selectMode, conversations, currentId, messages, busy,
        draft, setDraft, composerRef, focusComposer, modesError,
        newConversation, openConversation, send, retryFailed, cancelJob, checklistId, setChecklistId, uploads, workspaceUploads, startUpload, dismissUpload,
        starConversation, renameConversation, deleteConversation, clearConversations,
      }}
    >
      {children}
    </Ctx.Provider>
  )
}

export function useChat() {
  const c = useContext(Ctx)
  if (!c) throw new Error('useChat must be used within ChatProvider')
  return c
}
