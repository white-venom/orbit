// Request 139: the device page notice "<antivirus> is on this PC: PC Helper may not work as intended", with
// "Show everything" (all that it may affect + the product's guide in a dialog), and the guide body used by the
// Admin > Antivirus guides page too.
import { useState } from 'react'
import { Link } from 'react-router-dom'
import { Copy, ShieldAlert } from 'lucide-react'
import { absoluteTime } from '@/lib/format'
import { AV_GUIDES_PATH, guideFor, showsAvNotice, useAntivirusGuides, type AvGuide } from '@/lib/antivirus'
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

export function GuideBody({ g }: { g: AvGuide }) {
  return (
    <div className="flex flex-col gap-3 text-sm">
      <p className="text-subtle">{g.checked_note}</p>
      <ol className="list-decimal space-y-1 pl-5">
        {g.steps.map((s) => (
          <li key={s}>{s}</li>
        ))}
      </ol>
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
