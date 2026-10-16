import { useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import {
  AlertTriangle,
  ArrowRight,
  Cable,
  ChevronDown,
  ChevronUp,
  CircleAlert,
  Globe,
  HelpCircle,
  Inbox,
  Info,
  Landmark,
  MapPin,
  Monitor,
  ServerCog,
  ShieldCheck,
  Users,
} from 'lucide-react'
import { useOverview } from '@/lib/queries'
import { hostKinds } from '@/lib/rdp-hosts'
import { useAuth } from '@/lib/auth'
import { absoluteTime, relativeTime } from '@/lib/format'
import { cn } from '@/lib/utils'
import type { LineCounts, OrbitEvent } from '@/lib/types'
import { StatTile, type StatPart } from '@/components/ui/stat-tile'
import { Card, CardHeader } from '@/components/ui/card'
import { EmptyState, ErrorState, Freshness, PageHeader, Skeleton } from '@/components/ui/feedback'
import { ExportButton } from '@/components/export/export-button'
import { Tooltip } from '@/components/ui/tooltip'
import { UpBar } from '@/components/domain'
import { TopDataUsersCard } from '@/components/data-usage'
import { OrbitHealthCard } from '@/components/orbit-health-card'

const sevIcon = {
  critical: <CircleAlert className="size-4 text-crit" aria-label="Critical" />,
  warning: <AlertTriangle className="size-4 text-warn" aria-label="Warning" />,
  info: <Info className="size-4 text-info" aria-label="Info" />,
}

/** Recent events shown before "Show all": the list has no inner scroll box any more (its last line was cut). */
const EVENTS_SHOWN = 8

function eventLink(e: OrbitEvent): string | null {
  if (e.device_id) return `/devices/${e.device_id}`
  if (e.line_id) return '/lines'
  if (e.firewall_id) return '/firewalls'
  if (e.kind === 'new_device') return '/pending'
  return null
}

/** "Welcome, Neha Sharma." with the full name (a first word alone gives "Welcome, Super." for "Super Admin"). */
function welcome(fullName: string | null | undefined): string {
  const name = (fullName ?? '').trim()
  return name ? `Welcome, ${name}.` : 'Welcome back.'
}

/** degraded / down / no data parts of a lines tile. */
function lineParts(c: LineCounts): StatPart[] {
  return [
    { kind: 'warn', label: 'degraded', value: c.degraded },
    { kind: 'crit', label: 'down', value: c.down },
    { kind: 'unknown', label: 'no data yet', value: Math.max(0, c.total - c.up - c.degraded - c.down) },
  ]
}

export function OverviewPage() {
  const q = useOverview()
  const { can, user } = useAuth()
  const navigate = useNavigate()
  const [allEvents, setAllEvents] = useState(false)
  const d = q.data
  // Older payloads have only the combined counts: then every line counts as an internet line.
  const exchangeLines: LineCounts | undefined = d ? (d.lines.exchange ?? { total: 0, up: 0, degraded: 0, down: 0 }) : undefined
  const internetLines: LineCounts | undefined = d ? (d.lines.internet ?? d.lines) : undefined

  return (
    <div className="mx-auto max-w-[1600px]">
      <PageHeader
        title="Overview"
        description={user ? `${welcome(user.full_name)} Here's the whole network at a glance.` : undefined}
        actions={
          <>
            <Freshness asOf={d?.as_of} onRefresh={() => void q.refetch()} refreshing={q.isFetching} />
            <ExportButton page="overview" />
          </>
        }
      />

      {q.isError && !d ? (
        <Card>
          <ErrorState error={q.error} onRetry={() => void q.refetch()} />
        </Card>
      ) : (
        <>
          {d && (d.pending_devices > 0 || (d.rdp_pending_devices ?? 0) > 0 || d.unknown_devices > 0) && can('devices.manage') ? (
            <Link
              to="/pending"
              className="mb-4 flex items-center gap-3 rounded-lg bg-warn-soft px-4 py-2.5 text-base text-warn transition-colors duration-[120ms] hover:bg-warn-soft/70 max-sm:min-h-11"
            >
              <Inbox className="size-4 shrink-0" aria-hidden />
              <span className="flex-1">
                {[
                  d.pending_devices > 0 ? (
                    <span key="p">
                      <strong className="font-semibold">{d.pending_devices}</strong>{' '}
                      {d.pending_devices === 1 ? 'new device is' : 'new devices are'} waiting for approval
                    </span>
                  ) : null,
                  (d.rdp_pending_devices ?? 0) > 0 ? (
                    <span key="r">
                      <strong className="font-semibold">{d.rdp_pending_devices}</strong> seen through Remote Desktop
                    </span>
                  ) : null,
                  d.unknown_devices > 0 ? (
                    <span key="u">
                      <strong className="font-semibold">{d.unknown_devices}</strong>{' '}
                      {d.unknown_devices === 1 ? 'unknown device' : 'unknown devices'} found on the network
                    </span>
                  ) : null,
                ]
                  .filter(Boolean)
                  .flatMap((x, i) => (i > 0 ? [<span key={`s${i}`}> · </span>, x] : [x]))}
              </span>
              <ArrowRight className="size-4 shrink-0" aria-hidden />
            </Link>
          ) : null}

          {/* One card for all the key numbers (hairlines between them, not a box each). The grid is pulled 1 px out on the
              right and bottom so the tiles' last hairlines are clipped by the card. Two columns on a phone. */}
          <Card className="overflow-hidden">
            <div className="-mb-px -mr-px grid grid-cols-2 xl:grid-cols-4">
            {/* Each small number under a tile opens the list behind it (e.g. "3 offline" → the offline devices). */}
            {/* A broker's first question: are the exchanges reachable? */}
            <StatTile
              label="Trading lines up"
              icon={<Landmark />}
              flat
              loading={!d}
              value={exchangeLines?.up}
              of={exchangeLines?.total}
              to={can('lines.view') ? '/lines' : undefined}
              locked={!can('lines.view')}
              emptyHint="No trading lines added yet"
              parts={exchangeLines ? lineParts(exchangeLines) : undefined}
            />
            <StatTile
              label="Systems up"
              icon={<Monitor />}
              flat
              loading={!d}
              value={d?.systems.online}
              of={d?.systems.total}
              to={can('devices.view') ? '/devices' : undefined}
              locked={!can('devices.view')}
              emptyHint="No devices yet"
              parts={
                d
                  ? [
                      { kind: 'crit', label: 'offline', value: d.systems.offline, to: '/devices?online=offline' },
                      {
                        kind: 'unknown',
                        label: 'unknown',
                        value: Math.max(0, d.systems.total - d.systems.online - d.systems.offline),
                        to: '/devices?online=unknown',
                      },
                    ]
                  : undefined
              }
            />
            {/* RDP hosts: rack RDP servers, shared PCs, and PCs / servers others work on over Remote Desktop now. */}
            <StatTile
              label="RDP hosts up"
              icon={<ServerCog />}
              flat
              loading={!d}
              value={d?.rdp_servers.online}
              of={d?.rdp_servers.total}
              to={can('rdp.view') ? '/rdp' : undefined}
              locked={!can('rdp.view')}
              emptyHint="No RDP servers or shared PCs yet"
              parts={
                d
                  ? [
                      { kind: 'crit', label: 'offline', value: d.rdp_servers.offline, to: '/rdp' },
                      // What the hosts are, e.g. "12 RDP servers · 1 shared PC" (grey, never a warning).
                      ...hostKinds(d.rdp_servers.hosts_by_type).map((k) => ({ kind: 'unknown' as const, label: k.label, value: k.count })),
                    ]
                  : undefined
              }
            />
            <StatTile
              label="RDP sessions"
              icon={<Users />}
              flat
              loading={!d}
              value={d ? d.rdp_servers.sessions_active + d.rdp_servers.sessions_idle + d.rdp_servers.sessions_disconnected : undefined}
              to={can('rdp.view') ? '/rdp' : undefined}
              locked={!can('rdp.view')}
              parts={
                d
                  ? [
                      { kind: 'ok', label: 'active', value: d.rdp_servers.sessions_active, to: '/rdp?state=active' },
                      { kind: 'warn', label: 'idle', value: d.rdp_servers.sessions_idle, to: '/rdp?state=idle' },
                      { kind: 'unknown', label: 'disconnected', value: d.rdp_servers.sessions_disconnected, to: '/rdp?state=disconnected' },
                    ]
                  : undefined
              }
            />
            <StatTile
              label="Internet OK"
              icon={<Globe />}
              flat
              loading={!d}
              value={d?.internet.internet_ok}
              of={
                d
                  ? d.internet.internet_ok +
                    d.internet.lan_only +
                    (d.internet.lan_only_expected ?? 0) +
                    d.internet.offline +
                    d.internet.unknown
                  : undefined
              }
              to={can('devices.view') ? '/devices?internet=internet_ok' : undefined}
              locked={!can('devices.view')}
              emptyHint="No devices yet"
              parts={
                d
                  ? [
                      { kind: 'warn', label: 'LAN only', value: d.internet.lan_only, to: '/devices?internet=lan_only' },
                      { kind: 'crit', label: 'offline', value: d.internet.offline, to: '/devices?internet=offline' },
                      { kind: 'unknown', label: 'unknown', value: d.internet.unknown, to: '/devices?internet=unknown' },
                      // Trading-LAN-only devices: LAN only is normal there, so neutral (hidden when 0).
                      {
                        kind: 'unknown',
                        label: 'LAN only (expected)',
                        value: d.internet.lan_only_expected ?? 0,
                        to: '/devices?internet=lan_only_expected',
                      },
                    ]
                  : undefined
              }
            />
            <StatTile
              label="Internet lines up"
              icon={<Cable />}
              flat
              loading={!d}
              value={internetLines?.up}
              of={internetLines?.total}
              to={can('lines.view') ? '/lines' : undefined}
              locked={!can('lines.view')}
              emptyHint="No internet lines added yet"
              parts={internetLines ? lineParts(internetLines) : undefined}
            />
            <StatTile
              label="Firewalls healthy"
              icon={<ShieldCheck />}
              flat
              loading={!d}
              value={d?.firewalls.ok}
              of={d?.firewalls.total}
              to={can('firewalls.view') ? '/firewalls' : undefined}
              locked={!can('firewalls.view')}
              emptyHint="No firewalls added yet"
              parts={
                d
                  ? [
                      { kind: 'warn', label: 'warning', value: d.firewalls.warning },
                      { kind: 'crit', label: 'critical', value: d.firewalls.critical },
                      { kind: 'unknown', label: 'no data yet', value: d.firewalls.unknown },
                    ]
                  : undefined
              }
            />
            </div>
          </Card>

          {/* Left: branches, then the top data users (the branches card alone left the column mostly empty); right:
              the recent events, with no inner scroll box that cut the last line in half (QA 2026-10-04). */}
          <div className="mt-5 grid grid-cols-1 gap-5 xl:grid-cols-[minmax(0,1fr)_minmax(0,1.3fr)] xl:items-start">
            <div className="flex min-w-0 flex-col gap-5">
              <Card>
                <CardHeader title="Branches" description="Online systems per branch" />
                <div className="flex flex-col">
                  {!d
                    ? Array.from({ length: 4 }).map((_, i) => (
                        <div key={i} className="flex items-center gap-3 px-4 py-3">
                          <Skeleton className="w-32" />
                          <Skeleton className="flex-1" />
                        </div>
                      ))
                    : d.branches.length === 0 ? (
                      <EmptyState
                        icon={<MapPin />}
                        title="No branches yet"
                        action={
                          can('devices.manage') ? (
                            <Link to="/admin/locations" className="text-sm font-medium text-link hover:underline">
                              Add branches and rooms in Locations
                            </Link>
                          ) : undefined
                        }
                      >
                        Devices are grouped by branch and room.
                      </EmptyState>
                    ) : (
                      d.branches.map((b) => {
                        const inner = (
                          <>
                            <span className="min-w-0">
                              <span className="block truncate text-base font-medium">{b.name}</span>
                              <span className="font-mono text-xs text-subtle">{b.code}</span>
                            </span>
                            <UpBar online={b.online} total={b.total} />
                          </>
                        )
                        const cls = 'grid w-full grid-cols-[minmax(0,160px)_1fr] items-center gap-4 px-4 py-2.5 text-left'
                        // Only clickable when the user may open the device list.
                        return can('devices.view') ? (
                          <button
                            key={b.id}
                            type="button"
                            onClick={() => navigate(`/devices?branch_id=${b.id}`)}
                            className={cn(cls, 'transition-colors duration-[120ms] hover:bg-surface-2')}
                          >
                            {inner}
                          </button>
                        ) : (
                          <div key={b.id} className={cls}>
                            {inner}
                          </div>
                        )
                      })
                    )}
                </div>
              </Card>
              {/* Is Orbit itself working on every PC (request 117): components/orbit-health-card.tsx */}
              {can('alerts.view') ? <OrbitHealthCard /> : null}
              {/* PCs that used the most data today (all traffic of their network cards): components/data-usage.tsx */}
              {can('devices.view') ? <TopDataUsersCard /> : null}
            </div>

            <Card>
              <CardHeader title="Recent events" description={d && d.recent_events.length > 0 ? `Latest ${d.recent_events.length}` : 'Latest 20'} />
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
                <>
                  <ul>
                    {(allEvents ? d.recent_events : d.recent_events.slice(0, EVENTS_SHOWN)).map((e) => {
                      const to = eventLink(e)
                      const inner = (
                        <>
                          <span className="mt-0.5 shrink-0">{sevIcon[e.severity]}</span>
                          <span className="min-w-0 flex-1 text-base">
                            {e.title}
                            {/* The event is history; what happened since is added, not written into it. */}
                            {e.outcome ? <span className="text-sm text-subtle"> · {e.outcome}</span> : null}
                          </span>
                          <Tooltip content={absoluteTime(e.at)}>
                            <span className="shrink-0 text-xs text-subtle">{relativeTime(e.at)}</span>
                          </Tooltip>
                        </>
                      )
                      const cls = 'flex items-start gap-2.5 px-4 py-2.5'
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
                  {d.recent_events.length > EVENTS_SHOWN ? (
                    <div className="px-4 pb-2 pt-1">
                      <button
                        type="button"
                        className="inline-flex items-center gap-1 text-sm font-medium text-link hover:underline max-sm:min-h-11"
                        aria-expanded={allEvents}
                        onClick={() => setAllEvents((v) => !v)}
                      >
                        {allEvents ? 'Show fewer' : `Show all ${d.recent_events.length} events`}
                        {allEvents ? <ChevronUp className="size-3.5" aria-hidden /> : <ChevronDown className="size-3.5" aria-hidden />}
                      </button>
                    </div>
                  ) : null}
                </>
              )}
            </Card>
          </div>
        </>
      )}
    </div>
  )
}
