import { lazy, Suspense, useLayoutEffect, useMemo, useRef, useState, type CSSProperties } from 'react'
import { Link, useNavigate, useParams, useSearchParams } from 'react-router-dom'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { Download, Info, Pencil, Search, Trash2 } from 'lucide-react'
import { BackLink } from '@/components/back-link'
import { useDevice, useDeviceMetrics } from '@/lib/queries'
import { useAuth } from '@/lib/auth'
import { api } from '@/lib/api'
import { absoluteTime, daysAgo, formatBps, formatBytesGb, formatDuration, presentText, relativeTime, softwareVersion, DASH } from '@/lib/format'
import {
  deviceStatus,
  deviceTypeLabel,
  healthStatus,
  internetView,
  isKnownNonWindows,
  isLinux,
  isRdpOnly,
  LAN_ONLY_EXPECTED_HINT,
  missingReason,
  MONITORING_MISSING_HINT,
  NO_AGENT_HINT,
  osFamily,
  osFamilyLabel,
  sessionStatus,
} from '@/lib/status'
import { LINUX_CONTROLS_HINT } from '@/lib/linux'
import type { DeviceDetail, MetricRange, RdpSession } from '@/lib/types'
import { Card, CardBody, CardHeader } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { StatusBadge, StatusText } from '@/components/ui/status'
import { EmptyState, ErrorState, Freshness, KeyValue, Skeleton } from '@/components/ui/feedback'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { DataTable, type Column } from '@/components/ui/data-table'
import { Field, Input } from '@/components/ui/form'
import { Tooltip } from '@/components/ui/tooltip'
import { ConfirmDialog } from '@/components/ui/dialog'
import { useToast } from '@/components/ui/toast'
import { DeviceTypeIcon, Mono, NoAgentBadge } from '@/components/domain'
import { MetricChart, RangePicker } from '@/components/metric-chart'
import { RiskBadge, SecurityIssueList, SoftwareRiskBadge } from '@/components/security'
import { SEVERITY_ORDER } from '@/lib/security'
import { filterPortGroups, groupOpenPorts, portGroupSummary, reachLabel, riskRank, type PortGroup } from '@/lib/open-ports'
import { ACTIVATION_FIX, activationStatus, activationText, isPlaceholderSerial } from '@/lib/device-columns'
import { ServesBranchCard } from '@/components/serves-branch'
import { hasUsersView, processItems, sessionTimeText } from '@/lib/users'
import { PcName } from '@/components/pc-name'
import { clientPlaceText, noClientText, sharedPcHint, splitSessions } from '@/lib/rdp-hosts'
import { OverflowList } from '@/components/overflow-list'
import { DataUsageSection, DeviceSitesCard } from '@/components/data-usage'
import { UsersTab } from './device-users'
import { LogonHistory } from './logins'
import { SwitchPortLink, SwitchPortsTab } from './switch-ports'
import { ChangeTypeDialog, RenameDeviceDialog } from './locations-dialogs'
import { InstallAgentButton } from './install-agent-dialog'
import { RetiredNotice } from './device-retired'
import { PurgeDeviceDialog } from './device-purge-dialog'
import { canPurge } from '@/lib/device-purge'
import { PendingNotice } from './device-pending'
import { DeviceIdentityAlert } from '@/components/device-identity-alert'
import { DeviceControls } from '@/components/device-controls'
import { DeviceCategoryChip } from '@/components/device-category'
import { PlacementChip } from '@/components/placement-dialog'
import { RemoteLinkChip } from '@/components/remote-link-chip'
import { DashboardPcChip } from '@/components/dashboard-pc'
import { showsDashboardPc } from '@/lib/dashboard-pcs'
import { DeviceAssignmentCard } from '@/components/device-assignment-card'
import { AccessHistoryCard } from '@/components/access-history-card'
import { DiskHealthCard } from '@/components/disk-health-card'
import { WakeCard } from '@/components/wake-card'
import { OrbitDoctorCard } from '@/components/orbit-doctor-card'
import { DoorCard } from '@/components/door-card'
import { DeviceUninstallCard } from '@/components/device-uninstall-card'
import { RestrictionsCard } from '@/components/restrictions-card'
import { hasRestrictionsTab } from '@/lib/restrictions'
import { ActivityTab } from '@/components/pc-activity'
import { EventsTab } from '@/components/pc-events'
import { pcHardwareRows, pcSecurityRows } from '@/components/pc-hardware'
import { HelperTooOld } from '@/components/helper-too-old'
const PingTab = lazy(() => import('@/components/ping-tab').then((m) => ({ default: m.PingTab })))
import { UpdateToLatest } from '@/components/update-to-latest'
import { UpdateHold } from '@/components/update-hold'
import { orbitAvRows } from '@/components/orbit-av-rows'
import { AntivirusNotice } from '@/components/antivirus-notice'
import { linuxHardwareRows, linuxSecurityRows } from '@/components/linux-security'
import { hasPcDataTabs, monitorsCountText } from '@/lib/pc-data'
import { needsAgent } from '@/lib/install-agent'
import { ExportButton } from '@/components/export/export-button'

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
  // The address comes from the agent: keep one line, so it can't add its own settings (e.g. drive sharing).
  const safe = address.split(/[\r\n]/)[0].trim()
  const content = [`full address:s:${safe}`, 'prompt for credentials:i:1', 'administrative session:i:0', 'screen mode id:i:2'].join('\r\n')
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
  // ?tab=network opens the Network tab (links from "Top data users" and Internet usage: data used, sites).
  // ?tab=activity / ?tab=events open the agent 0.2.4 tabs (links from the work hours and app usage reports).
  // The Linux agent sends no orbit.activity / orbit.events (yet): no such tabs, never "needs agent 0.2.4" (a Windows version).
  const pcTabs = d ? !agentless && hasPcDataTabs(d) && d.os_family !== 'linux' : false
  // Phase 3: ?tab=restrictions opens the Restrictions tab (links from Control → Restrictions).
  const { can } = useAuth()
  const rxTab = d ? hasRestrictionsTab(d, can) : false
  const wanted = params.get('tab')
  const initialTab =
    wanted === 'users' && showUsers
      ? 'users'
      : wanted === 'network'
        ? 'network'
        : (wanted === 'activity' || wanted === 'events') && pcTabs
          ? wanted
          : wanted === 'restrictions' && rxTab
            ? 'restrictions'
            : 'overview'
  // Controlled, so links inside a tab (e.g. "3 users" on the Overview) can switch tabs.
  const [tab, setTab] = useState<string | null>(null)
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
      <BackLink fallback="/devices" fallbackLabel="Devices" />
      {!d ? (
        <div className="flex flex-col gap-3">
          <Skeleton className="h-7 w-64" />
          <Skeleton className="h-4 w-96" />
          <Skeleton className="mt-4 h-80 w-full" />
        </div>
      ) : (
        <Tabs
          value={tab ?? initialTab}
          onValueChange={setTab}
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
                {/* Services, not listeners: one port on IPv4, IPv6 and every network card counts once. */}
                Open ports <TabCount n={agentless ? null : groupOpenPorts(d).length || null} />
              </TabsTrigger>
              <TabsTrigger value="software">
                Software <TabCount n={agentless ? null : d.software.length || null} />
              </TabsTrigger>
              {d.type === 'rdp_server' || d.session_host || d.sessions.length > 0 || (d.session_history?.length ?? 0) > 0 || agentless ? (
                <TabsTrigger value="sessions">
                  RDP sessions <span className="text-xs text-subtle">{d.sessions.length}</span>
                </TabsTrigger>
              ) : null}
              {/* Windows logon history comes from the agent. */}
              {agentless ? null : <TabsTrigger value="logins">Logins</TabsTrigger>}
              {/* Agent 0.2.4: work hours / app usage, and USB drives, crashes and admin changes. */}
              {pcTabs ? <TabsTrigger value="activity">Activity</TabsTrigger> : null}
              {pcTabs ? <TabsTrigger value="events">Events</TabsTrigger> : null}
              <TabsTrigger value="ping">Ping</TabsTrigger>
              {rxTab ? <TabsTrigger value="restrictions">Restrictions</TabsTrigger> : null}
            </TabsList>
          </div>
            <DeviceIdentityAlert d={d} />
            <TabsContent value="overview" className="mt-4">
              {/* Alias, user, department, asset tag and the one-time consent (Orbit Setup, Phase 2b). */}
              <DeviceAssignmentCard d={d} />
              {agentless ? <AgentlessOverview d={d} /> : <OverviewTab d={d} onShowUsers={showUsers ? () => setTab('users') : undefined} />}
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
              {agentless ? <NoAgentCard title="Open ports" d={d} /> : <PortsTab d={d} />}
            </TabsContent>
            <TabsContent value="software" className="mt-4">
              {agentless ? <NoAgentCard title="Installed software" d={d} /> : <SoftwareTab d={d} />}
            </TabsContent>
            <TabsContent value="sessions" className="mt-4">
              <SessionsTab d={d} />
            </TabsContent>
            {agentless ? null : (
              <TabsContent value="logins" className="mt-4">
                <Card>
                  <LogonHistory deviceId={d.id} />
                </Card>
              </TabsContent>
            )}
            {pcTabs ? (
              <TabsContent value="activity" className="mt-4">
                <ActivityTab d={d} />
              </TabsContent>
            ) : null}
            {pcTabs ? (
              <TabsContent value="events" className="mt-4">
                <EventsTab d={d} />
              </TabsContent>
            ) : null}
            {/* Ping, port check and trace route from the Orbit server or from the PC. Loaded when the tab opens. */}
            <TabsContent value="ping" className="mt-4">
              <Suspense fallback={<Skeleton className="h-64 w-full" />}>
                <PingTab d={d} />
              </Suspense>
            </TabsContent>
            {/* Phase 3: required vs actual restrictions, unlocks, exceptions, drift history. */}
            {rxTab ? (
              <TabsContent value="restrictions" className="mt-4">
                <RestrictionsCard d={d} />
              </TabsContent>
            ) : null}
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

/** Windows-only KeyValue rows: kept unless the device runs another OS that Orbit knows of. */
function windowsRows(d: DeviceDetail, rows: [string, React.ReactNode, boolean?][]): [string, React.ReactNode, boolean?][] {
  return isKnownNonWindows(presentText(d.os.name) ?? d.os_name) ? [] : rows
}

function Header({ d, asOf, onRefresh, refreshing }: { d: DeviceDetail; asOf: string | null; onRefresh: () => void; refreshing: boolean }) {
  const { can, isSuperAdmin } = useAuth()
  const navigate = useNavigate()
  const qc = useQueryClient()
  const toast = useToast()
  const [confirm, setConfirm] = useState(false)
  const [purging, setPurging] = useState(false)
  const [editing, setEditing] = useState(false)
  const [retireReason, setRetireReason] = useState('')
  const refreshLists = () => {
    void qc.invalidateQueries({ queryKey: ['devices'] })
    void qc.invalidateQueries({ queryKey: ['tree'] })
    void qc.invalidateQueries({ queryKey: ['overview'] })
    void qc.invalidateQueries({ queryKey: ['security'] })
  }
  const retire = useMutation({
    mutationFn: () => api.retireDevice(d.id, retireReason),
    onSuccess: () => {
      // Request 120: a misclick can be undone for a minute; the device comes back as it was (room and all).
      const id = d.id
      const name = d.hostname
      toast.success(`${name} retired`, {
        durationMs: 60_000,
        action: {
          label: 'Undo',
          onClick: () => {
            api
              .undoRetire(id)
              .then(() => {
                toast.success(`${name} is back`)
                refreshLists()
                void qc.invalidateQueries({ queryKey: ['device', id] })
                navigate(`/devices/${id}`)
              })
              .catch((e: unknown) => toast.error(e instanceof Error ? e.message : 'Could not undo the retire'))
          },
        },
      })
      refreshLists()
      navigate('/devices')
    },
    onError: (e) => toast.error(e instanceof Error ? e.message : 'Could not retire the device'),
  })
  // A shared PC runs Windows Server, so RDP doesn't log off the person at the desk: "Open RDP" is safe there too.
  // So is a "PC" that runs Windows Server and hosts other people's sessions (the backend then sends its address).
  // A Linux device has no Remote Desktop: its way in is the Remote button (MeshCentral's desktop / terminal).
  const linux = isLinux(d)
  const family = osFamily(d)
  const isServer =
    !linux &&
    (d.type === 'server' || d.type === 'rdp_server' || d.type === 'shared_pc' || (!!d.session_host && !!d.remote.rdp_address))
  const rdpAddress = d.remote.rdp_address ?? d.primary_ip
  // Several people logged in: one name would be an arbitrary pick that changes between reloads.
  const userCount = d.users_totals ? (d.users?.length ?? 0) : 0
  const inet = internetView(d)
  // A retired device (opened from an old event, audit entry or bookmark) is read-only here.
  const retired = d.state === 'retired'
  const canChange = can('devices.manage') && !d.view_only && !retired

  return (
    <div className="flex flex-wrap items-start justify-between gap-4">
      <div className="min-w-0">
        <div className="flex flex-wrap items-center gap-2">
          <DeviceTypeIcon type={d.type} className="size-5" />
          {/* Phase 2b: the alias from Orbit Setup is the big name; the Windows name stays next to it, inside the
              heading, so the page is still found by the PC's Windows name. */}
          {presentText(d.alias) ? (
            <h1 className="flex flex-wrap items-baseline gap-x-2">
              <span className="text-xl font-semibold">{d.alias}</span>
              <span className="font-mono text-sm font-normal text-muted">
                <span className="sr-only">{linux ? 'Host name: ' : 'Windows name: '}</span>
                {d.hostname}
              </span>
            </h1>
          ) : (
            <h1 className="font-mono text-xl font-semibold">{d.hostname}</h1>
          )}
          {/* "Retired" (neutral) instead of the last online state; a retired device has no live internet or health. */}
          {!retired && d.monitoring_missing ? (
            <Tooltip content={MONITORING_MISSING_HINT}>
              <span className="inline-flex">
                <StatusBadge status={deviceStatus(d)} />
              </span>
            </Tooltip>
          ) : (
            <StatusBadge status={deviceStatus(d)} />
          )}
          {/* The OS, for Linux devices (Windows is the default here and needs no badge). */}
          {family === 'linux' ? <StatusBadge status={{ kind: 'info', label: osFamilyLabel.linux }} /> : null}
          {isRdpOnly(d) ? (
            <NoAgentBadge />
          ) : retired ? null : (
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
              {/* PC placement: in its room / wrong room / wrong role (shown once checked); a click opens the details. */}
              {d.state === 'approved' ? <PlacementChip deviceId={d.id} /> : null}
              {/* Remote control should work here but doesn't: why, and "Repair remote control" (T7). */}
              {d.state === 'approved' ? <RemoteLinkChip d={d} /> : null}
              {/* Request 152: Dashboard PC (Ready / Waiting / Failed), only while it is on. */}
              <DashboardPcChip d={d} />
            </>
          )}
          {/* What the PC is used for (Admin › Categories); a click changes it (devices.manage). */}
          {retired ? null : <DeviceCategoryChip d={d} />}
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
          {userCount > 1 ? ` · ${userCount} users logged in` : d.logged_in_user ? ` · ${d.logged_in_user}` : ''}
          {d.view_only ? (
            <Tooltip content="You see this server because it serves your branch. You can't change it.">
              <span className="ml-2 align-middle">
                <StatusBadge status={{ kind: 'info', label: 'View only' }} />
              </span>
            </Tooltip>
          ) : null}
        </p>
        {/* Why the Windows-only controls (screenshot, message, Windows updates, software install) are missing. */}
        {linux && !retired && d.state === 'approved' ? (
          <p className="mt-1 max-w-3xl text-xs text-subtle">{LINUX_CONTROLS_HINT}</p>
        ) : null}
      </div>
      <div className="flex flex-wrap items-center gap-2 max-sm:[&_button]:min-h-11">
        <Freshness asOf={asOf} onRefresh={onRefresh} refreshing={refreshing} />
        <ExportButton page="device" params={{ id: d.id }} />
        {/* PCs Orbit knows without the agent (RDP sessions, network scan, added by hand): help install it. */}
        {needsAgent(d) && !d.view_only && !retired ? <InstallAgentButton target={d} /> : null}
        {isServer && rdpAddress && can('remote.control') ? (
          <Tooltip content="Downloads a Remote Desktop (mstsc) file for this server">
            <Button icon={<Download />} onClick={() => downloadRdp(rdpAddress, d.hostname)}>
              Open RDP
            </Button>
          </Tooltip>
        ) : null}
        {/* Remote session, screenshot and power (each hides itself without the right or for devices it can't serve). */}
        {!retired && d.state === 'approved' ? <DeviceControls d={d} /> : null}
        {canChange ? (
          <Button icon={<Pencil />} onClick={() => setEditing(true)}>
            Edit
          </Button>
        ) : null}
        {canChange ? (
          <Button variant="danger" icon={<Trash2 />} onClick={() => setConfirm(true)}>
            Retire
          </Button>
        ) : null}
        {canPurge(d, isSuperAdmin) ? (
          <Button variant="danger" icon={<Trash2 />} onClick={() => setPurging(true)}>
            Delete for good…
          </Button>
        ) : null}
      </div>
      {purging ? <PurgeDeviceDialog device={d} onClose={() => setPurging(false)} /> : null}
      {retired ? <RetiredNotice d={d} /> : null}
      {d.state === 'pending' ? <PendingNotice rdpOnly={isRdpOnly(d)} target={d} /> : null}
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
        onOpenChange={(v) => {
          setConfirm(v)
          if (!v) setRetireReason('')
        }}
        title={`Retire ${d.hostname}?`}
        body={
          <div className="flex flex-col gap-3">
            <p>
              The device is removed from the list and its history is kept. If its agent reports again after being offline
              (reinstalled, or the PC is switched on again), it comes back under Pending. To remove it for good, uninstall
              the agent first. You can undo this for a minute.
            </p>
            <Field label="Reason (optional)" help="Saved in the audit log and the device's history.">
              {(p) => (
                <Input
                  {...p}
                  maxLength={300}
                  placeholder="e.g. PC replaced, sent for repair"
                  value={retireReason}
                  onChange={(e) => setRetireReason(e.target.value)}
                />
              )}
            </Field>
          </div>
        }
        confirmLabel="Retire device"
        loading={retire.isPending}
        onConfirm={() => retire.mutate()}
      />
    </div>
  )
}

/** "3 users" (opens the Users tab) when several people are logged in, else the one user, "No one" or why unknown. */
function LoggedInValue({ d, onShowUsers, missing }: { d: DeviceDetail; onShowUsers?: () => void; missing: React.ReactNode }) {
  const users = d.users_totals ? (d.users ?? []) : null
  if (users && users.length > 1) {
    const label = `${users.length} users`
    return onShowUsers ? (
      <button type="button" onClick={onShowUsers} className="text-link hover:underline">
        {label}
      </button>
    ) : (
      <span>{label}</span>
    )
  }
  if (users && users.length === 1) return <span>{users[0].domain ? `${users[0].domain}\\${users[0].username}` : users[0].username}</span>
  if (users && users.length === 0) return <Missing>No one</Missing>
  return <>{d.logged_in_user ?? missing}</>
}

/**
 * A "PC" that looks like a shared PC (Windows Server, desktop chassis, several users): says so and offers the type
 * change (devices.manage only). Nothing changes by itself.
 */
function SharedPcHint({ d }: { d: DeviceDetail }) {
  const { can } = useAuth()
  const qc = useQueryClient()
  const [open, setOpen] = useState(false)
  const reason = sharedPcHint(d)
  if (!reason || !can('devices.manage') || d.view_only || d.state === 'retired') return null
  return (
    <div className="flex flex-wrap items-center gap-x-3 gap-y-1 rounded-lg border border-border bg-info-soft px-4 py-2.5 text-sm text-info xl:col-span-3">
      <Info className="size-4 shrink-0" aria-hidden />
      <span className="min-w-0 flex-1">Looks like a Shared PC ({reason}).</span>
      <Button size="sm" onClick={() => setOpen(true)}>
        Change type
      </Button>
      {open ? (
        <ChangeTypeDialog
          devices={[d]}
          initialType="shared_pc"
          onClose={() => setOpen(false)}
          onDone={() => {
            void qc.invalidateQueries({ queryKey: ['device', d.id] })
            void qc.invalidateQueries({ queryKey: ['devices'] })
            void qc.invalidateQueries({ queryKey: ['overview'] })
            void qc.invalidateQueries({ queryKey: ['rdp-servers'] })
            void qc.invalidateQueries({ queryKey: ['security'] })
          }}
        />
      ) : null}
    </div>
  )
}

function OverviewTab({ d, onShowUsers }: { d: DeviceDetail; onShowUsers?: () => void }) {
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
  // Linux devices (lib/linux.ts): Linux rows instead of antivirus, Windows Update, BitLocker, screen lock, Windows Firewall.
  const linux = isLinux(d)
  const checked = linux ? !!(d.security.linux_updates || d.security.linux_firewall || d.security.luks) : !!(av || wu)

  return (
    // items-start: each column keeps its own height (no empty stretched card).
    // The Usage card stays in view under the pinned tabs while the right-hand cards scroll.
    <div className="grid grid-cols-1 items-start gap-5 xl:grid-cols-3">
      <SharedPcHint d={d} />
      {/* Request 139: another antivirus on this PC may block PC Helper. */}
      <AntivirusNotice d={d} />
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

      <div className="flex flex-col gap-5">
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
                ['Logged in', <LoggedInValue key="li" d={d} onShowUsers={onShowUsers} missing={nobody ? <Missing>No one</Missing> : miss} />],
                [
                  'Agent',
                  d.agent_version ? (
                    // Request 146: "Update to latest" when this PC runs an older PC Helper than new installs get.
                    <span className="inline-flex flex-wrap items-center gap-x-3 gap-y-1">
                      <span className="font-mono">{d.agent_version}</span>
                      <UpdateToLatest d={d} />
                      <UpdateHold d={d} />
                    </span>
                  ) : (
                    <Missing>{d.discovered_by && d.discovered_by !== 'agent' ? 'No Orbit agent' : 'Version not reported yet'}</Missing>
                  ),
                ],
              ]}
            />
          </CardBody>
        </Card>
        <Card>
          <CardHeader title="Hardware" description={monitorsCountText(d.monitors_count) || undefined} />
          <CardBody>
            <HelperTooOld d={d} features={['pc_hardware']} />
            <KeyValue
              items={[
                ...(hw.manufacturer || d.type !== 'switch' ? [['Brand', hw.manufacturer || miss] as [string, React.ReactNode]] : []),
                ['Model', hw.model || d.switch?.model || miss],
                ['CPU', hw.cpu ? `${hw.cpu}${hw.cpu_cores ? ` · ${hw.cpu_cores} cores` : ''}` : miss],
                ['RAM', hw.ram_gb ? formatBytesGb(hw.ram_gb) : miss],
                ['Serial', <SerialValue key="serial" bios={hw.bios_serial} serial={d.serial} missing={miss} />],
                ...(hw.chassis ? [['Chassis', CHASSIS_LABEL[hw.chassis] ?? hw.chassis] as [string, React.ReactNode]] : []),
                ...(hw.disks.length === 0 && d.type !== 'switch' ? [['Disks', miss] as [string, React.ReactNode]] : []),
                ...hw.disks.map(
                  (disk): [string, React.ReactNode] => [
                    `Disk ${disk.name}`,
                    <DiskBar key={disk.name} size={disk.size_gb} free={disk.free_gb} media={disk.media} />,
                  ],
                ),
                // Agent 0.2.4: cable or Wi-Fi, monitors, keyboard and mouse, printers (Linux: only what it sent).
                ...(linux ? linuxHardwareRows(d) : pcHardwareRows(d)),
              ]}
            />
          </CardBody>
        </Card>
        <DiskHealthCard d={d} />
        <Card>
          <CardHeader
            title="Security issues"
            description={d.security_issues.length > 0 ? `${d.security_issues.length} found` : undefined}
          />
          <CardBody>
            {/* "No issues found" only when the checks had data to look at. */}
            {d.security_issues.length === 0 && !checked ? (
              <p className="text-sm text-subtle">
                {why !== 'Not reported yet'
                  ? why
                  : linux
                    ? 'Not checked yet: the agent sends update, firewall and disk encryption status every 5 minutes.'
                    : 'Not checked yet: the agent sends antivirus and update status every 5 minutes.'}
              </p>
            ) : (
              <SecurityIssueList issues={d.security_issues} />
            )}
          </CardBody>
        </Card>
        <Card>
          <CardHeader title="Software & security" />
          <CardBody>
            <HelperTooOld d={d} features={['windows_activation', 'security_status']} />
            <KeyValue
              items={[
                // Linux names carry their version ("Ubuntu 24.04.1 LTS"): no second "24.04".
                [
                  'OS',
                  [d.os.name, linux && d.os.version && (d.os.name ?? '').includes(d.os.version) ? null : d.os.version]
                    .filter(Boolean)
                    .join(' ') || miss,
                ],
                // An empty build ("" from the agent) says why, like every other row; a known non-Windows OS (the
                // Orbit server's Linux VM) has no Windows build or activation, so those rows are left out.
                ...windowsRows(d, [
                  ['Build', presentText(d.os.build) ?? miss, !!presentText(d.os.build)],
                  ['Windows activation', d.windows_activation ? <ActivationValue a={d.windows_activation} /> : miss],
                ]),
                // Linux: updates, firewall, LUKS, sudo members (components/linux-security.tsx).
                ...(linux ? linuxSecurityRows(d) : []),
                // Windows only, up to the closing "as" below: antivirus, Windows Update and the agent 0.2.4 rows.
                ...(linux ? [] : ([[
                  'Antivirus',
                  av ? (
                    <span className="flex flex-wrap items-center gap-1.5">
                      {av.name}
                      <StatusBadge status={av.enabled ? { kind: 'ok', label: 'On' } : { kind: 'crit', label: 'Off' }} />
                      {!av.up_to_date ? <StatusBadge status={{ kind: 'warn', label: 'Antivirus outdated' }} /> : null}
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
                        {/* Same words as the "updates pending" issue: today / yesterday / N days ago. */}
                        {wu.last_installed_at ? (
                          <span title={absoluteTime(wu.last_installed_at)}>last installed {daysAgo(wu.last_installed_at)}</span>
                        ) : (
                          'last install date not reported'
                        )}
                      </span>
                    </span>
                  ) : (
                    miss
                  ),
                ],
                // Agent 0.2.4: disk encryption, local admins, screen lock, Windows Firewall.
                ...pcSecurityRows(d),
                // T11: Orbit on Windows Security's allowed list, other antivirus, antivirus actions on Orbit files.
                ...orbitAvRows(d),
                ] as [string, React.ReactNode, boolean?][])),
                // Request 152: Dashboard PC (the Orbit names + the Orbit certificate); a click turns it on or off.
                ...(showsDashboardPc(d) ? ([['Dashboard PC', <DashboardPcChip key="dpc" d={d} always />]] as [string, React.ReactNode][]) : []),
                ['Notes', d.notes ?? <Missing>None</Missing>],
              ]}
            />
          </CardBody>
        </Card>
        {/* The less-used cards sit last, under a quiet label (UI tidy-up): the summary cards above come first. */}
        <p className="-mb-2 mt-1 px-1 text-sm text-muted">More about this device</p>
        {/* Can Orbit wake it again after a Sleep (T10): the reason, the checks and "Fix wake settings". */}
        <WakeCard d={d} />
        {/* Request 142: what PC Helper's own repair task (Orbit Doctor, 0.7.3+) checked and repaired. */}
        <OrbitDoctorCard d={d} />
        {/* Request 147: "PC Helper removed (by, reason, time)" and the one-time uninstall code. */}
        <DeviceUninstallCard d={d} />
        <DoorCard d={d} />
        {/* Every request to join and every decision on it (install code name, versions, who, when), kept for good.
            In this column, so the pinned Usage card stays in view down to the end of the page. */}
        <AccessHistoryCard d={d} />
      </div>
    </div>
  )
}

/** Overview for a PC Orbit knows only from RDP session data (no agent). */
function AgentlessOverview({ d }: { d: DeviceDetail }) {
  const last = d.sessions[0] ?? d.session_history?.[0]
  return (
    <div className="grid grid-cols-1 items-start gap-5 xl:grid-cols-3">
      <div className="flex flex-col gap-5 xl:col-span-2">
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
                [
                  'RDP host',
                  last ? (
                    <Link key="srv" to={`/devices/${last.server_id}`} className="text-link hover:underline">
                      {last.server_name}
                    </Link>
                  ) : (
                    DASH
                  ),
                  true,
                ],
                ['Notes', d.notes ?? DASH],
              ]}
            />
          </CardBody>
        </Card>
        <SessionHistoryCard sessions={d.session_history ?? []} />
        <AccessHistoryCard d={d} />
      </div>
      <NoAgentCard title="Hardware & software" d={d} />
    </div>
  )
}

function NoAgentCard({ title, d }: { title: string; d: DeviceDetail }) {
  return (
    <Card>
      <CardHeader title={title} />
      <EmptyState
        icon={<Info />}
        title="No Orbit agent on this PC"
        action={d.view_only || d.state === 'retired' ? undefined : <InstallAgentButton target={d} variant="primary" />}
      >
        {NO_AGENT_HINT} Until then Orbit knows it only from the RDP servers' session data.
      </EmptyState>
    </Card>
  )
}

function SessionHistoryCard({
  sessions,
  deviceId,
  emptyHint = 'No ended RDP sessions from this PC are recorded yet.',
}: {
  sessions: RdpSession[]
  /** On an RDP host: its own sessions need no "RDP server" column (shown only when some ran elsewhere). */
  deviceId?: number
  emptyHint?: string
}) {
  const showServer = deviceId === undefined || sessions.some((s) => s.server_id !== deviceId)
  return (
    <Card>
      <CardHeader title="Session history" description={sessions.length > 0 ? `Last ${sessions.length} ended sessions` : undefined} />
      <SessionsTable sessions={sessions} showServer={showServer} emptyHint={emptyHint} />
    </Card>
  )
}

/**
 * The RDP sessions tab. On an RDP host (RDP server, shared PC, a PC others work on over Remote Desktop): the
 * sessions on this machine, then the ones this PC opened elsewhere (if any), then the history of both.
 * On any other PC: the sessions it opened on RDP servers, and their history.
 */
function SessionsTab({ d }: { d: DeviceDetail }) {
  const host = d.type === 'rdp_server' || !!d.session_host
  const { hosted, opened } = splitSessions(d.id, d.sessions)
  const history = d.session_history ?? []
  if (!host)
    return (
      <div className="flex flex-col gap-4">
        <Card>
          <CardHeader title="Connected now" />
          <SessionsTable sessions={d.sessions} emptyHint="This PC has no open RDP session right now." />
        </Card>
        <SessionHistoryCard sessions={history} />
      </div>
    )
  const what = d.type === 'rdp_server' ? 'this server' : 'this machine'
  return (
    <div className="flex flex-col gap-4">
      <Card>
        <CardHeader
          title={`Sessions on ${what}`}
          description={d.type === 'rdp_server' ? undefined : 'People working on this machine over Remote Desktop, and at its console'}
        />
        <SessionsTable
          sessions={hosted}
          showServer={false}
          emptyHint={d.online === 'offline' ? `The ${d.type === 'rdp_server' ? 'server' : 'machine'} is offline.` : `No one is connected to ${what} right now.`}
        />
      </Card>
      {opened.length > 0 ? (
        <Card>
          <CardHeader title="Opened from this machine" description="Its own sessions on other RDP hosts" />
          <SessionsTable sessions={opened} />
        </Card>
      ) : null}
      <SessionHistoryCard sessions={history} deviceId={d.id} emptyHint={`No ended RDP sessions on ${what} are recorded yet.`} />
    </div>
  )
}

/**
 * The BIOS serial, or, when the maker left a filler such as "Default string", Orbit's device ID (system UUID or
 * board serial) with a note, so the row never shows a meaningless value.
 */
function SerialValue({ bios, serial, missing }: { bios: string | null; serial: string | null; missing: React.ReactNode }) {
  if (bios && !isPlaceholderSerial(bios)) return <Mono>{bios}</Mono>
  if (serial && !isPlaceholderSerial(serial)) {
    if (!bios) return <Mono>{serial}</Mono> // added by hand, or no inventory yet: the serial Orbit has
    return (
      <span className="flex flex-col">
        <Mono>{serial}</Mono>
        <span className="text-xs text-subtle">Serial number not set by the maker; this is the device ID Orbit uses instead.</span>
      </span>
    )
  }
  return bios ? <Missing>Not set by the maker</Missing> : <>{missing}</>
}

/** Windows activation on the device page: status (+ licence type), the key's last 5 characters, and a fix hint. */
function ActivationValue({ a }: { a: NonNullable<DeviceDetail['windows_activation']> }) {
  const notActivated = a.status === 'unlicensed' || a.status === 'notification' || a.status === 'grace'
  return (
    <span className="flex flex-col gap-1">
      <span className="flex flex-wrap items-center gap-1.5">
        <StatusBadge status={{ kind: activationStatus[a.status].kind, label: activationText(a) }} />
        {a.status !== 'licensed' && a.channel ? <span className="text-xs text-subtle">{a.channel}</span> : null}
        {a.partial_key ? <span className="text-xs text-subtle">key ends in <Mono>{a.partial_key}</Mono></span> : null}
      </span>
      {notActivated ? <span className="text-xs text-muted">{ACTIVATION_FIX}</span> : null}
      {a.status === 'unknown' ? (
        <span className="text-xs text-subtle">The agent could not read the licence status. It tries again every hour.</span>
      ) : null}
    </span>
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
    <div className="flex flex-col gap-4">
      <Card>
        <CardHeader title="IP addresses" description="Every address on this device" />
        <DataTable
          rows={d.ips}
          columns={cols}
          rowKey={(r) => `${r.interface}-${r.ip}`}
          empty={<EmptyState title="No IP address list yet">{notReportedText(d, 'the list of IP addresses', '2 minutes')}</EmptyState>}
        />
      </Card>
      {/* Data used per network card (agent counters) and per site (firewall logs): components/data-usage.tsx */}
      <DataUsageSection d={d} />
      <DeviceSitesCard d={d} />
    </div>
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

const SEVERITY_CHIPS = [
  { severity: 'critical', kind: 'crit' },
  { severity: 'warning', kind: 'warn' },
  { severity: 'info', kind: 'info' },
] as const

/** "0.0.0.0 and ::" → "All addresses"; a few NIC addresses are listed, more open a list. */
function ReachCell({ g }: { g: PortGroup }) {
  if (g.reach !== 'some') {
    return (
      <span className="text-muted" title={g.addresses.join(', ')}>
        {reachLabel(g)}
      </span>
    )
  }
  return (
    <OverflowList
      items={g.addresses.map((a) => ({ key: a, label: a }))}
      shown={2}
      mono
      noun={['address', 'addresses']}
      title={`Port ${g.port} listens on`}
    />
  )
}

function PortsTab({ d }: { d: DeviceDetail }) {
  const groups = useMemo(() => groupOpenPorts(d), [d])
  const summary = portGroupSummary(groups)
  const [severity, setSeverity] = useState<'critical' | 'warning' | 'info' | null>(null)
  const rows = filterPortGroups(groups, severity)
  const cols: Column<PortGroup>[] = [
    { key: 'proto', header: 'Protocol', sort: (g) => g.proto, cell: (g) => g.proto.toUpperCase() },
    { key: 'port', header: 'Port', align: 'right', mono: true, sort: (g) => g.port, cell: (g) => g.port },
    { key: 'proc', header: 'Program', sort: (g) => g.process, cell: (g) => g.process ?? DASH },
    { key: 'addr', header: 'Listening on', sort: (g) => reachLabel(g), cell: (g) => <ReachCell g={g} />, className: 'max-w-[320px]' },
    {
      key: 'risk',
      header: 'Risk',
      // Risky first (critical → warning → info), then everything else; rows arrive sorted by port inside each.
      sort: (g) => riskRank(g),
      cell: (g) => (g.risk ? <RiskBadge risk={{ ...g.risk, address: reachLabel(g) }} /> : DASH),
    },
  ]
  return (
    <Card>
      <CardHeader title="Open ports" description="Listening services and the program that owns each one. One row per port and program, on every address it listens on." />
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
            {/* Each count filters the list to that severity; click again to show all. */}
            {SEVERITY_CHIPS.filter((c) => summary[c.severity] > 0).map((c) => (
              <button
                key={c.severity}
                type="button"
                aria-pressed={severity === c.severity}
                onClick={() => setSeverity(severity === c.severity ? null : c.severity)}
                className="rounded-sm outline-offset-2 aria-pressed:ring-2 aria-pressed:ring-[var(--ring)]"
              >
                <span className="sr-only">Show only </span>
                <StatusBadge status={{ kind: c.kind, label: `${summary[c.severity]} ${c.severity}` }} />
              </button>
            ))}
            {severity ? (
              <Button size="sm" variant="ghost" onClick={() => setSeverity(null)}>
                Show all {groups.length}
              </Button>
            ) : (
              <span className="text-xs text-subtle">Click a count to show only those, or a risk badge for why and how to fix it.</span>
            )}
          </>
        )}
      </div>
      <DataTable
        caption="Open ports"
        rows={rows}
        columns={cols}
        rowKey={(g) => g.key}
        initialSort={{ key: 'risk', dir: 'asc' }}
        empty={<EmptyState title="No open port list yet">{notReportedText(d, 'the list of open ports', '5 minutes')}</EmptyState>}
      />
    </Card>
  )
}

function VersionText({ v }: { v: string | null }) {
  const ver = softwareVersion(v)
  if (!ver.isDate) return <>{ver.text}</>
  // Some installers (e.g. Mesh Agent) write a date-time as the version: show it as a date.
  return (
    <span className="font-sans" title={`Version as reported: ${v}`}>
      {ver.text}
    </span>
  )
}

function SoftwareTab({ d }: { d: DeviceDetail }) {
  const [q, setQ] = useState('')
  const risks = useMemo(() => new Map((d.risky_software ?? []).map((r) => [r.name, r])), [d.risky_software])
  const rows = useMemo(() => {
    const s = q.trim().toLowerCase()
    const list = s ? d.software.filter((x) => `${x.name} ${x.publisher ?? ''}`.toLowerCase().includes(s)) : d.software
    // By name, so rows with the same risk rank stay alphabetical when the table sorts risky programs first.
    return [...list].sort((a, b) => a.name.localeCompare(b.name))
  }, [d.software, q])
  const riskySummary = d.risky_software ?? []
  const cols: Column<DeviceDetail['software'][number]>[] = [
    // Long names ("Microsoft Visual C++ 2015-2022 Redistributable (x64) - 14.38…") wrap; version and publisher are
    // cut with "…" (full text on hover), so the table fits its card at 1440 px.
    {
      key: 'name',
      header: 'Name',
      sort: (r) => r.name,
      className: 'whitespace-normal',
      cell: (r) => <span className="block min-w-48 break-words text-text">{r.name}</span>,
    },
    {
      key: 'ver',
      header: 'Version',
      mono: true,
      cell: (r) => (
        <span className="block max-w-40 truncate" title={r.version ?? undefined}>
          <VersionText v={r.version} />
        </span>
      ),
    },
    {
      key: 'risk',
      header: 'Risk',
      sort: (r) => {
        const risk = risks.get(r.name)
        return risk ? SEVERITY_ORDER[risk.severity] : 3
      },
      cell: (r) => {
        const risk = risks.get(r.name)
        return risk ? <SoftwareRiskBadge risk={risk} /> : DASH
      },
    },
    {
      key: 'pub',
      header: 'Publisher',
      sort: (r) => r.publisher,
      cell: (r) =>
        presentText(r.publisher) ? (
          <span className="block max-w-56 truncate" title={r.publisher ?? undefined}>
            {r.publisher}
          </span>
        ) : (
          DASH
        ),
      hideBelow: 'md',
    },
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
      {riskySummary.length > 0 ? (
        <p className="flex flex-wrap items-center gap-x-2 gap-y-1 border-b border-border px-4 py-2 text-sm">
          <span className="font-medium text-text">
            {riskySummary.length} risky {riskySummary.length === 1 ? 'program' : 'programs'}:
          </span>
          <span className="text-muted">{riskySummary.map((r) => r.rule).join(', ')}</span>
          <span className="text-xs text-subtle">Listed first. Click a risk badge for why and how to fix it.</span>
        </p>
      ) : null}
      <DataTable
        caption="Installed software"
        rows={rows}
        columns={cols}
        rowKey={(r) => `${r.name}-${r.version}`}
        initialSort={{ key: 'risk', dir: 'asc' }}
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
            header: 'RDP host',
            mono: true,
            sort: (s: RdpSession) => s.server_name,
            cell: (s: RdpSession) => (
              <Link to={`/devices/${s.server_id}`} onClick={(e) => e.stopPropagation()} className="text-link hover:underline">
                {s.server_name}
              </Link>
            ),
          },
        ]
      : []),
    { key: 'user', header: 'User', sort: (s) => s.username, cell: (s) => <span className="font-medium">{s.username}</span> },
    {
      key: 'state',
      header: 'State',
      sort: (s) => s.state,
      cell: (s) => {
        // Request 108: "Connected for ..." (active / idle, next to the idle time) or "Last used ..." (disconnected).
        const time = s.ended_at ? null : sessionTimeText(s)
        const idle = s.state === 'idle' && s.idle_seconds ? `idle ${formatDuration(s.idle_seconds)}` : null
        const sub = [time, idle].filter(Boolean).join(' · ')
        return (
          <div className="leading-tight">
            <StatusText status={sessionStatus[s.state]} />
            {sub ? <div className="text-xs text-subtle">{sub}</div> : null}
          </div>
        )
      },
    },
    {
      key: 'from',
      header: 'Client PC',
      mono: true,
      sort: (s) => s.client_name,
      cell: (s) =>
        s.client_device_id ? (
          <PcName name={s.client_name ?? ''} user={s.client_user_name}>
            <Link
              to={`/devices/${s.client_device_id}`}
              onClick={(e) => e.stopPropagation()}
              className="text-link hover:underline"
            >
              {s.client_name}
            </Link>
          </PcName>
        ) : s.client_name ? (
          s.client_name
        ) : (
          // No client name: the console of the host itself, or a disconnected session (Windows drops the name).
          <span className="font-sans text-subtle">{noClientText(s)}</span>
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
          <span className="text-subtle">{clientPlaceText(s) ?? DASH}</span>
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
      // A row opens the session's client PC when it has one, else its server (the links in the cells stay).
      onRowClick={showServer ? (s) => navigate(`/devices/${s.client_device_id ?? s.server_id}`) : undefined}
      initialSort={{ key: 'since', dir: 'asc' }}
      empty={<EmptyState title="No sessions">{emptyHint}</EmptyState>}
    />
  )
}
