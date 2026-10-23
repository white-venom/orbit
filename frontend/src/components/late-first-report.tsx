// A Pending row whose PC has sent no first report for 15+ minutes (live 23 Oct 2026): the server says how long
// (placement_note "No report from this PC in …") and, when an approved device has the same name, which one this
// is most likely a leftover of (an old Zabbix host left behind after the PC's Zabbix name changed).
import { Link } from 'react-router-dom'
import { Trash2 } from 'lucide-react'
import type { DeviceSummary } from '@/lib/types'
import { Button } from '@/components/ui/button'

type Props = {
  device: Pick<DeviceSummary, 'hostname' | 'placement_note' | 'first_report_wait_minutes' | 'leftover_of_id' | 'leftover_of_name'>
  /** Shown only to users who may remove (reject) a waiting device. */
  onRemove?: () => void
}

export function LateFirstReport({ device: d, onRemove }: Props) {
  return (
    <span className="flex flex-col items-start gap-1">
      <span className="text-xs text-warn">{d.placement_note}</span>
      {d.leftover_of_id != null ? (
        <span className="flex flex-wrap items-center gap-1.5 text-xs text-muted">
          <span>
            This looks like a leftover of{' '}
            <Link className="font-medium text-link hover:underline" to={`/devices/${d.leftover_of_id}`} onClick={(e) => e.stopPropagation()}>
              {d.leftover_of_name ?? d.hostname}
            </Link>{' '}
            (already approved): remove it.
          </span>
          {onRemove ? (
            <Button
              size="sm"
              variant="secondary"
              icon={<Trash2 />}
              aria-label={`Remove ${d.hostname}`}
              onClick={(e) => {
                e.stopPropagation()
                onRemove()
              }}
            >
              Remove
            </Button>
          ) : null}
        </span>
      ) : (
        <span className="text-xs text-muted">Check that Orbit Monitor runs on the PC.</span>
      )}
    </span>
  )
}
