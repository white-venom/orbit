import { Link, useNavigate } from 'react-router-dom'
import { AlertTriangle, ArrowRight, Cable, CircleAlert, Globe, HelpCircle, Inbox, Info, Monitor, ServerCog, ShieldCheck, Users } from 'lucide-react'
import { useOverview } from '@/lib/queries'
import type { Permission } from '@/lib/types'
import { useAuth } from '@/lib/auth'
import { absoluteTime, relativeTime } from '@/lib/format'
import { cn } from '@/lib/utils'
import type { OrbitEvent } from '@/lib/types'
import { StatTile } from '@/components/ui/stat-tile'
import { Card, CardHeader } from '@/components/ui/card'
import { EmptyState, ErrorState, Freshness, PageHeader, Skeleton } from '@/components/ui/feedback'
import { Tooltip } from '@/components/ui/tooltip'
import { UpBar } from '@/components/domain'

const sevIcon = {
  critical: <CircleAlert className="size-4 text-crit" aria-label="Critical" />,
  warning: <AlertTriangle className="size-4 text-warn" aria-label="Warning" />,
  info: <Info className="size-4 text-info" aria-label="Info" />,
}

function eventLink(e: OrbitEvent): string | null {
  if (e.device_id) return `/devices/${e.device_id}`
  if (e.line_id) return '/lines'
  if (e.firewall_id) return '/firewalls'
  if (e.kind === 'new_device') return '/pending'
  return null
}

export function OverviewPage() {
  const q = useOverview()
  const { can, user } = useAuth()
  const navigate = useNavigate()
  // Tiles for pages the user can't open show a lock and say why, instead of silently not clicking.
  const locked = (perm: Permission, page: string) =>
    can(perm) ? undefined : `You don't have access to ${page}. Ask a super admin to give you this right.`
  const d = q.data

  return (
    <div className="mx-auto max-w-[1600px]">
      <PageHeader
        title="Overview"
        description={user ? `Welcome, ${user.full_name.split(' ')[0] || user.username}. Here's the whole network at a glance.` : undefined}
        actions={<Freshness asOf={d?.as_of} onRefresh={() => void q.refetch()} refreshing={q.isFetching} />}
      />

      {q.isError && !d ? (
        <Card>
          <ErrorState error={q.error} onRetry={() => void q.refetch()} />
        </Card>
      ) : (
        <>
          {d && (d.pending_devices > 0 || d.unknown_devices > 0) && can('devices.manage') ? (
            <Link
              to="/pending"
              className="mb-4 flex items-center gap-3 rounded-lg border border-border bg-warn-soft px-4 py-2.5 text-base text-warn transition-colors duration-[120ms] hover:border-warn-dot"
            >
              <Inbox className="size-4 shrink-0" aria-hidden />
              <span className="flex-1">
                <strong className="font-semibold">{d.pending_devices}</strong> new devices are waiting for approval
                {d.unknown_devices > 0 ? (
                  <>
                    {' '}
                    · <strong className="font-semibold">{d.unknown_devices}</strong> unknown devices found on the network
                  </>
                ) : null}
              </span>
              <ArrowRight className="size-4 shrink-0" aria-hidden />
            </Link>
          ) : null}

          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-3 2xl:grid-cols-6">
            <StatTile
              label="Systems up"
              icon={<Monitor />}
              loading={!d}
              value={d?.systems.online}
              of={d?.systems.total}
              to={can('devices.view') ? '/devices' : undefined}
              lockedReason={locked('devices.view', 'devices')}
              parts={d ? [{ kind: 'crit', label: 'offline', value: d.systems.offline }] : undefined}
            />
            <StatTile
              label="RDP servers up"
              icon={<ServerCog />}
              loading={!d}
              value={d?.rdp_servers.online}
              of={d?.rdp_servers.total}
              to={can('rdp.view') ? '/rdp' : undefined}
              lockedReason={locked('rdp.view', 'RDP sessions')}
              parts={d ? [{ kind: 'crit', label: 'offline', value: d.rdp_servers.offline }] : undefined}
            />
            <StatTile
              label="RDP sessions"
              icon={<Users />}
              loading={!d}
              value={d ? d.rdp_servers.sessions_active + d.rdp_servers.sessions_idle + d.rdp_servers.sessions_disconnected : undefined}
              to={can('rdp.view') ? '/rdp' : undefined}
              lockedReason={locked('rdp.view', 'RDP sessions')}
              parts={
                d
                  ? [
                      { kind: 'ok', label: 'active', value: d.rdp_servers.sessions_active },
                      { kind: 'warn', label: 'idle', value: d.rdp_servers.sessions_idle },
                      { kind: 'unknown', label: 'disconnected', value: d.rdp_servers.sessions_disconnected },
                    ]
                  : undefined
              }
            />
            <StatTile
              label="Internet OK"
              icon={<Globe />}
              loading={!d}
              value={d?.internet.internet_ok}
              of={d ? d.internet.internet_ok + d.internet.lan_only + d.internet.offline + d.internet.unknown : undefined}
              to={can('devices.view') ? '/devices?internet=lan_only' : undefined}
              lockedReason={locked('devices.view', 'devices')}
              parts={
                d
                  ? [
                      { kind: 'warn', label: 'LAN only', value: d.internet.lan_only },
                      { kind: 'crit', label: 'offline', value: d.internet.offline },
                    ]
                  : undefined
              }
            />
            <StatTile
              label="Lines up"
              icon={<Cable />}
              loading={!d}
              value={d?.lines.up}
              of={d?.lines.total}
              to={can('lines.view') ? '/lines' : undefined}
              lockedReason={locked('lines.view', 'internet lines')}
              parts={
                d
                  ? [
                      { kind: 'warn', label: 'degraded', value: d.lines.degraded },
                      { kind: 'crit', label: 'down', value: d.lines.down },
                    ]
                  : undefined
              }
            />
            <StatTile
              label="Firewalls healthy"
              icon={<ShieldCheck />}
              loading={!d}
              value={d?.firewalls.ok}
              of={d?.firewalls.total}
              to={can('firewalls.view') ? '/firewalls' : undefined}
              lockedReason={locked('firewalls.view', 'firewall stats')}
              parts={
                d
                  ? [
                      { kind: 'warn', label: 'warning', value: d.firewalls.warning },
                      { kind: 'crit', label: 'critical', value: d.firewalls.critical },
                    ]
                  : undefined
              }
            />
          </div>

          <div className="mt-4 grid grid-cols-1 gap-4 xl:grid-cols-[minmax(0,1fr)_minmax(0,1.3fr)]">
            <Card>
              <CardHeader title="Branches" description="Online systems per branch" />
              <div className="flex flex-col">
                {!d
                  ? Array.from({ length: 4 }).map((_, i) => (
                      <div key={i} className="flex items-center gap-3 border-b border-border px-4 py-3 last:border-0">
                        <Skeleton className="w-32" />
                        <Skeleton className="flex-1" />
                      </div>
                    ))
                  : d.branches.map((b) => (
                      <button
                        key={b.id}
                        type="button"
                        onClick={() => can('devices.view') && navigate(`/devices?branch_id=${b.id}`)}
                        className="grid grid-cols-[minmax(0,160px)_1fr] items-center gap-4 border-b border-border px-4 py-2.5 text-left transition-colors duration-[120ms] last:border-0 hover:bg-surface-2"
                      >
                        <span className="min-w-0">
                          <span className="block truncate text-base font-medium">{b.name}</span>
                          <span className="font-mono text-xs text-subtle">{b.code}</span>
                        </span>
                        <UpBar online={b.online} total={b.total} />
                      </button>
                    ))}
              </div>
            </Card>

            <Card>
              <CardHeader title="Recent events" description="Latest 20" />
              {!d ? (
                <div className="flex flex-col gap-3 p-4">
                  {Array.from({ length: 6 }).map((_, i) => (
                    <Skeleton key={i} className="w-full" />
                  ))}
                </div>
              ) : d.recent_events.length === 0 ? (
                <EmptyState icon={<HelpCircle />} title="All quiet">
                  No new events.
                </EmptyState>
              ) : (
                <ul className="max-h-[420px] overflow-y-auto">
                  {d.recent_events.map((e) => {
                    const to = eventLink(e)
                    const inner = (
                      <>
                        <span className="mt-0.5 shrink-0">{sevIcon[e.severity]}</span>
                        <span className="min-w-0 flex-1 text-base">{e.title}</span>
                        <Tooltip content={absoluteTime(e.at)}>
                          <span className="shrink-0 text-xs text-subtle">{relativeTime(e.at)}</span>
                        </Tooltip>
                      </>
                    )
                    const cls = 'flex items-start gap-2.5 border-b border-border px-4 py-2.5 last:border-0'
                    return (
                      <li key={e.id}>
                        {to ? (
                          <Link to={to} className={cn(cls, 'transition-colors duration-[120ms] hover:bg-surface-2')}>
                            {inner}
                          </Link>
                        ) : (
                          <div className={cls}>{inner}</div>
                        )}
                      </li>
                    )
                  })}
                </ul>
              )}
            </Card>
          </div>
        </>
      )}
    </div>
  )
}
