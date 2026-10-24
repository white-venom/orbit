// Request 139: the device page notice "<antivirus> is on this PC: PC Helper may not work as intended", with
// "Show everything" (all that it may affect + the product's guide in a dialog), and the guide body used by the
// Admin > Antivirus guides page too.
import { useState } from 'react'
import { Link } from 'react-router-dom'
import { Copy, ExternalLink, ShieldAlert } from 'lucide-react'
import { absoluteTime } from '@/lib/format'
import { AV_GUIDES_PATH, guideFor, showsAvNotice, useAntivirusGuides, type AvGuide, type AvShot } from '@/lib/antivirus'
import type { DeviceDetail } from '@/lib/types'
import { Button } from '@/components/ui/button'
import { Dialog } from '@/components/ui/dialog'
import { useToast } from '@/components/ui/toast'
import { cn } from '@/lib/utils'

export function CopyPath({ text }: { text: string }) {
  const toast = useToast()
  return (
    <span className="flex items-center gap-2">
      <code className="break-all rounded bg-surface-2 px-1.5 py-0.5 text-[12px]">{text}</code>
      <Button
        size="icon-sm"
        variant="ghost"
        aria-label={`Copy ${text}`}
        onClick={() => {
          void navigator.clipboard?.writeText(text).then(
            () => toast.success('Copied'),
            () => toast.error('Could not copy'),
          )
        }}
      >
        <Copy />
      </Button>
    </span>
  )
}

/** A step's screenshot: a small lazy-loaded picture; a click opens it full size. */
function StepShot({ shot, onOpen }: { shot: AvShot; onOpen: (s: AvShot) => void }) {
  return (
    <figure className="flex w-56 flex-col gap-1">
      <button
        type="button"
        className="overflow-hidden rounded border border-border hover:border-text focus-visible:outline focus-visible:outline-2"
        aria-label={`Enlarge: ${shot.caption}`}
        onClick={() => onOpen(shot)}
      >
        <img src={shot.src} alt={shot.caption} loading="lazy" decoding="async" width={1366} height={768} className="h-auto w-full" />
      </button>
      <figcaption className="text-xs text-subtle">{shot.caption}</figcaption>
    </figure>
  )
}

export function GuideBody({ g }: { g: AvGuide }) {
  const [big, setBig] = useState<AvShot | null>(null)
  const poster = g.step_images?.flat()[0]?.src
  return (
    <div className="flex flex-col gap-3 text-sm">
      <p className="text-subtle">{g.checked_note}</p>
      {g.menu_path ? (
        <p>
          <span className="font-medium">Where:</span> {g.menu_path}
        </p>
      ) : null}
      {g.vendor_help_url ? (
        <a
          className="inline-flex w-fit items-center gap-1 text-text underline"
          href={g.vendor_help_url}
          target="_blank"
          rel="noopener noreferrer"
        >
          Vendor's own help <ExternalLink className="size-3.5" aria-hidden />
        </a>
      ) : null}
      {g.video ? (
        <video
          data-testid="av-guide-video"
          className="w-full rounded border border-border bg-surface-2"
          src={g.video}
          poster={poster}
          controls
          preload="none"
          aria-label={`Screen recording: adding Orbit to ${g.name}`}
        />
      ) : null}
      <ol className="list-decimal space-y-2 pl-5">
        {g.steps.map((s, i) => {
          const shots = g.step_images?.[i] ?? []
          return (
            <li key={s}>
              {s}
              {shots.length > 0 ? (
                <div className="mt-1.5 flex flex-wrap gap-2">
                  {shots.map((x) => (
                    <StepShot key={x.src} shot={x} onOpen={setBig} />
                  ))}
                </div>
              ) : null}
            </li>
          )
        })}
      </ol>
      <Dialog open={big !== null} onOpenChange={(v) => !v && setBig(null)} size="wide" stacked title={big?.caption ?? ''}>
        {big ? <img src={big.src} alt={big.caption} className="h-auto w-full rounded border border-border" /> : null}
      </Dialog>
      {g.needs_action ? (
        <>
          <div>
            <h4 className="mb-1 font-medium">Folders to trust</h4>
            <ul className="space-y-1">
              {g.folders.map((f) => (
                <li key={f}>
                  <CopyPath text={f} />
                </li>
              ))}
            </ul>
          </div>
          <div>
            <h4 className="mb-1 font-medium">Programs (only if it asks for programs)</h4>
            <p className="text-subtle">{g.processes.join(', ')}</p>
          </div>
          <p>{g.after_step}</p>
        </>
      ) : null}
      <p className="text-subtle">{g.tested_note}</p>
    </div>
  )
}

export function AntivirusNotice({ d }: { d: DeviceDetail }) {
  const r = d.av_risk
  const q = useAntivirusGuides()
  const [open, setOpen] = useState(false)
  if (!showsAvNotice(r)) return null
  const blocked = r.risk === 'blocked'
  const guide = guideFor(q.data?.guides, r.known_product_id)
  return (
    <div
      role="alert"
      data-testid="av-notice"
      className={cn(
        'flex items-start gap-3 rounded-lg border p-3 text-sm xl:col-span-3',
        blocked ? 'border-crit bg-crit-soft' : 'border-warn bg-warn-soft',
      )}
    >
      <ShieldAlert className="mt-0.5 size-5 shrink-0" aria-hidden />
      <div className="flex min-w-0 flex-1 flex-col gap-1">
        <p className="font-medium">
          {blocked
            ? `${r.name} blocked PC Helper's last update or repair.`
            : `${r.name} is on this PC: Orbit PC Helper may not install or work as intended.`}{' '}
          Add Orbit to its trusted list.
        </p>
        {r.seen_at ? <p className="text-subtle">Seen in the PC's report of {absoluteTime(r.seen_at)}.</p> : null}
        {r.last_error ? <p className="break-words text-subtle">The last update failed: {r.last_error}</p> : null}
        <p className="text-subtle">May affect: {q.data?.short_affect ?? 'install, updates, self-repair, monitoring, remote control, blocks'}.</p>
        <div className="mt-1 flex flex-wrap gap-2">
          <Button size="sm" onClick={() => setOpen(true)}>
            Show everything
          </Button>
          <Link className="inline-flex h-7 items-center text-sm text-text underline" to={AV_GUIDES_PATH}>
            All antivirus guides
          </Link>
        </div>
      </div>
      <Dialog open={open} onOpenChange={setOpen} size="detail" title={`${r.name} and PC Helper`}>
        <div className="flex flex-col gap-4 text-sm">
          <div>
            <h3 className="mb-1 font-medium">What it may affect</h3>
            <ul className="list-disc space-y-0.5 pl-5">
              {(q.data?.may_affect ?? []).map((x) => (
                <li key={x}>{x}</li>
              ))}
            </ul>
          </div>
          {guide ? (
            <div>
              <h3 className="mb-1 font-medium">How to fix it in {guide.name}</h3>
              <GuideBody g={guide} />
            </div>
          ) : (
            <p className="text-subtle">Loading the steps...</p>
          )}
        </div>
      </Dialog>
    </div>
  )
}
