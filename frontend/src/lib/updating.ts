/**
 * App-wide "Orbit is being updated" state, shown by the UpdatingOverlay. It turns on in two cases only:
 *  (a) a response is Caddy's maintenance answer: 503 with {"status": "updating"} (infra/caddy/Caddyfile, sent while
 *      the backend restarts during a deploy);
 *  (b) /api/health itself fails for DOWN_CONFIRM_MS (10 s) in a row, checked every CONFIRM_CHECK_MS.
 * Case (b) starts when a request could not reach the server (a network failure) or got a 502/504 that is not the
 * backend's own answer. Never: an aborted request (navigation, a cancelled download), the live stream dropping
 * (lib/live.ts reconnects on its own and never reports here), a single 502/504, or the backend's own error answers
 * (e.g. 503 "MeshCentral unavailable", 504 "PC did not answer", 502 "Zabbix error": the server answered, so it is up).
 *
 * The bug this replaces (12 Oct 2026): every 502/503/504 counted, also the backend's own answers, and one failure
 * not followed by a success within 2 s was enough. Opening Files on a PC that does not answer (504) or a remote link
 * while MeshCentral was down (503) put the whole dashboard behind "Orbit is being updated" without any deploy.
 */

export const HEALTH_POLL_MS = 5000
/** How long /api/health must keep failing before the overlay shows (case b). */
export const DOWN_CONFIRM_MS = 10_000
/** How often /api/health is asked while a failure is being confirmed. */
export const CONFIRM_CHECK_MS = 2500

type Listener = () => void

let updating = false
let confirm: { since: number; fails: number; timer: ReturnType<typeof setTimeout> | null; run: number } | null = null
let runs = 0
let leaving = false
const listeners = new Set<Listener>()

if (typeof window !== 'undefined') {
  // A page that is being left cancels its requests: those failures say nothing about the server.
  window.addEventListener('pagehide', () => {
    leaving = true
  })
  window.addEventListener('pageshow', () => {
    leaving = false
  })
}

function emit() {
  for (const l of listeners) l()
}

function setUpdating(v: boolean) {
  if (updating === v) return
  updating = v
  emit()
}

function stopConfirm() {
  if (confirm?.timer != null) clearTimeout(confirm.timer)
  confirm = null
}

function offline(): boolean {
  return typeof navigator !== 'undefined' && navigator.onLine === false
}

/** Caddy's maintenance answer (case a): 503 with {"status": "updating"}. Nothing else turns the overlay on at once. */
export function isUpdatingResponse(status: number, body: unknown): boolean {
  const b = body as { status?: unknown } | null
  return status === 503 && b?.status === 'updating'
}

/** A 502/504 that may come from a proxy (no JSON body of the backend's own): worth a health check, nothing more. */
export function isProxyFailure(status: number, body: unknown): boolean {
  if (status !== 502 && status !== 504) return false
  const b = body as { code?: unknown } | null
  return !(b && typeof b.code === 'string') // the backend's own errors always carry a code
}

/** True for an aborted request (AbortController, page navigation): never a sign that the server is down. */
export function isAbort(e: unknown): boolean {
  return (e instanceof DOMException || e instanceof Error) && e.name === 'AbortError'
}

/** Case (a): the maintenance answer arrived. */
export function reportUpdatingResponse() {
  stopConfirm()
  setUpdating(true)
}

/**
 * A request did not reach the backend (network failure, or a proxy's 502/504). Starts case (b): /api/health is asked
 * every CONFIRM_CHECK_MS, and only when it keeps failing for DOWN_CONFIRM_MS does the overlay show.
 */
export function reportBackendFailure(e?: unknown) {
  if (updating || confirm !== null || leaving || (e !== undefined && isAbort(e))) return
  runs += 1
  confirm = { since: Date.now(), fails: 0, timer: null, run: runs }
  void confirmStep(runs)
}

async function confirmStep(run: number) {
  const h = await checkHealth()
  if (confirm === null || confirm.run !== run) return // cancelled by a success meanwhile
  if (h.updating) {
    reportUpdatingResponse()
    return
  }
  if (h.ok) {
    stopConfirm()
    return
  }
  if (offline()) {
    // This computer has no network (Wi-Fi off, a laptop waking up): not an update; start counting again later.
    confirm.since = Date.now()
    confirm.fails = 0
  } else {
    confirm.fails += 1
  }
  // At least 10 s of failed checks, and enough checks that a sleeping laptop (timers paused) can't fake the time.
  if (confirm.fails >= Math.ceil(DOWN_CONFIRM_MS / CONFIRM_CHECK_MS) + 1 && Date.now() - confirm.since >= DOWN_CONFIRM_MS) {
    stopConfirm()
    setUpdating(true)
    return
  }
  confirm.timer = setTimeout(() => void confirmStep(run), CONFIRM_CHECK_MS)
}

/** A request got an answer from the backend (anything but the maintenance answer or a proxy's 502/504). */
export function reportBackendOk() {
  if (updating) return // only the overlay's health check hides it (it also refreshes the data)
  stopConfirm()
}

/** The overlay found the backend healthy again. */
export function clearUpdating() {
  stopConfirm()
  setUpdating(false)
}

export function isUpdating(): boolean {
  return updating
}

/** True while a failure is being checked against /api/health (tests and diagnostics). */
export function isConfirming(): boolean {
  return confirm !== null
}

export function subscribeUpdating(l: Listener): () => void {
  listeners.add(l)
  return () => {
    listeners.delete(l)
  }
}

/** Tests only. */
export function resetUpdating() {
  stopConfirm()
  leaving = false
  updating = false
  emit()
}

// ---- health -----------------------------------------------------------------------------------------------

/** `updating`: the answer was the maintenance 503 (a deploy is running). */
export type HealthResult = { ok: boolean; version: string | null; updating?: boolean }

/** One /api/health check, without the API wrapper (so it never reports failures itself). */
export async function checkHealth(): Promise<HealthResult> {
  try {
    const res = await fetch('/api/health', { cache: 'no-store', credentials: 'same-origin' })
    if (res.status !== 200) {
      let body: unknown = null
      try {
        body = await res.json()
      } catch {
        /* not JSON */
      }
      return { ok: false, version: null, updating: isUpdatingResponse(res.status, body) }
    }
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
