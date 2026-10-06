/**
 * App-wide "Orbit is being updated" state. The API wrapper (lib/api.ts) reports every request that reached no
 * working backend (502/503/504, or a network failure); the UpdatingOverlay shows when the failure persists.
 * A single failed request must not flash the overlay: it counts only after 2 failures in a row, or one failure that
 * is still not followed by a success after ~2 s.
 */

export const UPDATING_GRACE_MS = 2000
export const HEALTH_POLL_MS = 5000

type Listener = () => void

let updating = false
let failures = 0
let timer: ReturnType<typeof setTimeout> | null = null
const listeners = new Set<Listener>()

function emit() {
  for (const l of listeners) l()
}

function clearTimer() {
  if (timer !== null) {
    clearTimeout(timer)
    timer = null
  }
}

function setUpdating(v: boolean) {
  if (updating === v) return
  updating = v
  emit()
}

/** True for a response that means "the backend is down or restarting". */
export function isUpdatingResponse(status: number, body: unknown): boolean {
  if (status === 502 || status === 503 || status === 504) return true
  const b = body as { status?: unknown } | null
  return status === 503 && b?.status === 'updating'
}

/** A request failed because the backend is unreachable or restarting. */
export function reportBackendFailure() {
  failures += 1
  if (failures >= 2) {
    clearTimer()
    setUpdating(true)
    return
  }
  if (timer === null) {
    timer = setTimeout(() => {
      timer = null
      if (failures > 0) setUpdating(true)
    }, UPDATING_GRACE_MS)
  }
}

/** A request got an answer from the backend (any status that is not 502/503/504). */
export function reportBackendOk() {
  if (updating) return // only the overlay's health check hides it (it also refreshes the data)
  failures = 0
  clearTimer()
}

/** The overlay found the backend healthy again. */
export function clearUpdating() {
  failures = 0
  clearTimer()
  setUpdating(false)
}

export function isUpdating(): boolean {
  return updating
}

export function subscribeUpdating(l: Listener): () => void {
  listeners.add(l)
  return () => {
    listeners.delete(l)
  }
}

/** Tests only. */
export function resetUpdating() {
  failures = 0
  clearTimer()
  updating = false
  emit()
}

// ---- health -----------------------------------------------------------------------------------------------

export type HealthResult = { ok: boolean; version: string | null }

/** One /api/health check, without the API wrapper (so it never reports failures itself). */
export async function checkHealth(): Promise<HealthResult> {
  try {
    const res = await fetch('/api/health', { cache: 'no-store', credentials: 'same-origin' })
    if (res.status !== 200) return { ok: false, version: null }
    let version: string | null = null
    try {
      const data = (await res.json()) as { version?: unknown }
      if (typeof data.version === 'string') version = data.version
    } catch {
      /* no JSON: still healthy */
    }
    return { ok: true, version }
  } catch {
    return { ok: false, version: null }
  }
}
