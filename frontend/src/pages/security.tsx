import { useMemo, useRef } from 'react'
import { useNavigate, useSearchParams } from 'react-router-dom'
import { BrickWall, HardDrive, KeyRound, Lock, Plug, RefreshCw, Search, ShieldAlert, ShieldCheck, UserCog, X } from 'lucide-react'
import { useSecurity } from '@/lib/queries'
import {
  ACTIVATION_LINK,
  filterIssues,
  issueKindLabel,
  NOT_REPORTED_LINK,
  securityTiles,
  severityFilterLabel,
  SEVERITY_ORDER,
  type KindFilter,
  type SeverityFilter,
  type StatusTile,
} from '@/lib/security'
import type { FleetIssue, SecurityFleet, SecurityIssueKind } from '@/lib/types'
import { Card, CardHeader } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { PcName, PcUserLine } from '@/components/pc-name'
import { DataTable, type Column } from '@/components/ui/data-table'
import { EmptyState, ErrorState, Freshness, PageHeader } from '@/components/ui/feedback'
import { Input, NativeSelect } from '@/components/ui/form'
import { StatTile, type StatPart } from '@/components/ui/stat-tile'
import { Mono } from '@/components/domain'
import { SeverityBadge } from '@/components/security'
import { DiskHealthSection } from '@/components/disk-health-card'
import { RestrictionsTile } from '@/components/restrictions-card'
import { ExportButton } from '@/components/export/export-button'

type PortGroup = SecurityFleet['risky_ports'][number]

const SEVERITIES: SeverityFilter[] = ['actionable', 'all', 'critical', 'warning', 'info']
const KINDS: SecurityIssueKind[] = [
  'antivirus_off',
  'antivirus_outdated',
  'updates_pending',
  'windows_not_activated',
  'risky_port',
  'risky_software',
  'disk_low',
  'disk_not_encrypted',
  'screen_lock_off',
  'firewall_off',
  'too_many_admins',
  'restriction_drift',
]

/** The parts of a security-status tile: good, then the two kinds of "no answer" (hidden when 0). */
function statusParts(t: StatusTile, good: string): StatPart[] {
  return [
    { kind: 'ok', label: good, value: t.good },
    { kind: 'unknown', label: 'not reported (agent 0.2.4)', value: t.notReported },
    { kind: 'unknown', label: 'could not read', value: t.unknown },
  ]
}

function readSeverity(v: string | null): SeverityFilter {
  return SEVERITIES.includes(v as SeverityFilter) ? (v as SeverityFilter) : 'actionable'
}

function readKind(v: string | null): KindFilter {
  return v === 'antivirus' || KINDS.includes(v as SecurityIssueKind) ? (v as KindFilter) : ''
}

export function SecurityPage() {
  const q = useSecurity()
  const data = q.data
  const navigate = useNavigate()
  const [params, setParams] = useSearchParams()
  const issuesRef = useRef<HTMLDivElement>(null)

  const severity = readSeverity(params.get('severity'))
  const kind = readKind(params.get('kind'))
  const portParam = Number(params.get('port'))
  const port = Number.isInteger(portParam) && portParam > 0 ? portParam : null
  const search = params.get('q') ?? ''

  function update(next: Record<string, string | null>) {
    // Live URL, not `params` from the last render, so quick successive filter changes don't undo each other.
    const p = new URLSearchParams(window.location.search)
    for (const [k, v] of Object.entries(next)) {
      if (v === null || v === '') p.delete(k)
      else p.set(k, v)
    }
    setParams(p, { replace: true })
  }

  const tiles = data ? securityTiles(data) : null
  const issues = useMemo(
    () => (data ? filterIssues(data.issues, { severity, kind, port, q: search }) : undefined),
    [data, severity, kind, port, search],
  )
  const portName = port !== null ? data?.risky_ports.find((g) => g.port === port)?.name : undefined

  function showPort(g: PortGroup) {
    update({ port: String(g.port), kind: 'risky_port', severity: 'all' })
    issuesRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' })
  }

  // Narrow card: the protocol sits next to the port and long service names wrap, so the severity badge always fits.
  const portCols: Column<PortGroup>[] = [
    {
      key: 'port',
      header: 'Port',
      align: 'right',
      mono: true,
      sort: (g) => g.port,
      cell: (g) => (
        <span>
          {g.port}
          <span className="ml-1 font-sans text-xs text-subtle">{g.proto.toUpperCase()}</span>
        </span>
      ),
    },
    {
      key: 'name',
      header: 'Service',
      sort: (g) => g.name,
      className: 'min-w-[112px] whitespace-normal',
      cell: (g) => <span className="text-text">{g.name}</span>,
    },
    {
      key: 'sev',
      header: 'Severity',
      sort: (g) => SEVERITY_ORDER[g.severity],
      cell: (g) => <SeverityBadge severity={g.severity} />,
    },
    { key: 'count', header: 'Devices', align: 'right', sort: (g) => g.device_count, cell: (g) => g.device_count },
  ]

  // Issue takes the width; Device and Branch stay narrow (cut with "…", full text on hover). Phones: Device and
  // Severity go into the Issue cell, so each row reads like a card and nothing sits past the edge (QA 2026-10-04).
  const issueCols: Column<FleetIssue>[] = [
    {
      key: 'host',
      header: 'Device',
      mono: true,
      sort: (i) => i.hostname,
      cell: (i) => (
        <PcName name={i.hostname} user={i.user_name}>
          <span className="block max-w-[9rem] truncate font-medium text-text" title={i.hostname}>
            {i.hostname}
          </span>
        </PcName>
      ),
      hideBelow: 'sm',
    },
    {
      key: 'where',
      header: 'Branch → Room',
      sort: (i) => `${i.branch_name ?? ''} ${i.room_name ?? ''}`,
      hideBelow: 'md',
      cell: (i) =>
        i.branch_name ? (
          <span className="block max-w-[9rem] truncate text-muted" title={[i.branch_name, i.room_name].filter(Boolean).join(' → ')}>
            {i.branch_name}
            {i.room_name ? <span className="text-subtle"> → </span> : null}
            {i.room_name}
          </span>
        ) : (
          <span className="text-subtle">No room yet</span>
        ),
    },
    {
      key: 'sev',
      header: 'Severity',
      sort: (i) => SEVERITY_ORDER[i.severity],
      cell: (i) => <SeverityBadge severity={i.severity} />,
      hideBelow: 'sm',
    },
    {
      key: 'title',
      header: 'Issue',
      sort: (i) => i.title,
      fill: true,
      // The detail (why + how to fix) sits under the title and wraps: a separate column was squeezed and cut off.
      className: 'min-w-[200px] whitespace-normal',
      cell: (i) => (
        <span className="flex flex-col gap-0.5 py-0.5">
          <span className="flex flex-wrap items-center gap-x-2 gap-y-1 sm:hidden">
            <span className="font-mono text-[12.5px] font-medium text-text">{i.hostname}</span>
            <SeverityBadge severity={i.severity} />
          </span>
          <PcUserLine user={i.user_name} className="sm:hidden" />
          <span className="text-text">{i.title}</span>
          <span className="text-xs text-muted">{i.detail}</span>
        </span>
      ),
    },
  ]

  return (
    <div className="mx-auto max-w-[1600px]">
      <PageHeader
        title="Security"
        description={
          tiles && tiles.linux > 0
            ? `Antivirus, Windows Update, Windows activation, disk encryption, screen lock, firewall, local admins, risky open ports, risky software and low disk space on every PC and server. The ${tiles.linux} Linux ${tiles.linux === 1 ? 'device counts' : 'devices count'} only where the check applies (package updates, LUKS, firewall, sudo members, ports, software, disks).`
            : 'Antivirus, Windows Update, Windows activation, disk encryption, screen lock, Windows Firewall, local admins, risky open ports, risky software and low disk space on every PC and server.'
        }
        actions={
          <>
            <Freshness asOf={data?.as_of} onRefresh={() => void q.refetch()} refreshing={q.isFetching} />
            <ExportButton page="security" params={{ severity, kind, port, q: search }} />
          </>
        }
      />

      {q.isError && !data ? (
        <Card>
          <ErrorState error={q.error} onRetry={() => void q.refetch()} />
        </Card>
      ) : (
        <>
          {/* One quiet card for the key numbers (hairlines between them, not a box each), as on the Overview. */}
          <Card className="overflow-hidden">
          <div className="-mb-px -mr-px grid grid-cols-2 lg:grid-cols-3 xl:grid-cols-5">
            <StatTile
              label="Devices with issues"
              icon={<ShieldAlert />}
              flat
              loading={!tiles}
              value={tiles?.withIssues}
              of={tiles?.devices}
              to="/security?severity=actionable"
              parts={
                tiles
                  ? [
                      { kind: 'crit', label: 'critical', value: tiles.critical },
                      { kind: 'warn', label: 'warning', value: tiles.warning },
                    ]
                  : undefined
              }
            />
            <StatTile
              label="Antivirus off or outdated"
              icon={<ShieldCheck />}
              flat
              loading={!tiles}
              value={tiles?.antivirusBad}
              of={tiles?.windowsDevices}
              to="/security?kind=antivirus"
              parts={
                tiles
                  ? [
                      { kind: 'crit', label: 'off', value: tiles.antivirusOff },
                      { kind: 'warn', label: 'outdated', value: tiles.antivirusOutdated },
                      { kind: 'unknown', label: 'not reported', value: tiles.antivirusUnknown, to: NOT_REPORTED_LINK.antivirus },
                    ]
                  : undefined
              }
            />
            <StatTile
              label="Updates pending"
              icon={<RefreshCw />}
              flat
              loading={!tiles}
              value={tiles?.updatesPending}
              of={tiles?.devices}
              to="/security?kind=updates_pending"
              parts={
                tiles
                  ? [
                      { kind: 'ok', label: 'up to date', value: tiles.updatesUpToDate },
                      { kind: 'unknown', label: 'not reported', value: tiles.updatesUnknown, to: NOT_REPORTED_LINK.updates },
                    ]
                  : undefined
              }
            />
            <StatTile
              label="Windows not activated"
              icon={<KeyRound />}
              flat
              loading={!tiles}
              value={tiles?.activationBad}
              of={tiles?.windowsDevices}
              to={ACTIVATION_LINK.notActivated}
              parts={
                tiles
                  ? [
                      { kind: 'ok', label: 'activated', value: tiles.activationOk },
                      { kind: 'unknown', label: 'not reported', value: tiles.activationUnknown, to: ACTIVATION_LINK.notReported },
                    ]
                  : undefined
              }
            />
            <StatTile
              label="Devices with risky ports"
              icon={<Plug />}
              flat
              loading={!tiles}
              value={tiles?.riskyPortDevices}
              to="/security?kind=risky_port"
              parts={
                tiles
                  ? [
                      { kind: 'crit', label: 'critical', value: tiles.riskyPortCritical },
                      { kind: 'warn', label: 'warning', value: tiles.riskyPortWarning },
                    ]
                  : undefined
              }
            />
            {/* Security status from agent 0.2.4: an older backend sends no counts, then these tiles are left out. */}
            {!tiles || tiles.status ? (
              <>
                <StatTile
                  label="Disk not encrypted"
                  icon={<HardDrive />}
                  flat
                  loading={!tiles}
                  value={tiles?.status?.encryption.bad}
                  of={tiles?.devices}
                  to="/security?kind=disk_not_encrypted&severity=all"
                  parts={tiles?.status ? statusParts(tiles.status.encryption, 'encrypted') : undefined}
                />
                <StatTile
                  label="Screen lock off or too long"
                  icon={<Lock />}
                  flat
                  loading={!tiles}
                  value={tiles?.status?.screenLock.bad}
                  of={tiles?.windowsDevices}
                  to="/security?kind=screen_lock_off&severity=all"
                  parts={
                    tiles?.status
                      ? [
                          { kind: 'warn', label: 'off', value: tiles.status.screenLock.off },
                          { kind: 'warn', label: `over ${tiles.status.screenLock.maxMinutes} min`, value: tiles.status.screenLock.long },
                          ...statusParts(tiles.status.screenLock, 'OK'),
                        ]
                      : undefined
                  }
                />
                <StatTile
                  label={tiles && tiles.linux > 0 ? 'Firewall off' : 'Windows Firewall off'}
                  icon={<BrickWall />}
                  flat
                  loading={!tiles}
                  value={tiles?.status?.firewall.bad}
                  of={tiles?.devices}
                  to="/security?kind=firewall_off&severity=all"
                  parts={tiles?.status ? statusParts(tiles.status.firewall, 'on') : undefined}
                />
                <StatTile
                  label={`More than ${tiles?.status?.admins.limit ?? 2} local admins`}
                  icon={<UserCog />}
                  flat
                  loading={!tiles}
                  value={tiles?.status?.admins.bad}
                  of={tiles?.devices}
                  to="/security?kind=too_many_admins&severity=all"
                  parts={tiles?.status ? statusParts(tiles.status.admins, 'OK') : undefined}
                />
              </>
            ) : null}
            {/* Phase 3: "Restrictions: N of M PCs compliant" (an older backend sends no counts: no tile). */}
            {!data || data.restrictions ? <RestrictionsTile counts={data?.restrictions ?? undefined} flat /> : null}
          </div>
          </Card>

          <div className="mt-4 grid grid-cols-1 gap-4 xl:grid-cols-[minmax(0,2fr)_minmax(0,3fr)]">
            <Card className="self-start">
              <CardHeader title="Risky ports" description="Open ports that other machines can reach. Click a row to see the devices." />
              <DataTable
                caption="Risky ports"
                rows={data?.risky_ports}
                loading={q.isLoading}
                columns={portCols}
                rowKey={(g) => `${g.port}-${g.name}`}
                selectedKey={port !== null && portName ? `${port}-${portName}` : null}
                onRowClick={showPort}
                initialSort={{ key: 'sev', dir: 'asc' }}
                empty={
                  data?.totals.devices === 0 ? (
                    <EmptyState title="Not checked yet">No PC or server has sent its open ports yet.</EmptyState>
                  ) : (
                    <EmptyState icon={<ShieldCheck />} title="No risky ports found" />
                  )
                }
              />
            </Card>

            <div ref={issuesRef} className="scroll-mt-4">
              <Card>
                <CardHeader
                  title="Issues"
                  description={issues ? `${issues.length} shown of ${data?.issues.length ?? 0}` : undefined}
                />
                <div className="flex flex-wrap items-center gap-2 border-b border-border p-3">
                  <div className="relative min-w-[180px] flex-1">
                    <Search className="pointer-events-none absolute left-2.5 top-1/2 size-4 -translate-y-1/2 text-subtle" aria-hidden />
                    <Input
                      aria-label="Search issues"
                      placeholder="Device or issue…"
                      className="pl-8"
                      value={search}
                      onChange={(e) => update({ q: e.target.value })}
                    />
                  </div>
                  <NativeSelect
                    aria-label="Severity"
                    className="w-48"
                    value={severity}
                    onChange={(e) => update({ severity: e.target.value === 'actionable' ? null : e.target.value })}
                  >
                    {SEVERITIES.map((s) => (
                      <option key={s} value={s}>
                        {severityFilterLabel[s]}
                      </option>
                    ))}
                  </NativeSelect>
                  <NativeSelect
                    aria-label="Issue type"
                    className="w-52"
                    value={kind}
                    onChange={(e) => update({ kind: e.target.value, port: e.target.value === 'risky_port' ? String(port ?? '') : null })}
                  >
                    <option value="">All issue types</option>
                    <option value="antivirus">Antivirus (off or outdated)</option>
                    {KINDS.map((k) => (
                      <option key={k} value={k}>
                        {issueKindLabel[k]}
                      </option>
                    ))}
                  </NativeSelect>
                  {port !== null ? (
                    <Button size="sm" variant="secondary" icon={<X />} onClick={() => update({ port: null })}>
                      <span className="sr-only">Clear filter: </span>
                      Port {port}
                      {portName ? ` · ${portName}` : ''}
                    </Button>
                  ) : null}
                </div>
                <DataTable
                  caption="Security issues"
                  rows={issues}
                  loading={q.isLoading}
                  columns={issueCols}
                  rowKey={(i) => `${i.device_id}-${i.kind}-${i.port ?? ''}-${i.title}`}
                  onRowClick={(i) => navigate(`/devices/${i.device_id}`)}
                  initialSort={{ key: 'sev', dir: 'asc' }}
                  empty={
                    data && data.totals.devices === 0 ? (
                      <EmptyState icon={<ShieldCheck />} title="No PCs or servers have reported yet">
                        The checks run on every PC and server with the Orbit agent. Results appear here a few minutes after
                        the first devices are approved.
                      </EmptyState>
                    ) : data && data.issues.length === 0 ? (
                      <EmptyState icon={<ShieldCheck />} title="No security issues found">
                        Every PC and server passed the antivirus, update, activation, encryption, screen lock, firewall,
                        admin account, port, software and disk checks.
                      </EmptyState>
                    ) : (
                      <EmptyState title="No issues match these filters">Try a different severity or issue type.</EmptyState>
                    )
                  }
                />
              </Card>
            </div>
          </div>
          <DiskHealthSection />
          {data ? (
            <p className="mt-3 text-xs text-subtle">
              Checked {data.totals.devices} PCs and servers. <Mono>127.0.0.1</Mono> and <Mono>::1</Mono> listeners are not counted as risky.
            </p>
          ) : null}
        </>
      )}
    </div>
  )
}
