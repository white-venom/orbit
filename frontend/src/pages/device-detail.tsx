import { useLayoutEffect, useMemo, useRef, useState, type CSSProperties } from 'react'
import { Link, useNavigate, useParams, useSearchParams } from 'react-router-dom'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { ArrowLeft, Camera, Download, Info, MonitorPlay, Pencil, Search, Trash2 } from 'lucide-react'
import { useDevice, useDeviceMetrics } from '@/lib/queries'
import { useAuth } from '@/lib/auth'
import { api } from '@/lib/api'
import { absoluteTime, formatBps, formatBytesGb, formatDuration, relativeTime, DASH } from '@/lib/format'
import {
  deviceTypeLabel,
  healthStatus,
  internetView,
  isRdpOnly,
  LAN_ONLY_EXPECTED_HINT,
  missingReason,
  NO_AGENT_HINT,
  onlineStatus,
  sessionStatus,
} from '@/lib/status'
import type { DeviceDetail, MetricRange, RdpSession } from '@/lib/types'
import { Card, CardBody, CardHeader } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { StatusBadge, StatusText } from '@/components/ui/status'
import { EmptyState, ErrorState, Freshness, KeyValue, Skeleton } from '@/components/ui/feedback'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { DataTable, type Column } from '@/components/ui/data-table'
import { Input } from '@/components/ui/form'
import { Tooltip } from '@/components/ui/tooltip'
import { ConfirmDialog } from '@/components/ui/dialog'
import { useToast } from '@/components/ui/toast'
import { DeviceTypeIcon, Mono, NoAgentBadge } from '@/components/domain'
import { MetricChart, RangePicker } from '@/components/metric-chart'
import { RiskBadge, SecurityIssueList } from '@/components/security'
import { riskByPortRow, riskyPortSummary, SEVERITY_ORDER } from '@/lib/security'
import { ServesBranchCard } from '@/components/serves-branch'
import { hasUsersView, processItems } from '@/lib/users'
import { OverflowList } from '@/components/overflow-list'
import { UsersTab } from './device-users'
import { LogonHistory } from './logins'
import { SwitchPortLink, SwitchPortsTab } from './switch-ports'
import { RenameDeviceDialog } from './locations-dialogs'

const CHASSIS_LABEL: Record<string, string> = {
  rack: 'Rack server',
  server: 'Server / blade',
  desktop: 'Desktop / tower',
  laptop: 'Laptop',
  vm: 'Virtual machine',
  other: 'Other',
  unknown: 'Not reported',
}

/** Builds a .rdp file so "Open RDP" works with the built-in Windows client (mstsc). */
function downloadRdp(address: string, name: string) {
  const content = [`full address:s:${address}`, 'prompt for credentials:i:1', 'administrative session:i:0', 'screen mode id:i:2'].join('\r\n')
  const blob = new Blob([content], { type: 'application/x-rdp' })
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = `${name}.rdp`
  a.click()
  URL.revokeObjectURL(url)
}

export function DeviceDetailPage() {
  const { id } = useParams()
  const deviceId = Number(id)
  const q = useDevice(deviceId)
  const d = q.data
  const agentless = d ? isRdpOnly(d) : false
  // ?tab=users opens the Users tab (link from the RDP page's server tiles).
  const [params] = useSearchParams()
  const showUsers = d ? hasUsersView(d) : false
  const initialTab = params.get('tab') === 'users' && showUsers ? 'users' : 'overview'
  // Height of the pinned header + tabs, so cards can stick just below it.
  const stickyRef = useRef<HTMLDivElement>(null)
  const [stickyH, setStickyH] = useState(0)
  const hasData = !!d
  useLayoutEffect(() => {
    const el = stickyRef.current
    if (!el) return
    const ro = new ResizeObserver(() => setStickyH(el.offsetHeight))
    ro.observe(el)
    return () => ro.disconnect()
  }, [hasData])

  if (q.isError && !d)
    return (
      <Card>
        <ErrorState error={q.error} onRetry={() => void q.refetch()} />
      </Card>
    )

  return (
    <div className="mx-auto max-w-[1600px]">
      <Link to="/devices" className="mb-3 inline-flex items-center gap-1 text-sm text-muted hover:text-text">
        <ArrowLeft className="size-4" /> Devices
      </Link>
      {!d ? (
        <div className="flex flex-col gap-3">
          <Skeleton className="h-7 w-64" />
          <Skeleton className="h-4 w-96" />
          <Skeleton className="mt-4 h-80 w-full" />
        </div>
      ) : (
        <Tabs
          defaultValue={initialTab}
          // Cards below use this to stay in view just under the pinned header.
          style={{ '--detail-top': `${Math.max(0, stickyH - 12)}px` } as CSSProperties}
        >
          {/* The device header and the tabs stay pinned together while the tab content scrolls. */}
          <div ref={stickyRef} className="sticky -top-4 z-20 -mx-4 bg-bg px-4 pt-4 md:-top-6 md:-mx-6 md:px-6 md:pt-6">
            <Header d={d} asOf={q.dataUpdatedAt ? new Date(q.dataUpdatedAt).toISOString() : null} onRefresh={() => void q.refetch()} refreshing={q.isFetching} />
            <TabsList className="mt-3">
              <TabsTrigger value="overview">Overview</TabsTrigger>
              {/* Counts show only when known: "Users —" or "Software 0" before the first report would mislead. */}
              {showUsers ? (
                <TabsTrigger value="users">
                  Users <TabCount n={d.users_totals ? (d.users?.length ?? 0) : null} />
                </TabsTrigger>
              ) : null}
              {d.type === 'switch' ? (
                <TabsTrigger value="switch-ports">
                  Ports <TabCount n={d.switch?.ports.length || null} />
                </TabsTrigger>
              ) : null}
              <TabsTrigger value="network">
                Network <TabCount n={d.ips.length || null} />
              </TabsTrigger>
              <TabsTrigger value="ports">
                Open ports <TabCount n={agentless ? null : d.open_ports.length || null} />
              </TabsTrigger>
              <TabsTrigger value="software">
                Software <TabCount n={agentless ? null : d.software.length || null} />
              </TabsTrigger>
              {d.type === 'rdp_server' || d.sessions.length > 0 || (d.session_history?.length ?? 0) > 0 || agentless ? (
                <TabsTrigger value="sessions">
                  RDP sessions <span className="text-xs text-subtle">{d.sessions.length}</span>
                </TabsTrigger>
              ) : null}
              {/* Windows logon history comes from the agent. */}
              {agentless ? null : <TabsTrigger value="logins">Logins</TabsTrigger>}
            </TabsList>
          </div>
            <TabsContent value="overview" className="mt-4">
              {agentless ? <AgentlessOverview d={d} /> : <OverviewTab d={d} />}
            </TabsContent>
            {showUsers ? (
              <TabsContent value="users" className="mt-4">
                <UsersTab d={d} />
              </TabsContent>
            ) : null}
            {d.type === 'switch' ? (
              <TabsContent value="switch-ports" className="mt-4">
                <SwitchPortsTab d={d} />
              </TabsContent>
            ) : null}
            <TabsContent value="network" className="mt-4">
              <NetworkTab d={d} />
            </TabsContent>
            <TabsContent value="ports" className="mt-4">
              {agentless ? <NoAgentCard title="Open ports" /> : <PortsTab d={d} />}
            </TabsContent>
            <TabsContent value="software" className="mt-4">
              {agentless ? <NoAgentCard title="Installed software" /> : <SoftwareTab d={d} />}
            </TabsContent>
            <TabsContent value="sessions" className="mt-4">
              <div className="flex flex-col gap-4">
                <Card>
                  {d.type !== 'rdp_server' ? <CardHeader title="Connected now" /> : null}
                  <SessionsTable
                    sessions={d.sessions}
                    showServer={d.type !== 'rdp_server'}
                    emptyHint={
                      d.type === 'rdp_server'
                        ? d.online === 'offline'
                          ? 'The server is offline.'
                          : 'No one is connected to this server right now.'
                        : 'This PC has no open RDP session right now.'
                    }
                  />
                </Card>
                {d.type !== 'rdp_server' ? <SessionHistoryCard sessions={d.session_history ?? []} /> : null}
              </div>
            </TabsContent>
            {agentless ? null : (
              <TabsContent value="logins" className="mt-4">
                <Card>
                  <LogonHistory deviceId={d.id} />
                </Card>
              </TabsContent>
            )}
        </Tabs>
      )}
    </div>
  )
}

/** The small number after a tab label; nothing when the number is not known yet. */
function TabCount({ n }: { n: number | null }) {
  return n === null ? null : <span className="text-xs text-subtle">{n}</span>
}

/** Muted reason text in place of a bare dash. */
function Missing({ children }: { children: string }) {
  return <span className="text-subtle">{children}</span>
}

function Header({ d, asOf, onRefresh, refreshing }: { d: DeviceDetail; asOf: string | null; onRefresh: () => void; refreshing: boolean }) {
  const { can } = useAuth()
  const navigate = useNavigate()
  const qc = useQueryClient()
  const toast = useToast()
  const [confirm, setConfirm] = useState(false)
  const [editing, setEditing] = useState(false)
  const retire = useMutation({
    mutationFn: () => api.retireDevice(d.id),
    onSuccess: () => {
      toast.success(`${d.hostname} retired`)
      void qc.invalidateQueries({ queryKey: ['devices'] })
      void qc.invalidateQueries({ queryKey: ['tree'] })
      void qc.invalidateQueries({ queryKey: ['overview'] })
      void qc.invalidateQueries({ queryKey: ['security'] })
      navigate('/devices')
    },
    onError: (e) => toast.error(e instanceof Error ? e.message : 'Could not retire the device'),
  })
  // A shared PC runs Windows Server, so RDP doesn't log off the person at the desk: "Open RDP" is safe there too.
  const isServer = d.type === 'server' || d.type === 'rdp_server' || d.type === 'shared_pc'
  const rdpAddress = d.remote.rdp_address ?? d.primary_ip
  const inet = internetView(d)

  return (
    <div className="flex flex-wrap items-start justify-between gap-4">
      <div className="min-w-0">
        <div className="flex flex-wrap items-center gap-2">
          <DeviceTypeIcon type={d.type} className="size-5" />
          <h1 className="font-mono text-xl font-semibold">{d.hostname}</h1>
          <StatusBadge status={onlineStatus[d.online]} />
          {isRdpOnly(d) ? (
            <NoAgentBadge />
          ) : (
            <>
              {d.internet === 'lan_only' && d.internet_expected === false ? (
                <Tooltip content={LAN_ONLY_EXPECTED_HINT}>
                  <span className="inline-flex">
                    <StatusBadge status={inet} />
                  </span>
                </Tooltip>
              ) : (
                <StatusBadge status={inet} />
              )}
              {d.health !== 'ok' ? <StatusBadge status={healthStatus[d.health]} /> : null}
            </>
          )}
        </div>
        <p className="mt-1 text-base text-muted">
          {deviceTypeLabel[d.type]}
          {d.branch_name ? ` · ${d.branch_name}` : ''}
          {d.room_name ? ` → ${d.room_name}` : ''}
          {d.serves_branch_name ? ` · Serves ${d.serves_branch_name}` : ''}
          {d.primary_ip ? (
            <>
              {' · '}
              <Mono>{d.primary_ip}</Mono>
            </>
          ) : null}
          {d.logged_in_user ? ` · ${d.logged_in_user}` : ''}
          {d.view_only ? (
            <Tooltip content="You see this server because it serves your branch. You can't change it.">
              <span className="ml-2 align-middle">
                <StatusBadge status={{ kind: 'info', label: 'View only' }} />
              </span>
            </Tooltip>
          ) : null}
        </p>
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <Freshness asOf={asOf} onRefresh={onRefresh} refreshing={refreshing} />
        {isServer && rdpAddress && can('remote.connect') ? (
          <Tooltip content="Downloads a Remote Desktop (mstsc) file for this server">
            <Button icon={<Download />} onClick={() => downloadRdp(rdpAddress, d.hostname)}>
              Open RDP
            </Button>
          </Tooltip>
        ) : null}
        {/* Not built yet: the label itself says so (a tooltip on a disabled button can't be reached by keyboard or touch). */}
        {can('remote.connect') ? (
          <Button icon={<MonitorPlay />} disabled>
            Remote (phase 2)
          </Button>
        ) : null}
        {can('remote.screenshot') ? (
          <Button icon={<Camera />} disabled>
            Screenshot (phase 2)
          </Button>
        ) : null}
        {can('devices.manage') && !d.view_only ? (
          <Button icon={<Pencil />} onClick={() => setEditing(true)}>
            Edit
          </Button>
        ) : null}
        {can('devices.manage') && !d.view_only ? (
          <Button variant="danger" icon={<Trash2 />} onClick={() => setConfirm(true)}>
            Retire
          </Button>
        ) : null}
      </div>
      {editing ? (
        // Name shown in Orbit + notes; the same dialog as Locations → Rename (PATCH /devices/{id}).
        <RenameDeviceDialog
          device={d}
          title={`Edit ${d.hostname}`}
          onClose={() => setEditing(false)}
          onDone={() => {
            void qc.invalidateQueries({ queryKey: ['device', d.id] })
            void qc.invalidateQueries({ queryKey: ['devices'] })
            void qc.invalidateQueries({ queryKey: ['tree'] })
          }}
        />
      ) : null}
      <ConfirmDialog
        open={confirm}
        onOpenChange={setConfirm}
        title={`Retire ${d.hostname}?`}
        body="The device is removed from the list and its history is kept. If its agent reports again after being offline (reinstalled, or the PC is switched on again), it comes back under Pending. To remove it for good, uninstall the agent first."
        confirmLabel="Retire device"
        loading={retire.isPending}
        onConfirm={() => retire.mutate()}
      />
    </div>
  )
}

function OverviewTab({ d }: { d: DeviceDetail }) {
  const [range, setRange] = useState<MetricRange>('24h')
  const cpu = useDeviceMetrics(d.id, 'cpu', range)
  const ram = useDeviceMetrics(d.id, 'ram', range)
  const rx = useDeviceMetrics(d.id, 'rx', range)
  const tx = useDeviceMetrics(d.id, 'tx', range)
  const hw = d.hardware
  const av = d.security.antivirus
  const wu = d.security.windows_update
  const why = missingReason(d)
  const miss = <Missing>{why}</Missing>
  const nobody = d.users_totals && (d.users?.length ?? 0) === 0

  return (
    // items-start: each column keeps its own height (no empty stretched card).
    // The Usage card stays in view under the pinned tabs while the right-hand cards scroll.
    <div className="grid grid-cols-1 items-start gap-4 xl:grid-cols-3">
      <Card className="xl:sticky xl:top-[var(--detail-top,40px)] xl:col-span-2">
        <CardHeader title="Usage" actions={<RangePicker value={range} onChange={setRange} />} />
        <CardBody className="grid grid-cols-1 gap-6 lg:grid-cols-2">
          <div>
            <h3 className="mb-2 text-sm font-medium text-muted">CPU</h3>
            <MetricChart range={range} series={[{ key: 'cpu', label: 'CPU', data: cpu.data, slot: 1 }]} />
          </div>
          <div>
            <h3 className="mb-2 text-sm font-medium text-muted">Memory</h3>
            <MetricChart range={range} series={[{ key: 'ram', label: 'Memory', data: ram.data, slot: 1 }]} />
          </div>
          <div className="lg:col-span-2">
            <h3 className="mb-2 text-sm font-medium text-muted">
              Network — now {formatBps(d.rx_bps)} ↓ / {formatBps(d.tx_bps)} ↑
            </h3>
            <MetricChart
              range={range}
              series={[
                { key: 'rx', label: 'Download', data: rx.data, slot: 1 },
                { key: 'tx', label: 'Upload', data: tx.data, slot: 2 },
              ]}
            />
          </div>
        </CardBody>
      </Card>

      <div className="flex flex-col gap-4">
        <ServesBranchCard d={d} />
        <Card>
          <CardHeader title="Status" />
          <CardBody>
            <KeyValue
              items={[
                ['Uptime', (d.uptime_seconds ?? d.switch?.uptime_seconds) != null ? formatDuration(d.uptime_seconds ?? d.switch?.uptime_seconds) : miss],
                ['Last boot', d.os.last_boot_at ? absoluteTime(d.os.last_boot_at) : miss],
                ...(d.connected_switch_port
                  ? [['Switch port', <SwitchPortLink key="sw" portRef={d.connected_switch_port} />] as [string, React.ReactNode]]
                  : []),
                [
                  'Last used',
                  d.last_input_at ? (
                    // Relative and absolute time both visible: a tooltip alone is not reachable by touch.
                    <span>
                      {relativeTime(d.last_input_at)} <span className="text-subtle">· {absoluteTime(d.last_input_at)}</span>
                    </span>
                  ) : (
                    <Missing>{why === 'Not reported yet' ? 'No keyboard or mouse use reported yet' : why}</Missing>
                  ),
                ],
                [
                  'Last seen',
                  d.last_seen_at ? (
                    <span>
                      {relativeTime(d.last_seen_at)} <span className="text-subtle">· {absoluteTime(d.last_seen_at)}</span>
                    </span>
                  ) : (
                    <Missing>Never</Missing>
                  ),
                ],
                ['Logged in', d.logged_in_user ?? (nobody ? <Missing>No one</Missing> : miss)],
                ['Agent', d.agent_version ?? <Missing>{d.discovered_by && d.discovered_by !== 'agent' ? 'No Orbit agent' : 'Version not reported yet'}</Missing>, !!d.agent_version],
              ]}
            />
          </CardBody>
        </Card>
        <Card>
          <CardHeader title="Hardware" />
          <CardBody>
            <KeyValue
              items={[
                ['Model', [hw.manufacturer, hw.model].filter(Boolean).join(' ') || d.switch?.model || miss],
                ['CPU', hw.cpu ? `${hw.cpu}${hw.cpu_cores ? ` · ${hw.cpu_cores} cores` : ''}` : miss],
                ['RAM', hw.ram_gb ? formatBytesGb(hw.ram_gb) : miss],
                ['Serial', hw.bios_serial ?? d.serial ?? miss, !!(hw.bios_serial ?? d.serial)],
                ...(hw.chassis ? [['Chassis', CHASSIS_LABEL[hw.chassis] ?? hw.chassis] as [string, React.ReactNode]] : []),
                ...(hw.disks.length === 0 && d.type !== 'switch' ? [['Disks', miss] as [string, React.ReactNode]] : []),
                ...hw.disks.map(
                  (disk): [string, React.ReactNode] => [
                    `Disk ${disk.name}`,
                    <DiskBar key={disk.name} size={disk.size_gb} free={disk.free_gb} media={disk.media} />,
                  ],
                ),
              ]}
            />
          </CardBody>
        </Card>
        <Card>
          <CardHeader
            title="Security issues"
            description={d.security_issues.length > 0 ? `${d.security_issues.length} found` : undefined}
          />
          <CardBody>
            {/* "No issues found" only when the checks had data to look at. */}
            {d.security_issues.length === 0 && !av && !wu ? (
              <p className="text-sm text-subtle">{why === 'Not reported yet' ? 'Not checked yet: the agent sends antivirus and update status every 5 minutes.' : why}</p>
            ) : (
              <SecurityIssueList issues={d.security_issues} />
            )}
          </CardBody>
        </Card>
        <Card>
          <CardHeader title="Software & security" />
          <CardBody>
            <KeyValue
              items={[
                ['OS', [d.os.name, d.os.version].filter(Boolean).join(' ') || miss],
                ['Build', d.os.build ?? miss, !!d.os.build],
                [
                  'Antivirus',
                  av ? (
                    <span className="flex flex-wrap items-center gap-1.5">
                      {av.name}
                      <StatusBadge status={av.enabled ? { kind: 'ok', label: 'On' } : { kind: 'crit', label: 'Off' }} />
                      {!av.up_to_date ? <StatusBadge status={{ kind: 'warn', label: 'Outdated' }} /> : null}
                    </span>
                  ) : (
                    miss
                  ),
                ],
                [
                  'Windows Update',
                  wu ? (
                    <span className="flex flex-wrap items-center gap-1.5">
                      {wu.pending_count > 0 ? (
                        <StatusBadge status={{ kind: 'warn', label: `${wu.pending_count} pending` }} />
                      ) : (
                        <StatusBadge status={{ kind: 'ok', label: 'Up to date' }} />
                      )}
                      <span className="text-xs text-subtle">
                        {wu.last_installed_at ? `last installed ${relativeTime(wu.last_installed_at)}` : 'last install date not reported'}
                      </span>
                    </span>
                  ) : (
                    miss
                  ),
                ],
                ['Notes', d.notes ?? <Missing>None</Missing>],
              ]}
            />
          </CardBody>
        </Card>
      </div>
    </div>
  )
}

/** Overview for a PC Orbit knows only from RDP session data (no agent). */
function AgentlessOverview({ d }: { d: DeviceDetail }) {
  const last = d.sessions[0] ?? d.session_history?.[0]
  return (
    <div className="grid grid-cols-1 items-start gap-4 xl:grid-cols-3">
      <div className="flex flex-col gap-4 xl:col-span-2">
        <Card>
          <CardHeader title="Seen via RDP" description="What the head office RDP servers report about this PC" />
          <CardBody>
            <KeyValue
              items={[
                ['Status', d.online === 'online' ? 'In an RDP session now' : 'No RDP session now (Orbit cannot tell if the PC is on)'],
                ['Last client IP', d.primary_ip ? <Mono>{d.primary_ip}</Mono> : DASH],
                [
                  'Last seen',
                  d.last_seen_at ? (
                    <Tooltip content={absoluteTime(d.last_seen_at)}>
                      <span>{relativeTime(d.last_seen_at)}</span>
                    </Tooltip>
                  ) : (
                    DASH
                  ),
                ],
                ['User', d.logged_in_user ?? last?.username ?? DASH],
                ['RDP server', last?.server_name ?? DASH, true],
                ['Notes', d.notes ?? DASH],
              ]}
            />
          </CardBody>
        </Card>
        <SessionHistoryCard sessions={d.session_history ?? []} />
      </div>
      <NoAgentCard title="Hardware & software" />
    </div>
  )
}

function NoAgentCard({ title }: { title: string }) {
  return (
    <Card>
      <CardHeader title={title} />
      <EmptyState icon={<Info />} title="No Orbit agent on this PC">
        {NO_AGENT_HINT} Until then Orbit knows it only from the RDP servers' session data.
      </EmptyState>
    </Card>
  )
}

function SessionHistoryCard({ sessions }: { sessions: RdpSession[] }) {
  return (
    <Card>
      <CardHeader title="Session history" description={sessions.length > 0 ? `Last ${sessions.length} ended sessions` : undefined} />
      <SessionsTable sessions={sessions} emptyHint="No ended RDP sessions from this PC are recorded yet." />
    </Card>
  )
}

function DiskBar({ size, free, media }: { size: number; free: number; media: string | null }) {
  const used = Math.max(0, size - free)
  const pct = size > 0 ? (used / size) * 100 : 0
  const kind = pct >= 90 ? 'bg-crit-dot' : pct >= 80 ? 'bg-warn-dot' : 'bg-primary'
  return (
    <div className="flex flex-col gap-1">
      <span>
        {formatBytesGb(free)} free of {formatBytesGb(size)}
        {media ? <span className="text-subtle"> · {media}</span> : null}
      </span>
      <div className="h-1.5 w-full max-w-48 overflow-hidden rounded-full bg-surface-3" role="meter" aria-valuenow={Math.round(pct)} aria-valuemin={0} aria-valuemax={100} aria-label={`${Math.round(pct)}% used`}>
        <div className={`h-full rounded-full ${kind}`} style={{ width: `${pct}%` }} />
      </div>
    </div>
  )
}

function NetworkTab({ d }: { d: DeviceDetail }) {
  const cols: Column<DeviceDetail['ips'][number]>[] = [
    { key: 'if', header: 'Interface', sort: (r) => r.interface, cell: (r) => r.interface },
    { key: 'ip', header: 'IP address', mono: true, sort: (r) => r.ip, cell: (r) => `${r.ip}/${r.prefix}` },
    { key: 'mac', header: 'MAC', mono: true, cell: (r) => r.mac ?? DASH },
    { key: 'gw', header: 'Gateway', mono: true, cell: (r) => r.gateway ?? DASH },
    { key: 'dhcp', header: 'Assigned', cell: (r) => (r.dhcp ? 'DHCP' : 'Static') },
  ]
  return (
    <Card>
      <CardHeader title="IP addresses" description="Every address on this device" />
      <DataTable
        rows={d.ips}
        columns={cols}
        rowKey={(r) => `${r.interface}-${r.ip}`}
        empty={<EmptyState title="No IP address list yet">{notReportedText(d, 'the list of IP addresses', '2 minutes')}</EmptyState>}
      />
    </Card>
  )
}

/** Empty-state text for a list the agent sends: why it is empty and what happens next. */
function notReportedText(d: DeviceDetail, what: string, every: string): string {
  const why = missingReason(d)
  const known = d.primary_ip ? ` Orbit only knows its main address, ${d.primary_ip}.` : ''
  if (why === 'Not reported yet') return `The Orbit agent sends ${what} every ${every}. It has not arrived yet (just installed, or an older agent).`
  if (why === 'Not reported (device is offline)') return `The device is offline, so ${what} has not arrived.`
  if (why === 'Needs the Orbit agent') return `${what[0].toUpperCase()}${what.slice(1)} comes from the Orbit agent, which is not installed on this device.${known}`
  return `Orbit does not collect ${what} for this kind of device.${known}`
}

function PortsTab({ d }: { d: DeviceDetail }) {
  const riskOf = riskByPortRow(d)
  const summary = riskyPortSummary(d.risky_ports)
  const cols: Column<DeviceDetail['open_ports'][number]>[] = [
    { key: 'proto', header: 'Protocol', sort: (r) => r.proto, cell: (r) => r.proto.toUpperCase() },
    { key: 'port', header: 'Port', align: 'right', mono: true, sort: (r) => r.port, cell: (r) => r.port },
    { key: 'addr', header: 'Listening on', mono: true, cell: (r) => r.address },
    { key: 'proc', header: 'Program', sort: (r) => r.process, cell: (r) => r.process ?? DASH },
    {
      key: 'risk',
      header: 'Risk',
      sort: (r) => {
        const risk = riskOf(r)
        return risk ? SEVERITY_ORDER[risk.severity] : null
      },
      cell: (r) => {
        const risk = riskOf(r)
        return risk ? <RiskBadge risk={risk} /> : <span className="text-subtle">{DASH}</span>
      },
    },
  ]
  return (
    <Card>
      <CardHeader title="Open ports" description="Listening ports and the program that owns each one" />
      <div className="flex flex-wrap items-center gap-2 border-b border-border px-4 py-2 text-sm">
        {d.open_ports.length === 0 ? (
          <span className="text-muted">Not checked yet</span>
        ) : summary.total === 0 ? (
          <span className="text-muted">No risky ports</span>
        ) : (
          <>
            <span className="font-medium text-text">
              {summary.total} risky {summary.total === 1 ? 'port' : 'ports'}
            </span>
            {summary.critical > 0 ? <StatusBadge status={{ kind: 'crit', label: `${summary.critical} critical` }} /> : null}
            {summary.warning > 0 ? <StatusBadge status={{ kind: 'warn', label: `${summary.warning} warning` }} /> : null}
            {summary.info > 0 ? <StatusBadge status={{ kind: 'info', label: `${summary.info} info` }} /> : null}
            <span className="text-xs text-subtle">Click a risk badge to see why and how to fix it.</span>
          </>
        )}
      </div>
      <DataTable
        rows={d.open_ports}
        columns={cols}
        rowKey={(r) => `${r.proto}-${r.address}-${r.port}`}
        initialSort={{ key: 'port', dir: 'asc' }}
        empty={<EmptyState title="No open port list yet">{notReportedText(d, 'the list of open ports', '5 minutes')}</EmptyState>}
      />
    </Card>
  )
}

function SoftwareTab({ d }: { d: DeviceDetail }) {
  const [q, setQ] = useState('')
  const rows = useMemo(() => {
    const s = q.trim().toLowerCase()
    return s ? d.software.filter((x) => `${x.name} ${x.publisher ?? ''}`.toLowerCase().includes(s)) : d.software
  }, [d.software, q])
  const cols: Column<DeviceDetail['software'][number]>[] = [
    { key: 'name', header: 'Name', sort: (r) => r.name, cell: (r) => <span className="text-text">{r.name}</span> },
    { key: 'ver', header: 'Version', mono: true, cell: (r) => r.version ?? DASH },
    { key: 'pub', header: 'Publisher', sort: (r) => r.publisher, cell: (r) => r.publisher ?? DASH, hideBelow: 'md' },
    {
      key: 'at',
      header: 'Installed',
      align: 'right',
      sort: (r) => (r.installed_on ? Date.parse(r.installed_on) : null),
      cell: (r) => (r.installed_on ? absoluteTime(r.installed_on).split(',')[0] : DASH),
    },
  ]
  return (
    <Card>
      <CardHeader
        title="Installed software"
        actions={
          <div className="relative w-64">
            <Search className="pointer-events-none absolute left-2.5 top-1/2 size-4 -translate-y-1/2 text-subtle" aria-hidden />
            <Input aria-label="Search software" placeholder="Search…" className="pl-8" value={q} onChange={(e) => setQ(e.target.value)} />
          </div>
        }
      />
      <DataTable
        rows={rows}
        columns={cols}
        rowKey={(r) => `${r.name}-${r.version}`}
        initialSort={{ key: 'name', dir: 'asc' }}
        empty={
          d.software.length > 0 ? (
            <EmptyState title="No software matches">Try another name or publisher.</EmptyState>
          ) : (
            <EmptyState title="No software list yet">{notReportedText(d, 'the list of installed software', '5 minutes')}</EmptyState>
          )
        }
      />
    </Card>
  )
}

export function SessionsTable({
  sessions,
  showServer = true,
  loading,
  emptyHint,
}: {
  sessions: RdpSession[] | undefined
  showServer?: boolean
  loading?: boolean
  /** One sentence under "No sessions": why the list is empty or what to try. */
  emptyHint?: string
}) {
  const navigate = useNavigate()
  const cols: Column<RdpSession>[] = [
    ...(showServer
      ? [
          {
            key: 'server',
            header: 'RDP server',
            mono: true,
            sort: (s: RdpSession) => s.server_name,
            cell: (s: RdpSession) => s.server_name,
          },
        ]
      : []),
    { key: 'user', header: 'User', sort: (s) => s.username, cell: (s) => <span className="font-medium">{s.username}</span> },
    { key: 'state', header: 'State', sort: (s) => s.state, cell: (s) => <StatusText status={sessionStatus[s.state]} /> },
    {
      key: 'from',
      header: 'Client PC',
      mono: true,
      sort: (s) => s.client_name,
      cell: (s) =>
        s.client_device_id ? (
          <Link
            to={`/devices/${s.client_device_id}`}
            onClick={(e) => e.stopPropagation()}
            className="text-link hover:underline"
          >
            {s.client_name}
          </Link>
        ) : s.client_name ? (
          s.client_name
        ) : (
          // Windows reports no client name for a session opened at the server itself (console).
          <span className="font-sans text-subtle">At the server</span>
        ),
    },
    {
      key: 'where',
      header: 'Branch → Room',
      sort: (s) => `${s.client_branch_name ?? ''} ${s.client_room_name ?? ''}`,
      cell: (s) =>
        s.client_branch_name ? (
          <span className="text-muted">
            {s.client_branch_name}
            {s.client_room_name ? <span className="text-subtle"> → </span> : null}
            {s.client_room_name ?? <span className="text-subtle"> (no room yet)</span>}
          </span>
        ) : (
          <span className="text-subtle">{s.client_device_id ? 'No room yet' : s.client_name ? 'PC not known to Orbit' : DASH}</span>
        ),
    },
    {
      key: 'apps',
      header: 'Running apps',
      cell: (s) => (
        <OverflowList
          items={processItems(s.processes)}
          noun={['app', 'apps']}
          title={`Apps of ${s.username} on ${s.server_name}`}
          empty={<span className="text-subtle">None reported</span>}
        />
      ),
      className: 'max-w-[320px]',
    },
    { key: 'ip', header: 'Client IP', mono: true, sort: (s) => s.client_ip, cell: (s) => s.client_ip ?? DASH, hideBelow: 'xl' },
    {
      key: 'since',
      header: 'Connected',
      align: 'right',
      sort: (s) => Date.parse(s.logon_at),
      cell: (s) => (
        <Tooltip content={absoluteTime(s.logon_at)}>
          <span className="text-muted">{s.ended_at ? absoluteTime(s.logon_at) : formatDuration((Date.now() - Date.parse(s.logon_at)) / 1000)}</span>
        </Tooltip>
      ),
    },
  ]
  return (
    <DataTable
      caption="RDP sessions"
      rows={sessions}
      loading={loading}
      columns={cols}
      rowKey={(s) => s.id}
      onRowClick={showServer ? (s) => navigate(`/devices/${s.server_id}`) : undefined}
      initialSort={{ key: 'since', dir: 'asc' }}
      empty={<EmptyState title="No sessions">{emptyHint}</EmptyState>}
    />
  )
}
