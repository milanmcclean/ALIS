// Some sign-ins name an extra module for the account. This fetches it with the session's token and hands it a
// place to render. It knows nothing about what the module does, and nothing is fetched unless one is named.
import { useEffect, useRef } from 'react'
import { getToken } from '../api/client'

export function ConsoleSlot({ url }: { url: string }) {
  const slot = useRef<HTMLDivElement>(null)
  useEffect(() => {
    let dispose: (() => void) | undefined
    let cancelled = false
    void (async () => {
      const res = await fetch(url, { headers: { Authorization: `Bearer ${getToken()}` } })
      if (!res.ok || cancelled || !slot.current) return
      const src = URL.createObjectURL(new Blob([await res.text()], { type: 'text/javascript' }))
      try {
        const module = await import(/* @vite-ignore */ src)
        if (!cancelled && slot.current) dispose = module.mount(slot.current, { token: getToken })
      } finally {
        URL.revokeObjectURL(src)
      }
    })().catch(() => undefined)
    return () => {
      cancelled = true
      dispose?.()
    }
  }, [url])
  return <div ref={slot} className="contents" />
}
