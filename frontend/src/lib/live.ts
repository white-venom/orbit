import { useEffect, useSyncExternalStore } from 'react'
import { useQueryClient, type QueryClient, type QueryKey } from '@tanstack/react-query'

/**
 * Instant updates (docs/live-updates.md). The app shell opens ONE Server-Sent Events stream after sign-in,
 * GET /api/live/stream (same origin: the session cookie goes along). The server sends tiny "this changed" messages,
 * never data, already filtered for the user's rights and scope; each one marks the matching TanStack Query keys
 * stale, so the open pages refetch at once through the normal API.
 *
 * Normal polling stays exactly as it is. When the stream fails (server restart, proxy, 401, too many tabs), the pages
 * keep polling and the stream is tried again after 2 s, 4 s, ... up to 60 s. The header dot shows which one is on.
 * Automated browsers (navigator.webdriver, e.g. the Playwright suite) stay on polling: an open stream would never let
 * them see the network go idle. A test can turn it on with `window.__orbitLive = true` before the page loads.
 */

export const LIVE_URL = '/api/live/stream'
export const RETRY_MIN_MS = 2000
export const RETRY_MAX_MS = 60_000
/** Messages that arrive close together are applied together (a USB plug sends several). */
export const FLUSH_MS = 250

export type LiveMessage =
  | { t: 'device'; id: number; what: string[] }
  | { t: 'devices' | 'alerts' | 'placement' | 'sessions' | 'resync' | 'hello' }

export type LiveStatus = 'connecting' | 'live' | 'polling'

const SIMPLE = new Set(['devices', 'alerts', 'placement', 'sessions', 'resync', 'hello'])

/** One message from the stream, or null for anything that is not a known message. */
export function parseLiveMessage(data: string): LiveMessage | null {
  let m: unknown
  try {
    m = JSON.parse(data)
  } catch {
    return null
  }
  if (!m || typeof m !== 'object') return null
  const o = m as { t?: unknown; id?: unknown; what?: unknown }
  if (o.t === 'device') {
    if (typeof o.id !== 'number' || !Number.isInteger(o.id) || !Array.isArray(o.what)) return null
    return { t: 'device', id: o.id, what: o.what.filter((w): w is string => typeof w === 'string') }
  }
  if (typeof o.t === 'string' && SIMPLE.has(o.t)) return { t: o.t } as LiveMessage
  return null
}

const SESSIONS: QueryKey[] = [['rdp-sessions'], ['rdp-servers'], ['overview']]

/** The query keys a message makes stale (prefix match), or 'all' for a resync. */
export function keysFor(msg: LiveMessage): QueryKey[] | 'all' {
  switch (msg.t) {
    case 'resync':
      return 'all'
    case 'hello':
      return []
    case 'alerts':
      return [['alerts'], ['alerts-summary']]
    case 'placement':
      return [['placement']]
    case 'sessions':
      return SESSIONS
    case 'devices':
      return [['devices'], ['device'], ['overview'], ['tree'], ['pending'], ['device-events']]
    case 'device': {
      const id = msg.id
      const keys: QueryKey[] = [['device', id]]
      for (const w of msg.what) {
        if (w === 'status') keys.push(['devices'], ['overview'], ['tree'], ['pending'])
        else if (w === 'events' || w === 'usb') keys.push(['device-events', id])
        else if (w === 'sessions') keys.push(...SESSIONS)
        else if (w === 'idle') keys.push(['devices'], ['device-activity', id])
        else if (w === 'logons') keys.push(['logons'])
      }
      return keys
    }
  }
}

// ---- status (the header dot) ---------------------------------------------------------------------------------

let status: LiveStatus = 'polling'
const listeners = new Set<() => void>()

function setStatus(s: LiveStatus) {
  if (status === s) return
  status = s
  for (const l of listeners) l()
}

export function getLiveStatus(): LiveStatus {
  return status
}

export function subscribeLiveStatus(l: () => void): () => void {
  listeners.add(l)
  return () => {
    listeners.delete(l)
  }
}

export function useLiveStatus(): LiveStatus {
  return useSyncExternalStore(subscribeLiveStatus, getLiveStatus, getLiveStatus)
}

// ---- the connection --------------------------------------------------------------------------------------------

type EventSourceCtor = new (url: string) => EventSource

function liveAllowed(): boolean {
  if (typeof window === 'undefined') return false
  if ((window as unknown as { __orbitLive?: unknown }).__orbitLive === true) return true
  return !(typeof navigator !== 'undefined' && navigator.webdriver)
}

/** Opens the stream and keeps it open until the returned stop function is called. */
export function startLive(qc: QueryClient, opts: { url?: string; EventSourceImpl?: EventSourceCtor } = {}): () => void {
  const ES: EventSourceCtor | undefined =
    opts.EventSourceImpl ?? (typeof EventSource === 'undefined' || !liveAllowed() ? undefined : EventSource)
  if (!ES) {
    setStatus('polling')
    return () => {}
  }
  const base = opts.url ?? LIVE_URL
  let es: EventSource | null = null
  let stopped = false
  let retryMs = RETRY_MIN_MS
  let retryTimer: ReturnType<typeof setTimeout> | null = null
  let flushTimer: ReturnType<typeof setTimeout> | null = null
  let lastId: string | null = null
  let all = false
  const pending = new Map<string, QueryKey>()

  const flush = () => {
    flushTimer = null
    if (all) {
      all = false
      pending.clear()
      void qc.invalidateQueries()
      return
    }
    for (const key of pending.values()) void qc.invalidateQueries({ queryKey: key })
    pending.clear()
  }

  const queue = (msg: LiveMessage) => {
    const keys = keysFor(msg)
    if (keys === 'all') all = true
    else for (const k of keys) pending.set(JSON.stringify(k), k)
    if (flushTimer === null && (all || pending.size > 0)) flushTimer = setTimeout(flush, FLUSH_MS)
  }

  const connect = () => {
    retryTimer = null
    if (stopped) return
    setStatus('connecting')
    // ?last=: the server answers "resync" when messages were sent while this tab was not connected.
    const src = new ES(lastId ? `${base}?last=${encodeURIComponent(lastId)}` : base)
    es = src
    src.onopen = () => {
      if (es === src) setStatus('live')
    }
    src.onmessage = (ev: MessageEvent) => {
      if (es !== src) return
      if (ev.lastEventId) lastId = ev.lastEventId
      retryMs = RETRY_MIN_MS
      setStatus('live')
      const msg = typeof ev.data === 'string' ? parseLiveMessage(ev.data) : null
      if (msg) queue(msg)
    }
    src.onerror = () => {
      if (es !== src) return
      // Our own back-off (a browser retries an HTTP error never, a network error every few seconds forever).
      src.close()
      es = null
      setStatus('polling')
      retryTimer = setTimeout(connect, retryMs)
      retryMs = Math.min(retryMs * 2, RETRY_MAX_MS)
    }
  }

  connect()
  return () => {
    stopped = true
    if (retryTimer !== null) clearTimeout(retryTimer)
    if (flushTimer !== null) clearTimeout(flushTimer)
    retryTimer = flushTimer = null
    es?.close()
    es = null
    setStatus('polling')
  }
}

/** The app shell's hook: the stream is open while a signed-in page is shown. */
export function useLiveUpdates(): void {
  const qc = useQueryClient()
  useEffect(() => startLive(qc), [qc])
}

/** Tests only. */
export function resetLiveStatus() {
  setStatus('polling')
}
