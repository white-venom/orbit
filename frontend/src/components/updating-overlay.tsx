import { useEffect, useRef, useSyncExternalStore } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { Loader2 } from 'lucide-react'
import { Card } from '@/components/ui/card'
import { checkHealth, clearUpdating, HEALTH_POLL_MS, isUpdating, subscribeUpdating } from '@/lib/updating'

/**
 * Full-screen "Orbit is being updated" card. Mounted once at the app root. It shows when the API wrapper reports a
 * backend that stays unreachable (lib/updating.ts), polls /api/health every 5 s, and then either reloads the page
 * (a new version was deployed) or hides and refetches the data (same version).
 */
export function UpdatingOverlay() {
  const show = useSyncExternalStore(subscribeUpdating, isUpdating, isUpdating)
  const queryClient = useQueryClient()
  // The version seen while the backend was healthy; a different one after the update means the page is stale.
  const baseline = useRef<string | null>(null)

  useEffect(() => {
    let alive = true
    void checkHealth().then((h) => {
      if (alive && h.ok && baseline.current === null) baseline.current = h.version
    })
    return () => {
      alive = false
    }
  }, [])

  useEffect(() => {
    if (!show) return
    let alive = true
    const tick = async () => {
      const h = await checkHealth()
      if (!alive || !h.ok) return
      if (baseline.current !== null && h.version !== null && h.version !== baseline.current) {
        location.reload()
        return
      }
      if (baseline.current === null) baseline.current = h.version
      clearUpdating()
      void queryClient.invalidateQueries()
    }
    const id = setInterval(() => void tick(), HEALTH_POLL_MS)
    return () => {
      alive = false
      clearInterval(id)
    }
  }, [show, queryClient])

  if (!show) return null
  return (
    <div className="fixed inset-0 z-[100] grid place-items-center bg-bg p-4" role="alertdialog" aria-live="polite" aria-labelledby="orbit-updating-title">
      <Card className="w-full max-w-[420px] px-6 py-7 text-center shadow-[var(--shadow-dialog)]">
        <svg viewBox="0 0 32 32" className="mx-auto size-11" aria-hidden>
          <rect width="32" height="32" rx="7" fill="var(--primary)" />
          <circle cx="16" cy="16" r="5" fill="#fff" />
          <ellipse cx="16" cy="16" rx="11" ry="5.5" fill="none" stroke="#fff" strokeWidth="1.8" transform="rotate(-30 16 16)" />
        </svg>
        <h1 id="orbit-updating-title" className="mt-3.5 text-[18px] font-semibold">
          Orbit is being updated
        </h1>
        <p className="mt-1.5 text-base text-muted">This takes a minute or two. This page comes back by itself.</p>
        <Loader2 className="mx-auto mt-4 size-5 animate-spin text-primary motion-reduce:animate-none" aria-hidden />
      </Card>
    </div>
  )
}
