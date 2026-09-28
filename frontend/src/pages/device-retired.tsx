import { Link } from 'react-router-dom'
import { Archive } from 'lucide-react'
import { absoluteTime } from '@/lib/format'
import type { DeviceDetail } from '@/lib/types'

/**
 * Shown on a retired device's page (e.g. opened from an old event or audit entry). An RDP-connected PC record
 * whose PC got the Orbit agent names the device that replaced it, with a link.
 */
export function RetiredNotice({ d }: { d: Pick<DeviceDetail, 'retired_at' | 'replaced_by'> }) {
  const r = d.replaced_by
  return (
    <div className="flex basis-full items-start gap-2 rounded-md border border-border bg-surface-2 px-3 py-2 text-sm text-text">
      <Archive className="mt-0.5 size-4 shrink-0 text-muted" aria-hidden />
      <p>
        <span className="font-medium">Retired{d.retired_at ? ` on ${absoluteTime(d.retired_at)}` : ''}.</span>{' '}
        {r ? (
          <>
            Replaced by{' '}
            <Link to={`/devices/${r.id}`} className="font-mono font-medium text-link hover:underline">
              {r.hostname}
            </Link>
            {r.discovered_by === 'agent' ? ' (agent installed)' : ''}, which has its RDP history now.
          </>
        ) : (
          'Orbit keeps its history, but it no longer shows in lists and totals.'
        )}
      </p>
    </div>
  )
}
