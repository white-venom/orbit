// Request 139: the device page notice "<antivirus> is on this PC: PC Helper may not work as intended", with
// "Show everything" (all that it may affect + the product's guide in a dialog), and the guide body used by the
// Admin > Antivirus guides page too.
import { useState } from 'react'
import { Link } from 'react-router-dom'
import { ChevronRight, CircleCheck, Copy, ExternalLink, PlayCircle, ShieldAlert } from 'lucide-react'
import { absoluteTime } from '@/lib/format'
import { AV_GUIDES_PATH, guideFor, menuTrail, showsAvNotice, useAntivirusGuides, type AvGuide, type AvShot } from '@/lib/antivirus'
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
    <figure className="flex w-44 flex-col gap-1">
      <button
        type="button"
        className="overflow-hidden rounded-md border border-border bg-surface-2 transition-colors hover:border-text focus-visible:outline focus-visible:outline-2"
        aria-label={`Enlarge: ${shot.caption}`}
        onClick={() => onOpen(shot)}
      >
        <img src={shot.src} alt={shot.caption} loading="lazy" decoding="async" width={1366} height={768} className="h-auto w-full" />
      </button>
      <figcaption className="text-xs leading-snug text-subtle">{shot.caption}</figcaption>
    </figure>
  )
}

/** The product's menu path, drawn like the trail of menus the person clicks through. */
function MenuTrail({ g }: { g: AvGuide }) {
  const parts = menuTrail(g.menu_path)
  if (parts.length === 0) return null
  return (
    <nav aria-label={`Where in ${g.name}`} className="flex flex-col gap-1.5">
      <span className="text-xs font-medium text-subtle">Where in {g.name}</span>
      <ol className="flex flex-wrap items-center gap-1">
        {parts.map((p, i) => (
          <li key={`${i}-${p}`} className="flex items-center gap-1">
            {i > 0 ? <ChevronRight className="size-3.5 shrink-0 text-subtle" aria-hidden /> : null}
            <span
              className={cn(
                'rounded-md border px-2 py-1 text-[13px] leading-none',
                i === parts.length - 1 ? 'border-text bg-surface-2 font-medium text-text' : 'border-border bg-surface text-text',
              )}
            >
              {p}
            </span>
          </li>
        ))}
      </ol>
    </nav>
  )
}

function FoldersToTrust({ g }: { g: AvGuide }) {
  const toast = useToast()
  return (
    <div className="flex flex-col gap-2 rounded-lg border border-border bg-surface-2/60 p-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h4 className="font-medium">Folders to trust</h4>
        <Button
          size="sm"
          variant="secondary"
          onClick={() => {
            void navigator.clipboard?.writeText(g.folders.join('\r\n')).then(
              () => toast.success(`Copied ${g.folders.length} folders`),
              () => toast.error('Could not copy'),
            )
          }}
        >
          <Copy /> Copy all
        </Button>
      </div>
      <ul className="flex flex-col gap-1">
        {g.folders.map((f) => (
          <li key={f}>
            <CopyPath text={f} />
          </li>
        ))}
      </ul>
      {g.processes.length > 0 ? (
        <p className="text-xs text-subtle">Only if it asks for programs instead: {g.processes.join(', ')}</p>
      ) : null}
    </div>
  )
}

export function GuideBody({ g }: { g: AvGuide }) {
  const [big, setBig] = useState<AvShot | null>(null)
  const poster = g.step_images?.flat()[0]?.src
  return (
    <div className="flex flex-col gap-5 text-sm">
      <p className="text-subtle">{g.checked_note}</p>
      <MenuTrail g={g} />
      {g.needs_action ? <FoldersToTrust g={g} /> : null}
      <ol className="flex flex-col gap-4" aria-label={`Steps for ${g.name}`}>
        {g.steps.map((s, i) => {
          const shots = g.step_images?.[i] ?? []
          return (
            <li key={s} className="grid grid-cols-[1.75rem_minmax(0,1fr)] gap-x-2">
              <span
                className="flex size-6 items-center justify-center rounded-full border border-border bg-surface-2 text-xs font-medium tabular-nums"
                aria-hidden
              >
                {i + 1}
              </span>
              <div className="flex min-w-0 flex-col gap-2 pt-0.5">
                <p>{s}</p>
                {shots.length > 0 ? (
                  <div className="flex flex-wrap gap-2">
                    {shots.map((x) => (
                      <StepShot key={x.src} shot={x} onOpen={setBig} />
                    ))}
                  </div>
                ) : null}
              </div>
            </li>
          )
        })}
      </ol>
      {g.needs_action && g.after_step ? (
        <p className="flex items-start gap-2 rounded-lg border border-ok bg-ok-soft p-3">
          <CircleCheck className="mt-0.5 size-4 shrink-0" aria-hidden />
          <span>{g.after_step}</span>
        </p>
      ) : null}
      {g.video || g.vendor_help_url ? (
        <div className="flex flex-col gap-2">
          {g.video ? (
            <details className="group rounded-lg border border-border">
              <summary className="flex cursor-pointer list-none items-center gap-2 px-3 py-2 font-medium [&::-webkit-details-marker]:hidden">
                <PlayCircle className="size-4" aria-hidden />
                Watch it being done
                <ChevronRight className="ml-auto size-4 text-subtle transition-transform group-open:rotate-90" aria-hidden />
              </summary>
              <div className="border-t border-border p-3">
                <video
                  data-testid="av-guide-video"
                  className="w-full rounded border border-border bg-surface-2"
                  src={g.video}
                  poster={poster}
                  controls
                  preload="none"
                  aria-label={`Screen recording: adding Orbit to ${g.name}`}
                />
              </div>
            </details>
          ) : null}
          {g.vendor_help_url ? (
            <a
              className="inline-flex w-fit items-center gap-1 text-text underline underline-offset-2"
              href={g.vendor_help_url}
              target="_blank"
              rel="noopener noreferrer"
            >
              Vendor's own help <ExternalLink className="size-3.5" aria-hidden />
            </a>
          ) : null}
        </div>
      ) : null}
      <Dialog open={big !== null} onOpenChange={(v) => !v && setBig(null)} size="wide" stacked title={big?.caption ?? ''}>
        {big ? <img src={big.src} alt={big.caption} className="h-auto w-full rounded border border-border" /> : null}
      </Dialog>
      <p className="text-xs text-subtle">{g.tested_note}</p>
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
