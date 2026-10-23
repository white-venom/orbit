// "Screenshot": a picture of every signed-in user's screen on this device (req 17). Click -> confirm -> wait for
// the PC to upload -> a viewer with one picture per session, plus the earlier screenshots.
import { useState } from 'react'
import { useMutation, useQuery } from '@tanstack/react-query'
import { Camera } from 'lucide-react'
import type { DeviceDetail } from '@/lib/types'
import { useAuth } from '@/lib/auth'
import {
  failureText,
  imageUrl,
  jobFinished,
  progressText,
  screenshotApi,
  showsScreenshotButton,
  skipLine,
  type Screenshot,
} from '@/lib/screenshots'
import { absoluteTime, relativeTime } from '@/lib/format'
import { remoteBlocker } from '@/lib/remote'
import { Button } from '@/components/ui/button'
import { UnavailableButton } from '@/components/remote-button'
import { Dialog } from '@/components/ui/dialog'
import { Banner, Skeleton } from '@/components/ui/feedback'

export function ScreenshotButton({ d }: { d: DeviceDetail }) {
  const { can } = useAuth()
  const [open, setOpen] = useState(false)
  if (!can('remote.screenshot') || d.view_only || d.state !== 'approved' || !showsScreenshotButton(d)) return null
  // The picture is taken through the MeshCentral link, like Remote: the same state and reason (QA 2026-10-04: Remote
  // said "unavailable" while Screenshot looked ready).
  const blocker = remoteBlocker(d)
  if (blocker) {
    // O78: right after the server restarted Orbit is still reading MeshCentral's list: "checking", not an error.
    const checking = Boolean(d.remote.mesh?.checking || (d.remote_link?.applies && d.remote_link.checking))
    return checking ? (
      <UnavailableButton
        icon={<Camera />}
        label="Screenshot"
        title="Checking remote control…"
        reason="Orbit just restarted and is reading the remote-control list. Try again in a minute."
      />
    ) : (
      <UnavailableButton icon={<Camera />} label="Screenshot" title="Screenshot unavailable" reason={blocker} />
    )
  }
  return (
    <>
      <Button icon={<Camera />} onClick={() => setOpen(true)}>
        Screenshot
      </Button>
      {open ? <ScreenshotDialog d={d} onClose={() => setOpen(false)} /> : null}
    </>
  )
}

function sizeLabel(bytes: number): string {
  if (bytes <= 0) return ''
  return bytes >= 1024 * 1024 ? `${(bytes / (1024 * 1024)).toFixed(1)} MB` : `${Math.max(1, Math.round(bytes / 1024))} KB`
}

function ScreenshotDialog({ d, onClose }: { d: DeviceDetail; onClose: () => void }) {
  const [jobId, setJobId] = useState<number | null>(null)
  const [error, setError] = useState<string | null>(null)

  const take = useMutation({
    mutationFn: () => screenshotApi.take(d.id),
    onSuccess: (r) => {
      setError(null)
      setJobId(r.job_id)
    },
    onError: (e) => setError(e instanceof Error ? e.message : 'Could not start the screenshot'),
  })

  const list = useQuery({
    queryKey: ['screenshots', d.id, jobId],
    queryFn: () => screenshotApi.list(d.id, jobId ?? undefined),
    enabled: jobId !== null,
    refetchInterval: (q) => (jobFinished(q.state.data?.job ?? null) ? false : 1500),
  })

  const data = list.data
  const finished = jobFinished(data?.job ?? null)
  const current = data ? data.items.filter((s) => s.job_id === jobId) : []
  const earlier = data ? data.items.filter((s) => s.job_id !== jobId) : []
  const started = jobId !== null
  const failed = finished ? failureText(data?.job ?? null, current.length) : false

  const footer =
    started && finished ? (
      <>
        <Button onClick={onClose}>Close</Button>
        <Button variant="primary" icon={<Camera />} onClick={() => take.mutate()} loading={take.isPending}>
          Take again
        </Button>
      </>
    ) : started ? (
      <Button onClick={onClose}>Close</Button>
    ) : (
      <>
        <Button onClick={onClose}>Cancel</Button>
        <Button variant="primary" icon={<Camera />} onClick={() => take.mutate()} loading={take.isPending}>
          Take screenshot
        </Button>
      </>
    )

  return (
    <Dialog open onOpenChange={(v) => !v && onClose()} size="detail" title={`Screenshot of ${d.hostname}`} footer={footer}>
      <div className="flex flex-col gap-4">
        {!started ? (
          <p className="text-base text-muted">
            Takes a picture of every signed-in user's screen. It is logged in the audit log.
          </p>
        ) : !finished ? (
          <div
            className="flex items-center gap-3 rounded-lg border border-border bg-surface-2 px-4 py-3 text-sm text-muted"
            role="status"
            aria-live="polite"
          >
            <span className="size-4 shrink-0 animate-spin rounded-full border-2 border-border-strong border-t-transparent" aria-hidden />
            {progressText(data?.job ?? null)}
          </div>
        ) : failed ? (
          <Banner kind="warn" title="No picture">
            {failed}
          </Banner>
        ) : (
          <p className="text-sm text-subtle">
            {current.length} picture{current.length === 1 ? '' : 's'}, one per signed-in session.
          </p>
        )}

        {error ? (
          <p role="alert" className="text-sm text-crit">
            {error}
          </p>
        ) : null}

        {list.isLoading && started ? <Skeleton className="h-48 w-full" /> : null}

        {current.length > 0 ? (
          <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
            {current.map((s) => (
              <Shot key={s.id} shot={s} />
            ))}
          </div>
        ) : null}

        {finished && current.length > 0 && (data?.job?.skipped ?? []).length > 0 ? (
          <ul className="flex flex-col gap-0.5 text-xs text-muted">
            {[...new Set((data?.job?.skipped ?? []).map(skipLine))].map((line) => (
              <li key={line}>{line}</li>
            ))}
          </ul>
        ) : null}

        {earlier.length > 0 ? (
          <details className="rounded-lg border border-border">
            <summary className="cursor-pointer select-none px-4 py-2.5 text-sm font-medium">
              Earlier screenshots ({earlier.length})
            </summary>
            <div className="grid grid-cols-1 gap-4 border-t border-border p-4 sm:grid-cols-2">
              {earlier.map((s) => (
                <Shot key={s.id} shot={s} />
              ))}
            </div>
          </details>
        ) : null}
      </div>
    </Dialog>
  )
}

function Shot({ shot }: { shot: Screenshot }) {
  const who = shot.username || 'At the machine'
  const meta = [
    shot.session_id !== null ? `session ${shot.session_id}` : null,
    shot.width && shot.height ? `${shot.width}×${shot.height}` : null,
    sizeLabel(shot.size_bytes) || null,
  ]
    .filter(Boolean)
    .join(' · ')
  return (
    <figure className="flex flex-col gap-1.5 rounded-lg border border-border bg-surface p-2">
      <a href={imageUrl(shot.id)} target="_blank" rel="noreferrer" className="block overflow-hidden rounded-md bg-surface-2">
        <img
          src={imageUrl(shot.id)}
          alt={`Screen of ${who} on this device`}
          loading="lazy"
          className="h-auto w-full object-contain"
        />
      </a>
      <figcaption className="flex flex-wrap items-baseline justify-between gap-x-2 px-1 text-xs">
        <span className="font-medium text-text">{who}</span>
        <span className="text-subtle" title={absoluteTime(shot.taken_at)}>
          {relativeTime(shot.taken_at)}
        </span>
        {meta ? <span className="w-full text-subtle">{meta}</span> : null}
      </figcaption>
    </figure>
  )
}
