// The Overview's "Orbit server" card (request 148, super admins): how loaded the Orbit VM is (CPU, RAM, disk), how big
// the databases are, and how much space is left on the drives of the PC that runs Orbit. Amber / red levels come
// from the server; a red level also raises an alert in the "Orbit health" group.
import { Link } from 'react-router-dom'
import { AlertTriangle, CircleAlert } from 'lucide-react'
import { HEALTH_LINK } from '@/lib/alerts'
import { levelWord, sizeText, usedShare, useOrbitServer, type ServerLevel } from '@/lib/orbit-server'
import { cn } from '@/lib/utils'
import { Card, CardHeader } from '@/components/ui/card'
import { ErrorState, Skeleton } from '@/components/ui/feedback'

const BAR: Record<ServerLevel, string> = {
  ok: 'bg-primary',
  amber: 'bg-warn-dot',
  red: 'bg-crit-dot',
  unknown: 'bg-unknown-dot',
}

function Row({ label, value, share, level, hint }: { label: string; value: string; share: number; level: ServerLevel; hint?: string }) {
  return (
    <li className="grid grid-cols-[minmax(0,5.5rem)_1fr_auto] items-center gap-3 px-4 py-2 max-sm:grid-cols-[4.5rem_1fr_auto]">
      <span className="truncate text-base text-muted" title={hint}>
        {label}
      </span>
      <div
        className="h-1.5 overflow-hidden rounded-full bg-surface-3"
        role="meter"
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={Math.round(share)}
        aria-label={`${label}: ${value}${level === 'ok' || level === 'unknown' ? '' : `, ${levelWord[level].toLowerCase()}`}`}
      >
        <div className={cn('h-full rounded-full', BAR[level])} style={{ width: `${share}%` }} />
      </div>
      <span className={cn('flex items-center gap-1.5 text-right font-mono text-sm tabular-nums', level === 'red' && 'font-semibold text-crit', level === 'amber' && 'text-warn')}>
        {level === 'red' ? <CircleAlert className="size-3.5 shrink-0" aria-hidden /> : level === 'amber' ? <AlertTriangle className="size-3.5 shrink-0" aria-hidden /> : null}
        {value}
        {level === 'red' || level === 'amber' ? <span className="sr-only"> ({levelWord[level].toLowerCase()})</span> : null}
      </span>
    </li>
  )
}

function Group({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <div className="border-t border-border py-2 first:border-t-0">
      <h3 className="px-4 pb-0.5 pt-1 text-xs font-medium uppercase tracking-wide text-subtle">{title}</h3>
      {children}
    </div>
  )
}

export function OrbitServerCard() {
  const q = useOrbitServer()
  const d = q.data
  const vm = d?.vm
  return (
    <Card>
      <CardHeader
        title="Orbit server"
        description="How full the Orbit VM and the PC it runs on are"
        actions={
          d && d.level !== 'ok' && d.level !== 'unknown' ? (
            <Link to={HEALTH_LINK} className="text-sm font-medium text-link hover:underline max-sm:min-h-11">
              Open alerts
            </Link>
          ) : undefined
        }
      />
      {q.isError && !d ? (
        <ErrorState error={q.error} onRetry={() => void q.refetch()} />
      ) : !d || !vm ? (
        <div className="flex flex-col gap-3 p-4">
          {Array.from({ length: 4 }).map((_, i) => (
            <Skeleton key={i} className="w-full" />
          ))}
        </div>
      ) : (
        <>
          <Group title="Orbit VM">
            <ul>
              <Row
                label="CPU"
                value={vm.cpu_percent === null ? 'No data' : `${Math.round(vm.cpu_percent)} %`}
                share={vm.cpu_percent ?? 0}
                level={vm.cpu_level}
                hint={vm.cpus ? `${vm.cpus} virtual CPUs` : undefined}
              />
              <Row
                label="RAM"
                value={vm.ram_used_gb === null || vm.ram_total_gb === null ? 'No data' : `${sizeText(vm.ram_used_gb, 'GB')} of ${sizeText(vm.ram_total_gb, 'GB')}`}
                share={usedShare(vm.ram_used_gb, vm.ram_total_gb)}
                level={vm.ram_level}
              />
              <Row
                label="Disk"
                value={vm.disk_used_gb === null || vm.disk_total_gb === null ? 'No data' : `${sizeText(vm.disk_used_gb, 'GB')} of ${sizeText(vm.disk_total_gb, 'GB')}`}
                share={usedShare(vm.disk_used_gb, vm.disk_total_gb)}
                level={vm.disk_level}
              />
            </ul>
          </Group>
          <Group title="Databases">
            {d.databases.length === 0 ? (
              <p className="px-4 py-1.5 text-sm text-subtle">Sizes are not available.</p>
            ) : (
              <ul className="flex flex-wrap gap-x-6 gap-y-1 px-4 py-1.5">
                {d.databases.map((x) => (
                  <li key={x.name} className="text-base">
                    <span className="text-muted">{x.name}</span> <span className="font-mono text-sm tabular-nums">{sizeText(x.size_mb, 'MB')}</span>
                  </li>
                ))}
              </ul>
            )}
          </Group>
          <Group title={d.host.hostname ? `Windows PC (${d.host.hostname})` : 'Windows PC'}>
            {d.host.drives.length === 0 ? (
              <p className="px-4 py-1.5 text-sm text-subtle">No drive data from the PC that runs Orbit yet.</p>
            ) : (
              <ul>
                {d.host.drives.map((x) => (
                  <Row
                    key={x.name}
                    label={`Drive ${x.name}`}
                    value={`${sizeText(x.free_gb, 'GB')} free`}
                    share={usedShare(x.total_gb - x.free_gb, x.total_gb)}
                    level={x.level}
                    hint={`${sizeText(x.total_gb, 'GB')} in all`}
                  />
                ))}
              </ul>
            )}
          </Group>
        </>
      )}
    </Card>
  )
}
