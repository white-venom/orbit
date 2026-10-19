// Reports → Compliance (Phase 2b step F): one report for the yearly SEBI cyber audit. Asset list, Windows patches,
// antivirus, disk encryption, local admin accounts, screen lock, Windows Firewall, Windows activation, logins and
// failed logins of the last 30 days, risky open ports, devices that stopped reporting and (Phase 3) the restriction
// compliance per PC. As tiles and tables here, printable (Print / Save as PDF, always in the light theme, without the
// menu), and as an Excel file. Right: reports.compliance; super admins see every device, staff their branches (the
// report header says which). Linux devices get their own rules (packages, LUKS, their firewall, sudo); the
// Windows-only checks say "Not applicable (Linux)", and the labels name both systems only when Linux devices exist.
import { useEffect, useState, type ReactNode } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useNavigate } from 'react-router-dom'
import {
  AppWindow,
  BrickWall,
  Download,
  FileCheck,
  HardDrive,
  KeyRound,
  Lock,
  LogIn,
  Pencil,
  Plug,
  Printer,
  RefreshCw,
  ShieldBan,
  ShieldCheck,
  Unplug,
  UserCog,
} from 'lucide-react'
import { absoluteTime, daysAgo } from '@/lib/format'
import {
  COMPLIANCE_EXCEL_URL,
  complianceProblems,
  complianceText,
  getCompliance,
  placeText,
  setFirmName,
  type Compliance,
  type ComplianceDevice,
  type ComplianceRestrictionDevice,
} from '@/lib/reports'
import { DEVICE_STATE_FILTERS, deviceStateView } from '@/lib/restrictions'
import { deviceTypeLabel, type StatusKind } from '@/lib/status'
import { brandLabel } from '@/lib/device-columns'
import { makerAndModel } from '@/lib/pc-data'
import { PcUserLine } from '@/components/pc-name'
import { Button } from '@/components/ui/button'
import { Card, CardHeader } from '@/components/ui/card'
import { DataTable, type Column } from '@/components/ui/data-table'
import { Dialog } from '@/components/ui/dialog'
import { EmptyState, ErrorState, PageHeader, Skeleton } from '@/components/ui/feedback'
import { Field, Input } from '@/components/ui/form'
import { StatTile } from '@/components/ui/stat-tile'
import { StatusBadge } from '@/components/ui/status'
import { useToast } from '@/components/ui/toast'
import { DownloadLink } from '@/components/report-filters'
import { ExportButton } from '@/components/export/export-button'

const ALL_ROWS = 100_000 // print every row: no paging on this page
const LOGIN_ROWS = 100

// Printing: no menu or top bar, the page grows to its full height, cards don't split, and the light theme.
const PRINT_CSS = `
@media print {
  @page { size: A4 landscape; margin: 10mm; }
  html, body, #root { height: auto !important; }
  body { background: var(--surface) !important; }
  aside, body header, [data-print-hide] { display: none !important; }
  main { overflow: visible !important; padding: 0 !important; }
  [data-print-block] { break-inside: avoid; }
  [data-print-section] { break-inside: auto; margin-top: 12px; }
  table { font-size: 11px; }
  a { color: inherit !important; text-decoration: none !important; }
}`

function usePrintInLightTheme() {
  useEffect(() => {
    const root = document.documentElement
    let before: string | null = null
    const onBefore = () => {
      before = root.getAttribute('data-theme')
      root.setAttribute('data-theme', 'light')
    }
    const onAfter = () => {
      if (before) root.setAttribute('data-theme', before)
      before = null
    }
    window.addEventListener('beforeprint', onBefore)
    window.addEventListener('afterprint', onAfter)
    return () => {
      window.removeEventListener('beforeprint', onBefore)
      window.removeEventListener('afterprint', onAfter)
    }
  }, [])
}

const where = (d: { branch_name: string | null; room_name: string | null }) => <span className="text-muted">{placeText(d)}</span>
const host = (d: { hostname: string; alias: string | null; user_name?: string | null }) => (
  <span className="flex flex-col">
    <span className="font-mono text-[12.5px] font-medium text-text">{d.hostname}</span>
    <PcUserLine user={d.user_name} />
    {d.alias ? <span className="text-xs text-subtle">{d.alias}</span> : null}
  </span>
)
const hostCol: Column<ComplianceDevice> = { key: 'host', header: 'Device', sort: (d) => d.hostname, cell: host }
const whereCol: Column<ComplianceDevice> = {
  key: 'where',
  header: 'Branch → Room',
  hideBelow: 'md',
  sort: (d) => placeText(d),
  cell: where,
}
const isLinux = (d: ComplianceDevice) => d.os_family === 'linux'

function Section({
  title,
  description,
  count,
  children,
}: {
  title: string
  description: string
  count: number
  children: ReactNode
}) {
  return (
    <Card data-print-section>
      <CardHeader title={title} description={`${description} · ${count} ${count === 1 ? 'device' : 'devices'}`} />
      {children}
    </Card>
  )
}

function Nothing({ children }: { children: ReactNode }) {
  return (
    <EmptyState icon={<ShieldCheck />} title="Nothing to fix" className="py-6">
      {children}
    </EmptyState>
  )
}

function FirmNameDialog({ current, onClose }: { current: string; onClose: () => void }) {
  const qc = useQueryClient()
  const toast = useToast()
  const [name, setName] = useState(current)
  const [error, setError] = useState<string | null>(null)
  const save = useMutation({
    mutationFn: () => setFirmName(name),
    onSuccess: (r) => {
      void qc.invalidateQueries({ queryKey: ['report-compliance'] })
      toast.success(r.firm_name ? `Reports now show ${r.firm_name}` : 'The firm name is removed from reports')
      onClose()
    },
    onError: (e) => setError(e instanceof Error ? e.message : 'Something went wrong'),
  })
  return (
    <Dialog
      open
      onOpenChange={(v) => (!v ? onClose() : undefined)}
      title="Firm name on reports"
      description="Shown at the top of the compliance report and in its Excel file."
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="primary" onClick={() => save.mutate()} loading={save.isPending}>
            Save
          </Button>
        </>
      }
    >
      <Field label="Firm name" help="Leave empty to show only “Orbit compliance report”." error={error}>
        {(p) => <Input {...p} value={name} maxLength={120} onChange={(e) => setName(e.target.value)} />}
      </Field>
    </Dialog>
  )
}

function ReportHeader({ data, onEdit }: { data: Compliance; onEdit?: () => void }) {
  return (
    <Card className="mb-4 p-4" data-print-block>
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <p className="text-xs font-medium uppercase tracking-[0.04em] text-muted">Compliance report</p>
          <p className="text-lg font-semibold text-text">{data.firm_name || 'Orbit'}</p>
        </div>
        {onEdit ? (
          <Button size="sm" variant="ghost" icon={<Pencil />} onClick={onEdit} data-print-hide>
            Firm name
          </Button>
        ) : null}
      </div>
      <dl className="mt-3 grid grid-cols-1 gap-x-6 gap-y-1 text-sm sm:grid-cols-2 lg:grid-cols-4">
        <div>
          <dt className="text-muted">Generated</dt>
          <dd className="text-text">{absoluteTime(data.as_of)} IST</dd>
        </div>
        <div>
          <dt className="text-muted">Generated by</dt>
          <dd className="text-text">{data.generated_by}</dd>
        </div>
        <div>
          <dt className="text-muted">Scope</dt>
          <dd className="text-text">{data.scope}</dd>
        </div>
        <div>
          <dt className="text-muted">Covers</dt>
          <dd className="text-text">
            {data.summary.devices} PCs and servers with the Orbit agent; logins of the last {data.login_days} days
          </dd>
        </div>
      </dl>
    </Card>
  )
}

function stateBadge(kind: StatusKind, label: string) {
  return <StatusBadge status={{ kind, label }} />
}

export function CompliancePage() {
  usePrintInLightTheme()
  const navigate = useNavigate()
  const q = useQuery({ queryKey: ['report-compliance'], queryFn: getCompliance, staleTime: 60_000 })
  const [editing, setEditing] = useState(false)
  const data = q.data
  const s = data?.summary
  const problems = data ? complianceProblems(data.devices) : null
  const open = (d: { id: number }) => navigate(`/devices/${d.id}`)
  // Linux devices in the report: the labels that cover both systems say so (a Windows-only fleet reads as before).
  const linux = (s?.linux ?? 0) > 0
  const osHeader = linux ? 'Operating system' : 'Windows'
  const rx = data?.restrictions ?? null

  const patchCols: Column<ComplianceDevice>[] = [
    hostCol,
    whereCol,
    {
      key: 'os',
      header: osHeader,
      hideBelow: 'lg',
      sort: (d) => d.os_name,
      cell: (d) => (
        <span className="text-muted">
          {d.os_name ?? '—'}
          {d.os_build ? <span className="ml-1 font-mono text-xs text-subtle">{d.os_build}</span> : null}
        </span>
      ),
    },
    { key: 'pending', header: 'Pending', align: 'right', sortDescFirst: true, sort: (d) => d.updates.pending, cell: (d) => d.updates.pending ?? '—' },
    {
      key: 'last',
      header: 'Last installed',
      sort: (d) => d.updates.last_installed_at,
      cell: (d) => (d.updates.last_installed_at ? daysAgo(d.updates.last_installed_at) : <span className="text-subtle">Not known</span>),
    },
    {
      key: 'state',
      header: 'Status',
      sort: (d) => d.updates.state,
      cell: (d) => stateBadge(d.updates.state === 'overdue' ? 'crit' : 'warn', complianceText.updates[d.updates.state]),
    },
  ]
  const avCols: Column<ComplianceDevice>[] = [
    hostCol,
    whereCol,
    { key: 'name', header: 'Antivirus', sort: (d) => d.antivirus.name, cell: (d) => d.antivirus.name ?? '—' },
    {
      key: 'state',
      header: 'Status',
      sort: (d) => d.antivirus.state,
      cell: (d) => stateBadge(d.antivirus.state === 'off' ? 'crit' : 'warn', complianceText.antivirus[d.antivirus.state]),
    },
  ]
  const encCols: Column<ComplianceDevice>[] = [
    hostCol,
    whereCol,
    { key: 'type', header: 'Type', hideBelow: 'md', sort: (d) => d.type, cell: (d) => deviceTypeLabel[d.type] ?? d.type },
    {
      key: 'drives',
      header: 'Drives',
      className: 'whitespace-normal',
      cell: (d) =>
        d.encryption.volumes.length ? (
          <span className="text-muted">
            {d.encryption.volumes.map((v) => `${v.drive} ${v.protection === 'on' ? 'on' : v.protection === 'off' ? 'off' : '?'}`).join(', ')}
          </span>
        ) : (
          <span className="text-subtle">{isLinux(d) ? 'No LUKS volume reported' : 'No BitLocker on this Windows'}</span>
        ),
    },
    { key: 'state', header: 'Status', cell: () => stateBadge('warn', complianceText.encryption.off) },
  ]
  const adminCols: Column<ComplianceDevice>[] = [
    hostCol,
    whereCol,
    { key: 'count', header: 'Accounts', align: 'right', sortDescFirst: true, sort: (d) => d.local_admins.count, cell: (d) => d.local_admins.count ?? '—' },
    {
      key: 'members',
      header: 'Members of Administrators',
      className: 'min-w-[200px] whitespace-normal',
      cell: (d) => <span className="text-muted">{d.local_admins.members.map((m) => m.name).join(', ')}</span>,
    },
  ]
  const lockCols: Column<ComplianceDevice>[] = [
    hostCol,
    whereCol,
    {
      key: 'lock',
      header: 'Screen lock',
      sort: (d) => d.screen_lock.state,
      cell: (d) =>
        d.screen_lock.state === 'off'
          ? stateBadge('warn', 'Off')
          : d.screen_lock.state === 'long'
            ? stateBadge('warn', `After ${d.screen_lock.minutes ?? '?'} min`)
            : <span className="text-muted">{complianceText.lock[d.screen_lock.state]}</span>,
    },
    {
      key: 'fw',
      header: linux ? 'Firewall' : 'Windows Firewall',
      sort: (d) => d.firewall.state,
      cell: (d) =>
        d.firewall.state === 'off' && isLinux(d) ? (
          stateBadge('warn', d.firewall.tool ? `Off (${d.firewall.tool})` : 'Off')
        ) : d.firewall.state === 'off' ? (
          stateBadge('warn', `Off: ${d.firewall.off_profiles.map((p) => p.charAt(0).toUpperCase() + p.slice(1)).join(', ')}`)
        ) : (
          <span className="text-muted">{complianceText.firewall[d.firewall.state]}</span>
        ),
    },
  ]
  const portCols: Column<ComplianceDevice>[] = [
    hostCol,
    whereCol,
    {
      key: 'ports',
      header: 'Open ports',
      className: 'min-w-[220px] whitespace-normal',
      sort: (d) => d.risky_ports.length,
      cell: (d) => (
        <span className="flex flex-wrap gap-1.5 py-0.5">
          {d.risky_ports.map((p) => (
            <StatusBadge
              key={`${p.port}-${p.name}`}
              status={{ kind: p.severity === 'critical' ? 'crit' : 'warn', label: `${p.port} ${p.name}` }}
            />
          ))}
        </span>
      ),
    },
  ]
  const silentCols: Column<ComplianceDevice>[] = [
    hostCol,
    whereCol,
    {
      key: 'seen',
      header: 'Last seen',
      sort: (d) => d.last_seen_at,
      cell: (d) => (d.last_seen_at ? absoluteTime(d.last_seen_at) : <span className="text-subtle">Never</span>),
    },
    { key: 'agent', header: 'Agent', hideBelow: 'md', mono: true, cell: (d) => d.agent_version ?? '—' },
  ]
  type LoginRow = Compliance['logins'][number]
  const loginCols: Column<LoginRow>[] = [
    { key: 'host', header: 'Device', mono: true, sort: (r) => r.hostname, cell: (r) => r.hostname },
    { key: 'user', header: 'User', sort: (r) => r.username.toLowerCase(), cell: (r) => r.username },
    { key: 'logins', header: 'Logins', align: 'right', sortDescFirst: true, sort: (r) => r.logins, cell: (r) => r.logins },
    {
      key: 'failed',
      header: 'Failed logins',
      align: 'right',
      sortDescFirst: true,
      sort: (r) => r.failed,
      cell: (r) => (r.failed > 0 ? <span className="font-medium text-warn">{r.failed}</span> : 0),
    },
    {
      key: 'last',
      header: 'Last login',
      hideBelow: 'md',
      sort: (r) => r.last_login_at,
      cell: (r) => (r.last_login_at ? absoluteTime(r.last_login_at) : '—'),
    },
  ]
  // The asset list fits its card at 1440 px and on A4 (print / PDF): long values wrap (place, make and model,
  // Windows) and long serials are cut with "…" (full serial on hover and in the Excel file). QA 2026-10-04.
  const assetCols: Column<ComplianceDevice>[] = [
    hostCol,
    { key: 'type', header: 'Type', className: 'whitespace-normal', sort: (d) => d.type, cell: (d) => deviceTypeLabel[d.type] ?? d.type },
    { ...whereCol, className: 'min-w-[7rem] whitespace-normal' },
    {
      key: 'user',
      header: 'User',
      hideBelow: 'lg',
      sort: (d) => d.assigned_user,
      cell: (d) => (
        <span className="flex flex-col">
          <span>{d.assigned_user ?? '—'}</span>
          {d.department ? <span className="text-xs text-subtle">{d.department}</span> : null}
        </span>
      ),
    },
    { key: 'tag', header: 'Asset tag', hideBelow: 'lg', mono: true, sort: (d) => d.asset_tag, cell: (d) => d.asset_tag ?? '—' },
    {
      key: 'serial',
      header: 'Serial',
      hideBelow: 'xl',
      mono: true,
      sort: (d) => d.serial,
      cell: (d) => (
        <span className="block max-w-[8rem] truncate" title={d.serial}>
          {d.serial}
        </span>
      ),
    },
    {
      key: 'model',
      header: 'Make and model',
      hideBelow: 'xl',
      className: 'min-w-[8rem] whitespace-normal',
      sort: (d) => makerAndModel(brandLabel(d.manufacturer), d.model),
      // "HP" + "HP ProDesk 600 G3" → "HP ProDesk 600 G3"; "Gigabyte Technology Co., Ltd." → "Gigabyte".
      cell: (d) => makerAndModel(brandLabel(d.manufacturer), d.model) || '—',
    },
    { key: 'os', header: osHeader, hideBelow: 'md', className: 'min-w-[7rem] whitespace-normal', sort: (d) => d.os_name, cell: (d) => d.os_name ?? '—' },
    { key: 'ip', header: 'IP', hideBelow: 'lg', mono: true, cell: (d) => d.ips[0] ?? '—' },
  ]
  // Phase 3: restriction compliance per PC (the same states as Control → Restrictions), worst first.
  const rxCols: Column<ComplianceRestrictionDevice>[] = [
    { key: 'host', header: 'Device', sort: (d) => d.hostname, cell: host },
    { key: 'where', header: 'Branch → Room', hideBelow: 'md', className: 'whitespace-normal', sort: (d) => placeText(d), cell: where },
    { key: 'profile', header: 'Profile', hideBelow: 'lg', className: 'whitespace-normal', sort: (d) => d.profile, cell: (d) => d.profile ?? '—' },
    {
      key: 'state',
      header: 'State',
      className: 'min-w-[9rem] whitespace-normal',
      sort: (d) => DEVICE_STATE_FILTERS.indexOf(d.state),
      cell: (d) => (
        <span className="flex flex-col items-start gap-0.5 py-0.5">
          <StatusBadge status={deviceStateView[d.state] ?? { kind: 'unknown', label: d.state }} />
          {d.drifting.length || d.silent_since ? (
            <span className="text-xs text-subtle">
              {[...d.drifting, ...(d.silent_since ? ['stopped reporting since then'] : [])].join('; ')}
            </span>
          ) : null}
        </span>
      ),
    },
    {
      key: 'drifts',
      header: `Drifts, ${rx?.drift_days ?? 30} days`,
      align: 'right',
      sortDescFirst: true,
      sort: (d) => d.drift_count,
      cell: (d) => (d.drift_count > 0 ? <span className="font-medium text-warn">{d.drift_count}</span> : 0),
    },
    {
      key: 'unlocks',
      header: 'Unlocked now',
      hideBelow: 'md',
      className: 'whitespace-normal',
      sort: (d) => d.active_unlocks.length,
      cell: (d) =>
        d.active_unlocks.length ? (
          <span className="flex flex-col">
            {d.active_unlocks.map((u) => (
              <span key={u.setting}>
                {u.setting_label} <span className="text-subtle">until {absoluteTime(u.until)}</span>
              </span>
            ))}
          </span>
        ) : (
          <span className="text-subtle">—</span>
        ),
    },
    {
      key: 'checked',
      header: 'Last checked',
      hideBelow: 'sm',
      sort: (d) => d.checked_at,
      cell: (d) => (d.checked_at ? absoluteTime(d.checked_at) : <span className="text-subtle">Never</span>),
    },
  ]

  const tiles = s ? (
    // One quiet card for the key numbers (hairlines between them, not a box each), as on the Overview and Security.
    <Card className="overflow-hidden" data-print-block>
    <div className="-mb-px -mr-px grid grid-cols-2 lg:grid-cols-3 xl:grid-cols-5">
      <StatTile
        flat
        label="PCs and servers"
        icon={<FileCheck />}
        value={s.devices}
        parts={[
          { kind: 'info', label: 'PCs', value: (s.by_type.pc ?? 0) + (s.by_type.shared_pc ?? 0) + (s.by_type.rdp_client ?? 0) },
          { kind: 'info', label: 'servers', value: (s.by_type.server ?? 0) + (s.by_type.rdp_server ?? 0) },
        ]}
      />
      <StatTile
        flat
        label={linux ? 'Updates pending' : 'Windows updates pending'}
        icon={<RefreshCw />}
        value={s.updates.pending + s.updates.overdue}
        of={s.devices}
        parts={[
          { kind: 'crit', label: 'overdue', value: s.updates.overdue },
          { kind: 'ok', label: 'up to date', value: s.updates.up_to_date },
          { kind: 'unknown', label: 'not reported', value: s.updates.unknown },
        ]}
      />
      <StatTile
        flat
        label="Antivirus off or outdated"
        icon={<ShieldCheck />}
        value={s.antivirus.off + s.antivirus.outdated}
        of={s.devices}
        parts={[
          { kind: 'crit', label: 'off', value: s.antivirus.off },
          { kind: 'warn', label: 'outdated', value: s.antivirus.outdated },
          { kind: 'unknown', label: 'not reported', value: s.antivirus.none + s.antivirus.not_reported },
          { kind: 'unknown', label: 'Linux (not applicable)', value: s.antivirus.not_applicable ?? 0 },
        ]}
      />
      <StatTile
        flat
        label="Disk not encrypted"
        icon={<HardDrive />}
        value={s.encryption.off}
        of={s.devices}
        parts={[
          { kind: 'ok', label: 'encrypted', value: s.encryption.on },
          { kind: 'unknown', label: 'not reported', value: s.encryption.not_reported + s.encryption.unknown },
        ]}
      />
      <StatTile
        flat
        label={`More than ${data?.max_local_admins ?? 2} local admins`}
        icon={<UserCog />}
        value={s.local_admins.too_many}
        of={s.devices}
        parts={[
          { kind: 'ok', label: 'OK', value: s.local_admins.ok },
          { kind: 'unknown', label: 'not reported', value: s.local_admins.not_reported + s.local_admins.unknown },
        ]}
      />
      <StatTile
        flat
        label="Screen lock off or too long"
        icon={<Lock />}
        value={s.screen_lock.off + s.screen_lock.long}
        of={s.devices}
        parts={[
          { kind: 'ok', label: 'OK', value: s.screen_lock.ok },
          { kind: 'unknown', label: 'not reported', value: s.screen_lock.not_reported + s.screen_lock.unknown },
          { kind: 'unknown', label: 'Linux (not applicable)', value: s.screen_lock.not_applicable ?? 0 },
        ]}
      />
      <StatTile
        flat
        label={linux ? 'Firewall off' : 'Windows Firewall off'}
        icon={<BrickWall />}
        value={s.firewall.off}
        of={s.devices}
        parts={[
          { kind: 'ok', label: 'on', value: s.firewall.on },
          { kind: 'unknown', label: 'not reported', value: s.firewall.not_reported + s.firewall.unknown },
        ]}
      />
      <StatTile
        flat
        label="Windows not activated"
        icon={<KeyRound />}
        value={s.activation.not_licensed}
        of={s.devices}
        parts={[
          { kind: 'ok', label: 'activated', value: s.activation.licensed },
          { kind: 'unknown', label: 'not reported', value: s.activation.unknown },
          { kind: 'unknown', label: 'Linux (not applicable)', value: s.activation.not_applicable ?? 0 },
        ]}
      />
      <StatTile
        flat
        label={`Failed logins, ${data?.login_days ?? 30} days`}
        icon={<LogIn />}
        value={s.failed_logins}
        parts={[{ kind: 'info', label: 'logins', value: s.logins }]}
      />
      <StatTile
        flat
        label="Risky open ports"
        icon={<Plug />}
        value={s.risky_port_devices}
        of={s.devices}
        parts={[{ kind: 'crit', label: 'with a critical port', value: s.risky_port_critical }]}
      />
      <StatTile
        flat
        label={linux ? 'Operating systems' : 'Windows versions'}
        icon={<AppWindow />}
        value={s.os.length}
        parts={s.os.slice(0, 3).map((o) => ({ kind: 'info' as const, label: o.name, value: o.count }))}
      />
      <StatTile
        flat
        label={`Silent over ${data?.not_reporting_hours ?? 24} hours`}
        icon={<Unplug />}
        value={s.not_reporting}
        of={s.devices}
      />
      {rx ? (
        <StatTile
          flat
          label="Restrictions compliant"
          icon={<ShieldBan />}
          value={rx.summary.compliant}
          of={rx.summary.devices}
          emptyHint="No PC has a restriction policy yet"
          parts={[
            { kind: 'crit', label: 'drift', value: rx.summary.drift + rx.summary.error },
            ...(rx.summary.silent ? [{ kind: 'crit' as const, label: 'silent after a drift', value: rx.summary.silent }] : []),
            { kind: 'warn', label: 'waiting', value: rx.summary.pending },
            { kind: 'info', label: 'unlocked now', value: rx.summary.active_unlocks },
            { kind: 'unknown', label: 'need agent 0.3.0', value: rx.summary.not_reported },
          ]}
        />
      ) : null}
    </div>
    </Card>
  ) : (
    <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3 2xl:grid-cols-6">
      {Array.from({ length: 6 }).map((_, i) => (
        <Skeleton key={i} className="h-24 w-full" />
      ))}
    </div>
  )

  const table = <T,>(caption: string, rows: T[], columns: Column<T>[], key: (r: T) => string | number, empty: ReactNode, onRow?: (r: T) => void) => (
    <DataTable caption={caption} rows={rows} columns={columns} rowKey={key} pageSize={ALL_ROWS} empty={empty} onRowClick={onRow} />
  )

  return (
    <div className="mx-auto max-w-[1600px]">
      <style>{PRINT_CSS}</style>
      <div data-print-hide>
        <PageHeader
          title="Compliance report"
          description="Assets, patches, antivirus, disk encryption, admin accounts, screen lock, firewall and logins for the yearly cyber audit."
          actions={
            <>
              <ExportButton page="compliance" />
              <Button icon={<Printer />} onClick={() => window.print()} disabled={!data}>
                Print / Save as PDF
              </Button>
              <DownloadLink href={COMPLIANCE_EXCEL_URL} disabled={!data}>
                <Download aria-hidden />
                Download Excel
              </DownloadLink>
            </>
          }
        />
      </div>

      {q.isError && !data ? (
        <Card>
          <ErrorState error={q.error} onRetry={() => void q.refetch()} />
        </Card>
      ) : (
        <>
          {data ? <ReportHeader data={data} onEdit={data.can_edit_firm_name ? () => setEditing(true) : undefined} /> : null}
          {tiles}
          {data && problems ? (
            <div className="mt-4 flex flex-col gap-4">
              <Section
                title={linux ? 'Updates pending' : 'Windows updates pending'}
                description={
                  linux
                    ? 'Windows: 10 or more pending, or none installed in 30 days, is overdue; Linux: the security updates (every update when the system cannot tell), same rule'
                    : '10 or more pending, or none installed in 30 days, is overdue'
                }
                count={problems.patches.length}
              >
                {table(linux ? 'Updates pending' : 'Windows updates pending', problems.patches, patchCols, (d) => d.id, <Nothing>Every PC and server is up to date.</Nothing>, open)}
              </Section>
              <Section title="Antivirus off or out of date" description="Real-time protection and virus definitions" count={problems.antivirus.length}>
                {table('Antivirus problems', problems.antivirus, avCols, (d) => d.id, <Nothing>Antivirus is on and up to date everywhere it reported.</Nothing>, open)}
              </Section>
              <Section
                title="Disk not encrypted"
                description={linux ? 'BitLocker on the Windows system drive (agent 0.2.4); LUKS on the Linux root file system' : 'BitLocker on the system drive (agent 0.2.4)'}
                count={problems.encryption.length}
              >
                {table('Disks not encrypted', problems.encryption, encCols, (d) => d.id, <Nothing>Every reported system drive is encrypted.</Nothing>, open)}
              </Section>
              <Section
                title="Local admin accounts"
                description={`More than ${data.max_local_admins} members in the local Administrators group (agent 0.2.4)${linux ? '; Linux: the sudo / wheel group' : ''}`}
                count={problems.admins.length}
              >
                {table('Too many local admins', problems.admins, adminCols, (d) => d.id, <Nothing>No device has too many admin accounts.</Nothing>, open)}
              </Section>
              <Section
                title={linux ? 'Screen lock and firewall' : 'Screen lock and Windows Firewall'}
                description={`Screen lock off or later than ${data.screen_lock_max_minutes} minutes; firewall off for a profile (agent 0.2.4)${linux ? '; Linux: its own firewall, no screen lock check' : ''}`}
                count={problems.lockFirewall.length}
              >
                {table('Screen lock and firewall problems', problems.lockFirewall, lockCols, (d) => d.id, <Nothing>Screen lock and firewall are fine everywhere they reported.</Nothing>, open)}
              </Section>
              <Section title="Risky open ports" description="Critical and warning ports other machines can reach" count={problems.riskyPorts.length}>
                {table('Risky open ports', problems.riskyPorts, portCols, (d) => d.id, <Nothing>No risky open ports.</Nothing>, open)}
              </Section>
              <Section title="Not reporting" description={`No data from the Orbit agent for over ${data.not_reporting_hours} hours`} count={problems.notReporting.length}>
                {table('Devices not reporting', problems.notReporting, silentCols, (d) => d.id, <Nothing>Every device reported recently.</Nothing>, open)}
              </Section>
              {rx ? (
                <Section
                  title="Restrictions"
                  description={`USB, downloads, copy-paste and the other blocks on Windows PCs and servers with the Orbit agent: state, drifts in the last ${rx.drift_days} days, what is unlocked now${rx.summary.not_applicable ? `; ${rx.summary.not_applicable} Linux ${rx.summary.not_applicable === 1 ? 'device has' : 'devices have'} no restrictions` : ''}; ${rx.summary.unlocks} ${rx.summary.unlocks === 1 ? 'unlock' : 'unlocks'} in the last ${rx.unlock_days} days, each in the Excel file`}
                  count={rx.devices.length}
                >
                  <DataTable
                    caption="Restriction compliance per device"
                    rows={rx.devices}
                    columns={rxCols}
                    rowKey={(d) => d.id}
                    pageSize={ALL_ROWS}
                    initialSort={{ key: 'state', dir: 'asc' }}
                    empty={<EmptyState icon={<ShieldBan />} title="No PC gets a restriction policy" className="py-6" />}
                    onRowClick={(d) => navigate(`/devices/${d.id}?tab=restrictions`)}
                  />
                </Section>
              ) : null}
              <Card data-print-section>
                <CardHeader
                  title={`Logins in the last ${data.login_days} days`}
                  description={`Per device and user, most failed logins first${data.logins.length > LOGIN_ROWS ? `; the first ${LOGIN_ROWS} of ${data.logins.length} (all in the Excel file)` : ''}`}
                />
                {table(
                  'Logins per device and user',
                  data.logins.slice(0, LOGIN_ROWS),
                  loginCols,
                  (r) => `${r.device_id}-${r.username}`,
                  <EmptyState icon={<LogIn />} title="No logins recorded" className="py-6" />,
                )}
              </Card>
              <Section title="Assets" description="Every PC and server with the Orbit agent" count={data.devices.length}>
                {table('Asset list', data.devices, assetCols, (d) => d.id, <EmptyState title="No devices" className="py-6" />, open)}
              </Section>
            </div>
          ) : null}
        </>
      )}
      {editing && data ? <FirmNameDialog current={data.firm_name} onClose={() => setEditing(false)} /> : null}
    </div>
  )
}
