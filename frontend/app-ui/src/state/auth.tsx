// Auth state — login/logout against our own BFF, token persisted in localStorage.
import { createContext, useContext, useEffect, useState, type ReactNode } from 'react'
import { api, getToken, setToken, TOKEN_KEY } from '../api/client'
import { forgetResumableUploads } from '../lib/uploads'
import type { User } from '../types'

interface AuthCtx {
  user: User | null
  ready: boolean
  // true only for the first paint right after a fresh sign-in (not on session
  // resume) — lets the shell play its completion animation once.
  justLoggedIn: boolean
  login: (username: string, password: string) => Promise<void>
  register: (email: string, password: string, displayName?: string) => Promise<void>
  logout: () => void
  refresh: () => Promise<void>
}

const Ctx = createContext<AuthCtx | null>(null)

export function AuthProvider({ children }: { children: ReactNode }) {
  const [user, setUser] = useState<User | null>(null)
  const [ready, setReady] = useState(false)
  const [justLoggedIn, setJustLoggedIn] = useState(false)

  useEffect(() => {
    // resume a stored session if the token is still valid
    if (!getToken()) {
      setReady(true)
      return
    }
    api
      .me()
      .then((r) => setUser(r.user))
      .catch(() => setToken(null))
      .finally(() => setReady(true))
  }, [])

  useEffect(() => {
    function ended() {
      setToken(null)
      setJustLoggedIn(false)
      setUser(null)
    }
    function onStorage(e: StorageEvent) {
      if (e.key !== TOKEN_KEY) return
      if (!e.newValue) {
        ended()
        return
      }
      api.me().then((r) => setUser(r.user)).catch(() => ended())
    }
    window.addEventListener('alis:session-ended', ended)
    window.addEventListener('storage', onStorage)
    return () => {
      window.removeEventListener('alis:session-ended', ended)
      window.removeEventListener('storage', onStorage)
    }
  }, [])

  async function login(username: string, password: string) {
    const r = await api.login(username, password)
    setToken(r.token)
    setJustLoggedIn(true) // arm the one-time shell entrance animation
    setUser(r.user)
  }

  async function register(email: string, password: string, displayName?: string) {
    // Roster-gated on the server; on success the user is logged straight in.
    const r = await api.register(email, password, displayName)
    setToken(r.token)
    setJustLoggedIn(true)
    setUser(r.user)
  }

  function logout() {
    api.logout().catch(() => {})
    setToken(null)
    forgetResumableUploads()   // what's left on a shared PC shouldn't name the last user's uploads
    setJustLoggedIn(false)
    setUser(null)
  }

  async function refresh() {
    const r = await api.me()
    setUser(r.user)
  }

  return (
    <Ctx.Provider value={{ user, ready, justLoggedIn, login, register, logout, refresh }}>{children}</Ctx.Provider>
  )
}

export function useAuth() {
  const c = useContext(Ctx)
  if (!c) throw new Error('useAuth must be used within AuthProvider')
  return c
}
