// Disk health (req 28): a "Disks" card on the device page (health, predictive failure, wear) and a summary
// tile + list on the Security page. Data from the agent's inventory (agent 0.2.3+).
import { Link, useNavigate } from 'react-router-dom'
import { HardDrive, ShieldCheck } from 'lucide-react'
import type { DeviceDetail } from '@/lib/types'
import { AGENT_DEVICE_TYPES } from '@/lib/status'
import {
  attentionCount,
  diskStateLabel,
  diskStatusKind,
  diskSummary,
  useDeviceDiskHealth,
  useFleetDiskHealth,
  type Disk,
} from '@/lib/disk-health'
import { Card, CardBody, CardHeader } from '@/components/ui/card'
import { StatTile } from '@/components/ui/stat-tile'
import { StatusBadge } from '@/components/ui/status'
import { EmptyState, Skeleton } from '@/components/ui/feedback'

const NEEDS_AGENT = 'Disk health needs the Orbit agent 0.2.3 or later. It arrives with the next agent update.'

/** `by`: who judged the disk — "Windows", or "SMART" on a Linux device (the Linux agent reads smartctl). */
function DiskRow({ disk, by }: { disk: Disk; by: string }) {
  return (
    <li className="flex flex-col gap-1 py-2 first:pt-0 last:pb-0">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="min-w-0 break-words text-sm text-text">{diskSummary(disk) || 'Disk'}</span>
        <StatusBadge status={{ kind: diskStatusKind[disk.state], label: diskStateLabel[disk.state] }} />
      </div>
      {disk.reasons.length > 0 ? (
        <ul className="ml-0.5 list-inside list-disc text-xs text-muted">
          {disk.reasons.map((r) => (
            <li key={r}>{r}</li>
          ))}
        </ul>
      ) : disk.state === 'ok' ? (
        <span className="text-xs text-subtle">
          {by} reports it healthy
          {disk.temperature_c != null ? ` · ${disk.temperature_c} °C` : ''}
          {disk.wear_pct != null ? ` · wear ${disk.wear_pct}%` : ''}
        </span>
      ) : null}
    </li>
  )
}

/** The "Disks" card in the device page Overview (physical disk health). */
export function DiskHealthCard({ d }: { d: DeviceDetail }) {
  // Every agent device type (incl. RDP-connected PCs with the agent); PCs without the agent report no disks.
  const capable = AGENT_DEVICE_TYPES.includes(d.type) && d.discovered_by === 'agent'
  const q = useDeviceDiskHealth(d.id, capable)
  if (!capable) return null
  const data = q.data
  return (
    <Card>
      <CardHeader
        title="Disks"
        actions={
          data && data.has_data ? (
            <StatusBadge status={{ kind: diskStatusKind[data.state], label: diskStateLabel[data.state] }} />
          ) : undefined
        }
      />
      <CardBody>
        {q.isLoading ? (
          <Skeleton className="h-16 w-full" />
        ) : !data || data.disks.length === 0 ? (
          <p className="text-sm text-subtle">{!data || data.needs_agent ? NEEDS_AGENT : 'No physical disks reported.'}</p>
        ) : (
          <>
            <ul className="divide-y divide-border">
              {data.disks.map((disk, i) => (
                <DiskRow key={disk.serial || `${disk.model}-${i}`} disk={disk} by={d.os_family === 'linux' ? 'SMART' : 'Windows'} />
              ))}
            </ul>
            {data.needs_agent ? <p className="mt-3 text-xs text-subtle">{NEEDS_AGENT}</p> : null}
          </>
        )}
      </CardBody>
    </Card>
  )
}

/** The Disk health tile + short list on the Security page. */
export function DiskHealthSection() {
  const q = useFleetDiskHealth()
  const navigate = useNavigate()
  const data = q.data
  const totals = data?.totals
  return (
    <section className="mt-4" aria-label="Disk health">
      <h2 className="mb-3 text-md font-medium">Disk health</h2>
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-[minmax(0,1fr)_minmax(0,2fr)]">
        <StatTile
          label="Disks need attention"
          icon={<HardDrive />}
          loading={!totals}
          value={totals ? attentionCount(totals) : undefined}
          of={totals?.devices}
          parts={
            totals
              ? [
                  { kind: 'crit', label: 'critical', value: totals.critical },
                  { kind: 'warn', label: 'warning', value: totals.warning },
                  { kind: 'unknown', label: 'need agent 0.2.3', value: totals.needs_agent },
                ]
              : undefined
          }
        />
        <Card>
          <CardHeader
            title="Disks needing attention"
            description="Failing, predicted-to-fail, worn or hot disks. Click a row to open the device."
          />
          {q.isLoading ? (
            <div className="p-4">
              <Skeleton className="h-16 w-full" />
            </div>
          ) : data && data.items.length > 0 ? (
            <ul className="divide-y divide-border">
              {data.items.map((item) => (
                <li key={item.device_id}>
                  <Link
                    to={`/devices/${item.device_id}`}
                    className="flex flex-col gap-1 px-4 py-2.5 hover:bg-surface-2 sm:flex-row sm:items-center sm:justify-between"
                    onClick={(e) => {
                      e.preventDefault()
                      navigate(`/devices/${item.device_id}`)
                    }}
                  >
                    <span className="min-w-0">
                      <span className="font-mono text-sm font-medium text-text">{item.hostname}</span>
                      {item.user_name ? <span className="ml-2 text-xs text-subtle">{item.user_name}</span> : null}
                      {item.branch_name ? (
                        <span className="ml-2 text-xs text-muted">
                          {item.branch_name}
                          {item.room_name ? ` → ${item.room_name}` : ''}
                        </span>
                      ) : null}
                      {item.reasons.length > 0 ? (
                        <span className="block text-xs text-muted">{item.reasons.join(' · ')}</span>
                      ) : null}
                    </span>
                    <StatusBadge status={{ kind: diskStatusKind[item.state], label: diskStateLabel[item.state] }} />
                  </Link>
                </li>
              ))}
            </ul>
          ) : (
            <EmptyState icon={<ShieldCheck />} title="No disks need attention">
              {totals && totals.needs_agent > 0
                ? `${totals.needs_agent} ${totals.needs_agent === 1 ? 'device still needs' : 'devices still need'} agent 0.2.3 for disk health.`
                : 'Every reported disk is healthy.'}
            </EmptyState>
          )}
        </Card>
      </div>
    </section>
  )
}
