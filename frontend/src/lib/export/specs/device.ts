// One device: everything its page shows, one section per tab and card (summary, Orbit Setup details, placement,
// hardware, disk health, usage, data used, sites, software, users, network, ports, sessions, logins, activity, events,
// restrictions, security).
// TODO(T2): add the "Access history" card's section once feature/t-pending (access history) is merged.
import { api, apiGet } from '@/lib/api'
import { RESTRICTION_PERMS } from '@/lib/control'
import { activationStatus, antivirusStatus, formatRam } from '@/lib/device-columns'
import { diskHealthApi, diskStateLabel, diskStatusKind, type DeviceDiskHealth, type Disk as HealthDisk } from '@/lib/disk-health'
import { formatBytes, siteDetail, type CardUsage, type DeviceDataUsage, type DeviceSites, type SiteUsage } from '@/lib/data-usage'
import { absoluteTime, clockTime, formatBps, formatBytesGb, formatDuration, presentText } from '@/lib/format'
import { logonBadge, logonDomain, logonSource, logonTypeLabel } from '@/lib/logons'
import { groupOpenPorts, reachLabel, type PortGroup } from '@/lib/open-ports'
import {
  ADMIN_SOURCE_LABEL,
  bitlockerView,
  EVENT_FILTERS,
  EVENT_KIND_LABEL,
  EVENT_KIND_STATUS,
  eventDetailRows,
  firewallProfileStatus,
  hasPcDataTabs,
  linkText,
  makerAndModel,
  monitorText,
  namesText,
  pcDataApi,
  printerFlags,
  screenLockView,
  type ActivityDay,
  type ActivityUser,
  type DeviceActivity,
  type DeviceEventItem,
  type DeviceEventList,
} from '@/lib/pc-data'
import { placementApi, placementView, type PlacementDetail, type PlacementEvidence } from '@/lib/placement'
import { deviceStateView, hasRestrictionsTab, restrictionsApi, settingStateView, type DeviceRestrictions, type DeviceSetting, type Unlock } from '@/lib/restrictions'
import { splitSessions } from '@/lib/rdp-hosts'
import { riskStatus } from '@/lib/security'
import { deviceStatus, deviceTypeLabel, healthStatus, internetView, isRdpOnly, sessionStatus, type StatusView } from '@/lib/status'
import { formatMemMb, hasUsersView } from '@/lib/users'
import type { DeviceDetail, DeviceUser, LocalAdmin, LogonEvent, MetricKey, MetricSeries, Printer, RdpSession, SecurityIssue, SwitchPort } from '@/lib/types'
import { bps, custom, date, defineSpec, duration, list, mono, num, pct, section, status, text, time, where, yesNo } from '../fields'
import { cutNote, dateLabel, fetchAllPages, istDayEnd, istDayStart } from '../model'
import type { ExportValue } from '../types'

/** Logins and events per export: the newest this many in the chosen dates. */
export const DEVICE_LIST_CAP = 2000
const METRICS: { key: MetricKey; label: string }[] = [
  { key: 'cpu', label: 'CPU' },
  { key: 'ram', label: 'Memory' },
  { key: 'rx', label: 'Network download' },
  { key: 'tx', label: 'Network upload' },
]

type Paged<T> = { items: T[]; total: number }

interface DeviceData {
  d: DeviceDetail
  logons: Paged<LogonEvent> | null
  events: Paged<DeviceEventItem> | null
  activity: DeviceActivity | null
  restrictions: DeviceRestrictions | null
  disks: DeviceDiskHealth | null
  usage: DeviceDataUsage | null
  sites: DeviceSites | null
  placement: PlacementDetail | null
  metrics: { key: MetricKey; label: string; series: MetricSeries | null }[]
}

type Disk = DeviceDetail['hardware']['disks'][number]
type Ip = DeviceDetail['ips'][number]
type Sw = DeviceDetail['software'][number]
type ActivityUserRow = ActivityUser & { day: string }
type MetricRow = DeviceData['metrics'][number]

/** A details section from label / value pairs: each pair is a field the admin can untick. */
function pairs<T>(keys: [string, string, (d: T) => ExportValue, { optional?: boolean; multiline?: boolean }?][]) {
  return keys.map(([key, label, get, o]) => custom<T>(key, label, get, { optional: o?.optional, multiline: o?.multiline }))
}

const sv = (v: StatusView | undefined, fallback: string): ExportValue => (v ? { status: v.kind, text: v.label } : fallback || null)

function sessionWhere(s: RdpSession): string | null {
  return where(s.client_branch_name, s.client_room_name)
}

function sessionFields() {
  return [
    text<RdpSession>('server', 'Server', (s) => s.server_name),
    text<RdpSession>('user', 'User', (s) => s.username),
    custom<RdpSession>('state', 'State', (s) => (s.ended_at ? { status: 'unknown', text: 'Ended' } : sv(sessionStatus[s.state], s.state))),
    text<RdpSession>('client', 'Client PC', (s) => list([s.client_name, s.client_ip], ' · ')),
    text<RdpSession>('where', 'Client branch › room', (s) => sessionWhere(s), { optional: true }),
    time<RdpSession>('logon', 'Signed in', (s) => s.logon_at),
    time<RdpSession>('ended', 'Ended', (s) => s.ended_at),
    duration<RdpSession>('idle', 'Idle', (s) => s.idle_seconds, { optional: true }),
  ]
}

/** Average, highest and latest of a 24-hour series, in its own unit. */
function metricStats(series: MetricSeries | null) {
  const values = (series?.points ?? []).map((p) => p[1]).filter((v) => Number.isFinite(v))
  if (values.length === 0) return null
  return { avg: values.reduce((a, b) => a + b, 0) / values.length, max: Math.max(...values), last: values[values.length - 1] }
}

function metricText(key: MetricKey, v: number | undefined): string | null {
  if (v === undefined) return null
  if (key === 'cpu' || key === 'ram') return `${v.toFixed(0)}%`
  if (key === 'rx' || key === 'tx') return formatBps(v)
  return v.toFixed(1)
}

const eventKinds = (key: string) => EVENT_FILTERS.find((f) => f.key === key)?.kinds ?? []

export const spec = defineSpec<DeviceData>({
  page: 'device',
  title: 'Device',
  titleFrom: ({ d }) => (presentText(d.alias) ? `${d.alias} (${d.hostname})` : d.hostname),
  subtitleFrom: ({ d }) => [deviceTypeLabel[d.type], where(d.branch_name, d.room_name), d.primary_ip].filter(Boolean).join(' · ') || null,
  fileNameFrom: ({ d }) => d.hostname,
  filters: [
    { key: 'from', label: 'Logins and events from', type: 'date', default: '' },
    { key: 'to', label: 'Logins and events to', type: 'date', default: '' },
    {
      key: 'event_kind',
      label: 'Events',
      type: 'select',
      options: EVENT_FILTERS.filter((f) => f.key !== 'all').map((f) => ({ value: f.key, label: f.label })),
      allLabel: 'All events',
    },
    {
      key: 'activity_days',
      label: 'Activity',
      type: 'select',
      options: [
        { value: '7', label: 'Last 7 days' },
        { value: '14', label: 'Last 14 days' },
        { value: '30', label: 'Last 30 days' },
      ],
      default: '7',
      allLabel: 'Last 7 days',
    },
  ],
  load: async ({ params, filters, signal, progress, rights }) => {
    const id = Number(params.id)
    const d = await api.device(id)
    const agentless = isRdpOnly(d)
    const pcTabs = !agentless && hasPcDataTabs(d) && d.os_family !== 'linux'
    const from = istDayStart(filters.from)
    const to = istDayEnd(filters.to)
    const kinds = eventKinds(filters.event_kind ?? '')
    const days = [7, 14, 30].includes(Number(filters.activity_days)) ? Number(filters.activity_days) : 7
    const optional = <T,>(on: boolean, load: () => Promise<T>): Promise<T | null> => (on ? load().catch(() => null) : Promise.resolve(null))
    const [logons, events, activity, restrictions, disks, usage, sites, placement, ...series] = await Promise.all([
      optional(!agentless, () =>
        fetchAllPages((offset, limit) => api.logons({ device_id: id, from, to, limit, offset }), {
          cap: DEVICE_LIST_CAP,
          signal,
          onProgress: (n, total) => progress(`Loading logins: ${n} of ${total}`),
        }),
      ),
      // The dates go to the server, so the newest events of the chosen period come back (not the newest of all).
      optional(pcTabs, () =>
        fetchAllPages(
          (offset, limit) => apiGet<DeviceEventList>(`/devices/${id}/events`, { kind: kinds.join(',') || undefined, from, to, limit, offset }),
          { cap: DEVICE_LIST_CAP, pageSize: 200, signal, onProgress: (n, total) => progress(`Loading events: ${n} of ${total}`) },
        ),
      ),
      optional(pcTabs, () => pcDataApi.activity(id, days)),
      optional(hasRestrictionsTab(d, rights.can), () => restrictionsApi.device(id)),
      optional(!agentless, () => diskHealthApi.device(id)),
      optional(!agentless, () => api.deviceDataUsage(id, '30d')),
      optional(true, () => api.deviceSites(id, '7d')),
      optional(rights.can('placement.view') && d.state === 'approved', () => placementApi.device(id)),
      ...METRICS.map((m) => optional(!agentless, () => api.deviceMetrics(id, m.key, '24h'))),
    ])
    return {
      d,
      logons,
      events,
      activity,
      restrictions,
      disks,
      usage,
      sites,
      placement,
      metrics: METRICS.map((m, i) => ({ ...m, series: series[i] as MetricSeries | null })),
    }
  },
  sections: [
    section<DeviceData, DeviceDetail>({
      key: 'summary',
      title: 'Summary',
      kind: 'details',
      description: 'Name, status, place, address, users and agent.',
      rows: ({ d }) => [d],
      fields: pairs<DeviceDetail>([
        ['name', 'Name', (d) => presentText(d.alias)],
        ['hostname', 'Windows name', (d) => d.hostname],
        ['type', 'Type', (d) => deviceTypeLabel[d.type] ?? d.type],
        ['status', 'Status', (d) => sv(deviceStatus(d), d.online)],
        ['internet', 'Internet', (d) => sv(internetView(d), d.internet)],
        ['health', 'Health', (d) => sv(healthStatus[d.health], d.health)],
        ['where', 'Branch › Room', (d) => where(d.branch_name, d.room_name) ?? 'No room yet'],
        ['serves', 'Serves', (d) => d.serves_branch_name, { optional: true }],
        ['category', 'Category', (d) => d.category?.name],
        ['ip', 'IP address', (d) => d.primary_ip],
        ['os', 'Operating system', (d) => presentText(d.os.name) ?? d.os_name],
        ['logged_in', 'Logged-in user', (d) => (d.users_totals ? (list((d.users ?? []).map((u) => u.username)) ?? 'No one') : d.logged_in_user)],
        ['assigned', 'User (PC helper)', (d) => d.assigned_user],
        ['department', 'Department', (d) => d.department],
        ['asset', 'Asset tag', (d) => d.asset_tag],
        ['seen', 'Last seen', (d) => absoluteTime(d.last_seen_at)],
        ['used', 'Last used', (d) => absoluteTime(d.last_input_at)],
        ['uptime', 'Uptime', (d) => (d.uptime_seconds != null ? formatDuration(d.uptime_seconds) : null)],
        ['agent', 'Orbit agent', (d) => d.agent_version],
        ['serial', 'Serial', (d) => d.serial],
        ['notes', 'Notes', (d) => d.notes, { optional: true, multiline: true }],
      ]),
    }),
    section<DeviceData, DeviceDetail>({
      key: 'setup',
      title: 'Orbit Setup details',
      kind: 'details',
      description: "The PC user's consent and what Orbit Setup sent.",
      optional: true,
      when: ({ d }) => !!d.consent || !!d.enrollment,
      rows: ({ d }) => [d],
      fields: pairs<DeviceDetail>([
        ['consent', 'Consent', (d) => (d.consent ? `Agreed ${absoluteTime(d.consent.at)}${d.consent.by ? ` by ${d.consent.by}` : ''}` : 'Not recorded')],
        ['version', 'Consent text version', (d) => d.consent?.version, { optional: true }],
        ['source', 'Sent by', (d) => (d.enrollment ? (d.enrollment.source === 'setup' ? 'Orbit Setup' : "The PC's Change details") : null)],
        ['asked', 'Room asked for', (d) => (d.enrollment ? where(d.enrollment.branch_name, d.enrollment.room_name) : null)],
        ['updated', 'Last sent', (d) => absoluteTime(d.enrollment?.updated_at)],
      ]),
    }),
    section<DeviceData, PlacementDetail>({
      key: 'placement',
      title: 'Placement',
      kind: 'details',
      description: 'Whether the PC is in its room and used in its role.',
      perm: 'placement.view',
      when: ({ placement }) => placement !== null,
      rows: ({ placement }) => (placement ? [placement] : []),
      fields: pairs<PlacementDetail>([
        ['status', 'Status', (p) => sv(placementView(p.status, p.snoozed), p.status)],
        ['headline', 'What Orbit sees', (p) => p.headline],
        ['assigned', 'Its room', (p) => p.assigned_room],
        ['seen', 'Seen in', (p) => p.seen_room],
        ['role', 'Role', (p) => p.role_text, { optional: true }],
        ['checked', 'Last checked', (p) => absoluteTime(p.last_checked_at)],
        ['snooze', 'Snoozed until', (p) => (p.snooze_until ? `${absoluteTime(p.snooze_until)}${p.snooze_reason ? ` (${p.snooze_reason})` : ''}` : null), { optional: true }],
      ]),
    }),
    section<DeviceData, PlacementEvidence>({
      key: 'placement_evidence',
      title: 'Placement evidence',
      optional: true,
      perm: 'placement.view',
      when: ({ placement }) => placement !== null,
      rows: ({ placement }) => [...(placement?.evidence ?? []), ...(placement?.role ?? [])],
      fields: [
        text('text', 'Evidence', (e) => e.text, { width: 'wide' }),
        text('room', 'Room', (e) => e.room),
        text('against', 'Points', (e) => (e.against ? 'Against its room' : 'For its room')),
      ],
      empty: 'No evidence recorded.',
    }),
    section<DeviceData, DeviceDetail>({
      key: 'hardware',
      title: 'Hardware',
      kind: 'details',
      description: 'Maker, processor, memory, screens, keyboard and mouse.',
      when: ({ d }) => !isRdpOnly(d),
      rows: ({ d }) => [d],
      fields: pairs<DeviceDetail>([
        ['model', 'Maker and model', (d) => makerAndModel(d.hardware.manufacturer, d.hardware.model) || null],
        ['cpu', 'Processor', (d) => (d.hardware.cpu ? `${d.hardware.cpu}${d.hardware.cpu_cores ? ` (${d.hardware.cpu_cores} cores)` : ''}` : null)],
        ['ram', 'RAM', (d) => (d.hardware.ram_gb != null ? formatRam(d.hardware.ram_gb) : null)],
        ['chassis', 'Chassis', (d) => presentText(d.hardware.chassis ?? null)],
        ['bios', 'BIOS serial', (d) => d.hardware.bios_serial],
        ['monitors', 'Monitors', (d) => (d.hardware.monitors ? (list(d.hardware.monitors.map(monitorText), '; ') ?? 'None') : null)],
        ['keyboards', 'Keyboards', (d) => (d.hardware.peripherals ? namesText(d.hardware.peripherals.keyboards, 'keyboards') : null), { optional: true }],
        ['mice', 'Mice', (d) => (d.hardware.peripherals ? namesText(d.hardware.peripherals.mice, 'mice') : null), { optional: true }],
        ['link', 'Network link', (d) => (d.hardware.network_link ? linkText(d.hardware.network_link) : null)],
      ]),
    }),
    section<DeviceData, Disk>({
      key: 'disks',
      title: 'Drives',
      when: ({ d }) => !isRdpOnly(d),
      rows: ({ d }) => d.hardware.disks,
      fields: [
        mono('name', 'Drive', (x) => x.name),
        custom('size', 'Size', (x) => formatBytesGb(x.size_gb), { align: 'right', width: 'narrow' }),
        custom('free', 'Free', (x) => formatBytesGb(x.free_gb), { align: 'right', width: 'narrow' }),
        custom('used', 'Used', (x) => (x.size_gb > 0 ? `${Math.round(((x.size_gb - x.free_gb) / x.size_gb) * 100)}%` : null), { align: 'right', width: 'narrow' }),
        text('media', 'Media', (x) => x.media),
      ],
      empty: 'No drives reported.',
    }),
    section<DeviceData, HealthDisk>({
      key: 'disk_health',
      title: 'Disk health',
      description: 'Each physical disk: health, temperature and wear.',
      when: ({ disks }) => !!disks?.has_data,
      rows: ({ disks }) => disks?.disks ?? [],
      fields: [
        text('model', 'Disk', (x) => x.model, { width: 'wide' }),
        custom('size', 'Size', (x) => formatBytesGb(x.size_gb), { align: 'right', width: 'narrow' }),
        text('media', 'Media', (x) => x.media, { width: 'narrow' }),
        custom('state', 'Health', (x) => ({ status: diskStatusKind[x.state] ?? 'unknown', text: diskStateLabel[x.state] ?? x.health })),
        custom('temp', 'Temperature', (x) => (x.temperature_c != null ? `${x.temperature_c} °C` : null), { align: 'right', width: 'narrow' }),
        custom('wear', 'Wear', (x) => (x.wear_pct != null ? `${x.wear_pct}%` : null), { align: 'right', width: 'narrow' }),
        custom('hours', 'Power-on hours', (x) => (x.power_on_hours != null ? x.power_on_hours.toLocaleString('en-IN') : null), { optional: true, align: 'right' }),
        text('reasons', 'Why', (x) => list(x.reasons, '; '), { width: 'wide' }),
        mono('serial', 'Serial', (x) => x.serial, { optional: true }),
      ],
      empty: 'No disks reported.',
    }),
    section<DeviceData, Printer>({
      key: 'printers',
      title: 'Printers',
      optional: true,
      when: ({ d }) => !!d.hardware.printers,
      rows: ({ d }) => d.hardware.printers ?? [],
      fields: [
        text('name', 'Printer', (p) => p.name, { width: 'wide' }),
        text('driver', 'Driver', (p) => p.driver, { width: 'wide' }),
        mono('port', 'Port', (p) => p.port),
        text('flags', 'Kind', (p) => printerFlags(p).join(', ')),
      ],
      empty: 'No printers.',
    }),
    section<DeviceData, MetricRow>({
      key: 'usage',
      title: 'Usage (last 24 hours)',
      description: "The Usage chart's numbers: average, highest and latest.",
      when: ({ metrics }) => metrics.some((m) => metricStats(m.series) !== null),
      rows: ({ metrics }) => metrics.filter((m) => metricStats(m.series) !== null),
      fields: [
        text('what', 'Measure', (m) => m.label, { width: 'wide' }),
        custom('avg', 'Average', (m) => metricText(m.key, metricStats(m.series)?.avg), { align: 'right' }),
        custom('max', 'Highest', (m) => metricText(m.key, metricStats(m.series)?.max), { align: 'right' }),
        custom('last', 'Latest', (m) => metricText(m.key, metricStats(m.series)?.last), { align: 'right' }),
      ],
    }),
    section<DeviceData, CardUsage>({
      key: 'data_used',
      title: 'Data used (30 days)',
      description: 'Download and upload per network card.',
      when: ({ usage }) => !!usage && usage.source !== 'none',
      rows: ({ usage }) => usage?.cards ?? [],
      note: ({ usage }) =>
        usage?.last_30d ? `All cards: ${formatBytes(usage.last_30d.rx_bytes)} down, ${formatBytes(usage.last_30d.tx_bytes)} up in 30 days.` : null,
      fields: [
        text('card', 'Network card', (c) => c.interface, { width: 'wide' }),
        mono('ip', 'IP address', (c) => c.ip),
        text('network', 'Network', (c) => c.network_name ?? c.cidr),
        custom('today', 'Today (down / up)', (c) => (c.today ? `${formatBytes(c.today.rx_bytes)} / ${formatBytes(c.today.tx_bytes)}` : null), { align: 'right' }),
        custom('total', '30 days (down / up)', (c) => `${formatBytes(c.total.rx_bytes)} / ${formatBytes(c.total.tx_bytes)}`, { align: 'right' }),
      ],
      empty: 'No data counters yet.',
    }),
    section<DeviceData, SiteUsage>({
      key: 'sites',
      title: 'Sites (7 days)',
      description: 'Internet sites from the firewall logs.',
      optional: true,
      when: ({ sites }) => !!sites && sites.source !== 'none',
      rows: ({ sites }) => sites?.items ?? [],
      note: ({ sites }) => (sites && sites.more > 0 ? `The top ${sites.items.length} sites; ${sites.more} more are in Orbit.` : null),
      fields: [
        text('site', 'Site', (s) => s.site, { width: 'wide' }),
        text('detail', 'Category and app', (s) => siteDetail(s), { optional: true }),
        custom('down', 'Download', (s) => formatBytes(s.rx_bytes), { align: 'right' }),
        custom('up', 'Upload', (s) => formatBytes(s.tx_bytes), { align: 'right' }),
        num('sessions', 'Connections', (s) => s.sessions, { optional: true }),
        custom('share', 'Share', (s) => `${s.share_pct.toFixed(0)}%`, { align: 'right', width: 'narrow' }),
      ],
      empty: 'No sites in this period.',
    }),
    section<DeviceData, DeviceDetail>({
      key: 'os',
      title: 'Operating system',
      kind: 'details',
      when: ({ d }) => !isRdpOnly(d),
      rows: ({ d }) => [d],
      fields: pairs<DeviceDetail>([
        ['name', 'Name', (d) => d.os.name],
        ['version', 'Version', (d) => d.os.version],
        ['build', 'Build', (d) => d.os.build],
        ['kernel', 'Kernel', (d) => d.os.kernel, { optional: true }],
        ['installed', 'Installed', (d) => absoluteTime(d.os.install_date)],
        ['boot', 'Last start', (d) => absoluteTime(d.os.last_boot_at)],
        [
          'activation',
          'Windows activation',
          (d) =>
            d.windows_activation
              ? {
                  status: activationStatus[d.windows_activation.status]?.kind ?? 'unknown',
                  text: [activationStatus[d.windows_activation.status]?.label ?? d.windows_activation.status, d.windows_activation.channel, d.windows_activation.product]
                    .filter(Boolean)
                    .join(' · '),
                }
              : null,
        ],
      ]),
    }),
    section<DeviceData, DeviceDetail>({
      key: 'security',
      title: 'Security',
      kind: 'details',
      description: 'Antivirus, updates, encryption, screen lock, firewall.',
      when: ({ d }) => !isRdpOnly(d),
      rows: ({ d }) => [d],
      fields: pairs<DeviceDetail>([
        [
          'antivirus',
          'Antivirus',
          (d) => {
            const a = d.security.antivirus
            if (a) return { status: !a.enabled ? 'crit' : a.up_to_date ? 'ok' : 'warn', text: `${a.name}: ${!a.enabled ? 'off' : a.up_to_date ? 'on, up to date' : 'on, out of date'}` }
            return d.antivirus ? sv(antivirusStatus[d.antivirus.state], d.antivirus.state) : null
          },
        ],
        [
          'updates',
          'Windows Update',
          (d) =>
            d.security.windows_update
              ? {
                  status: d.security.windows_update.pending_count > 0 ? 'warn' : 'ok',
                  text: `${d.security.windows_update.pending_count} pending · last installed ${absoluteTime(d.security.windows_update.last_installed_at)}`,
                }
              : null,
        ],
        [
          'encryption',
          'Disk encryption',
          (d) => {
            if (!d.security.bitlocker) return null
            const v = bitlockerView(d.security.bitlocker)
            return { status: v.status.kind, text: [v.status.label, v.note].filter(Boolean).join(' · ') }
          },
        ],
        [
          'screen_lock',
          'Screen lock',
          (d) => {
            if (!d.security.screen_lock) return null
            const v = screenLockView(d.security.screen_lock)
            return { status: v.status.kind, text: [v.status.label, v.note].filter(Boolean).join(' · ') }
          },
        ],
        [
          'firewall',
          'Windows Firewall',
          (d) => {
            const fw = d.security.firewall
            if (!fw) return null
            const parts = (['domain', 'private', 'public'] as const).map((k) => firewallProfileStatus(fw, k))
            const worst = parts.some((p) => p.kind === 'crit') ? 'crit' : parts.some((p) => p.kind === 'warn') ? 'warn' : parts.every((p) => p.kind === 'ok') ? 'ok' : 'unknown'
            return { status: worst, text: parts.map((p) => p.label).join(', ') }
          },
        ],
        ['admins', 'Local admins', (d) => (d.security.local_admins ? `${d.security.local_admins.length}: ${d.security.local_admins.map((a) => a.name).join(', ')}` : null)],
      ]),
    }),
    section<DeviceData, SecurityIssue>({
      key: 'issues',
      title: 'Security issues',
      when: ({ d }) => !isRdpOnly(d),
      rows: ({ d }) => d.security_issues,
      fields: [
        status('severity', 'Severity', (i) => riskStatus[i.severity]),
        text('title', 'Issue', (i) => i.title, { width: 'wide' }),
        text('detail', 'Detail', (i) => i.detail, { width: 'wide' }),
      ],
      empty: 'No security issues.',
    }),
    section<DeviceData, LocalAdmin>({
      key: 'admins',
      title: 'Local admins',
      optional: true,
      when: ({ d }) => !!d.security.local_admins,
      rows: ({ d }) => d.security.local_admins ?? [],
      fields: [
        text('name', 'Account', (a) => a.name, { width: 'wide' }),
        text('kind', 'Kind', (a) => (a.kind === 'group' ? 'Group' : 'User')),
        text('source', 'From', (a) => ADMIN_SOURCE_LABEL[a.source] ?? a.source),
      ],
      empty: 'No local admins reported.',
    }),
    section<DeviceData, DeviceUser>({
      key: 'users',
      title: 'Logged-in users',
      description: 'Everyone signed in now, with CPU and memory.',
      when: ({ d }) => hasUsersView(d),
      rows: ({ d }) => d.users ?? [],
      fields: [
        text('user', 'User', (u) => (u.domain ? `${u.domain}\\${u.username}` : u.username), { width: 'wide' }),
        custom('state', 'State', (u) => sv(sessionStatus[u.state], u.state)),
        text('client', 'Connected from', (u) => list([u.client_name, u.client_ip], ' · ')),
        text('where', 'Client branch › room', (u) => where(u.client_branch_name, u.client_room_name), { optional: true }),
        time('logon', 'Signed in', (u) => u.logon_at),
        duration('idle', 'Idle', (u) => u.idle_seconds),
        pct('cpu', 'CPU', (u) => u.cpu_pct),
        custom('mem', 'Memory', (u) => formatMemMb(u.mem_mb), { align: 'right', width: 'narrow' }),
        num('processes', 'Programs', (u) => u.process_count, { optional: true }),
        text('apps', 'Top apps', (u) => list(u.top_apps.slice(0, 5).map((a) => a.name)), { optional: true, width: 'wide' }),
      ],
      empty: 'Nobody is signed in.',
    }),
    section<DeviceData, Ip>({
      key: 'network',
      title: 'Network',
      description: 'Every IP address with its network card.',
      rows: ({ d }) => d.ips,
      fields: [
        text('interface', 'Network card', (i) => i.interface, { width: 'wide' }),
        mono('ip', 'IP address', (i) => `${i.ip}/${i.prefix}`),
        mono('mac', 'MAC', (i) => i.mac),
        mono('gateway', 'Gateway', (i) => i.gateway),
        yesNo('dhcp', 'DHCP', (i) => i.dhcp),
      ],
      empty: 'No addresses reported.',
    }),
    section<DeviceData, PortGroup>({
      key: 'ports',
      title: 'Open ports',
      when: ({ d }) => !isRdpOnly(d),
      rows: ({ d }) => groupOpenPorts(d),
      fields: [
        num('port', 'Port', (g) => g.port),
        text('proto', 'Protocol', (g) => g.proto.toUpperCase(), { width: 'narrow' }),
        text('process', 'Program', (g) => g.process),
        text('reach', 'Listens on', (g) => reachLabel(g), { width: 'wide' }),
        custom('risk', 'Risk', (g) => (g.risk ? { status: riskStatus[g.risk.severity].kind, text: `${riskStatus[g.risk.severity].label}: ${g.risk.name}` } : null)),
      ],
      empty: 'No open ports reported.',
    }),
    section<DeviceData, Sw>({
      key: 'software',
      title: 'Installed software',
      when: ({ d }) => !isRdpOnly(d),
      rows: ({ d }) => [...d.software].sort((a, b) => a.name.localeCompare(b.name)),
      fields: [
        text('name', 'Name', (s) => s.name, { width: 'wide' }),
        mono('version', 'Version', (s) => s.version),
        text('publisher', 'Publisher', (s) => s.publisher),
        date('installed', 'Installed', (s) => s.installed_on),
      ],
      empty: 'No software reported.',
    }),
    section<DeviceData, RdpSession>({
      key: 'sessions',
      title: 'RDP sessions on this machine',
      description: 'Sessions now and the latest ended ones.',
      when: ({ d }) => d.type === 'rdp_server' || !!d.session_host || splitSessions(d.id, [...d.sessions, ...(d.session_history ?? [])]).hosted.length > 0,
      rows: ({ d }) => splitSessions(d.id, [...d.sessions, ...(d.session_history ?? [])]).hosted,
      fields: sessionFields(),
      empty: 'No RDP sessions.',
    }),
    section<DeviceData, RdpSession>({
      key: 'sessions_opened',
      title: 'Opened from this machine',
      description: 'Remote Desktop sessions this PC opened on servers.',
      when: ({ d }) => splitSessions(d.id, [...d.sessions, ...(d.session_history ?? [])]).opened.length > 0 || isRdpOnly(d),
      rows: ({ d }) => splitSessions(d.id, [...d.sessions, ...(d.session_history ?? [])]).opened,
      fields: sessionFields(),
      empty: 'No sessions opened from this machine.',
    }),
    section<DeviceData, LogonEvent>({
      key: 'logins',
      title: 'Logins',
      description: 'Windows logons, logoffs, locks and failed logons.',
      when: ({ d }) => !isRdpOnly(d),
      rows: ({ logons }) => logons?.items ?? [],
      note: ({ logons }) =>
        logons
          ? cutNote(logons.items.length, logons.total, 'login events in this period', 'newest', `At most ${DEVICE_LIST_CAP.toLocaleString('en-IN')} per export: pick shorter dates to export the rest.`)
          : 'Login history could not be loaded.',
      total: ({ logons }) => logons?.total,
      fields: [
        time('at', 'Time', (e) => e.at),
        status('event', 'Event', (e) => logonBadge(e)),
        text('user', 'User', (e) => (logonDomain(e) ? `${logonDomain(e)}\\${e.username}` : e.username)),
        text('type', 'Logon type', (e) => logonTypeLabel(e)),
        text(
          'from',
          'From',
          (e) => {
            const s = logonSource(e)
            return s.kind === 'local' ? s.text : list([s.host, s.ip], ' · ')
          },
          { width: 'wide' },
        ),
      ],
      empty: 'No login events in this period.',
    }),
    section<DeviceData, ActivityDay>({
      key: 'activity',
      title: 'Activity per day',
      description: 'Work hours on this PC (from the session helper).',
      when: ({ activity }) => activity !== null,
      rows: ({ activity }) => activity?.days ?? [],
      fields: [
        text('day', 'Day', (a) => dateLabel(a.day)),
        num('users', 'Users', (a) => a.totals.users),
        custom('first', 'First activity', (a) => (a.totals.first_active_at ? clockTime(a.totals.first_active_at) : null), { align: 'right', width: 'narrow' }),
        custom('last', 'Last activity', (a) => (a.totals.last_active_at ? clockTime(a.totals.last_active_at) : null), { align: 'right', width: 'narrow' }),
        duration('active', 'Active', (a) => a.totals.active_seconds),
        duration('idle', 'Idle', (a) => a.totals.idle_seconds),
      ],
      empty: 'No activity in this period.',
    }),
    section<DeviceData, ActivityUserRow>({
      key: 'activity_users',
      title: 'Activity per user',
      description: 'Each user each day: hours and top apps.',
      perm: ['reports.work_hours', 'reports.app_usage'],
      when: ({ activity }) => !!activity && (activity.work_hours || activity.app_usage),
      rows: ({ activity }) => (activity?.days ?? []).flatMap((day) => day.users.map((u) => ({ ...u, day: day.day }))),
      fields: [
        text('day', 'Day', (u) => dateLabel(u.day)),
        text('user', 'User', (u) => u.username, { width: 'wide' }),
        custom('first', 'First activity', (u) => (u.first_active_at ? clockTime(u.first_active_at) : null), { align: 'right', width: 'narrow' }),
        custom('last', 'Last activity', (u) => (u.last_active_at ? clockTime(u.last_active_at) : null), { align: 'right', width: 'narrow' }),
        duration('active', 'Active', (u) => u.active_seconds),
        duration('idle', 'Idle', (u) => u.idle_seconds, { optional: true }),
        text('apps', 'Top apps', (u) => list(u.apps.slice(0, 5).map((a) => `${a.title || a.app} (${formatDuration(a.seconds)})`)), { width: 'wide' }),
      ],
      empty: 'No activity in this period.',
    }),
    section<DeviceData, DeviceEventItem>({
      key: 'events',
      title: 'Events',
      description: 'USB drives, crashes, admin and hardware changes.',
      when: ({ events }) => events !== null,
      rows: ({ events }) => events?.items ?? [],
      note: ({ events }) =>
        events
          ? cutNote(events.items.length, events.total, 'events in this period', 'newest', `At most ${DEVICE_LIST_CAP.toLocaleString('en-IN')} per export: pick shorter dates or one kind to export the rest.`)
          : null,
      total: ({ events }) => events?.total,
      fields: [
        time('at', 'Time', (e) => e.at),
        custom('kind', 'Event', (e) => ({ status: EVENT_KIND_STATUS[e.kind] ?? 'unknown', text: EVENT_KIND_LABEL[e.kind] ?? e.kind })),
        text('title', 'What happened', (e) => e.title, { width: 'wide' }),
        text('detail', 'Details', (e) => list(eventDetailRows(e).map(([k, v]) => `${k}: ${v}`), '; '), { width: 'wide' }),
      ],
      empty: 'No events in this period.',
    }),
    section<DeviceData, DeviceRestrictions>({
      key: 'restrictions',
      title: 'Restrictions',
      kind: 'details',
      description: 'Its profile and how it stands now.',
      perm: RESTRICTION_PERMS,
      when: ({ restrictions }) => restrictions !== null,
      rows: ({ restrictions }) => (restrictions ? [restrictions] : []),
      fields: pairs<DeviceRestrictions>([
        ['state', 'State', (r) => sv(deviceStateView[r.state], r.state)],
        ['profile', 'Profile', (r) => (r.profile ? `${r.profile} (${r.profile_source_label})` : r.reason)],
        ['checked', 'Last checked', (r) => absoluteTime(r.checked_at)],
        ['policy', 'Rules on the PC', (r) => (r.policy_current ? 'Up to date' : `Waiting (the PC has ${r.applied_version ?? 'none'})`)],
        ['paused', 'Emergency pause', (r) => (r.paused ? 'On: nothing is enforced' : 'Off')],
        ['errors', 'Errors', (r) => list(r.errors, '; '), { optional: true, multiline: true }],
      ]),
    }),
    section<DeviceData, DeviceSetting>({
      key: 'restriction_settings',
      title: 'Restriction settings',
      description: 'Each setting: required, found on the PC, and state.',
      perm: RESTRICTION_PERMS,
      when: ({ restrictions }) => restrictions !== null,
      rows: ({ restrictions }) => restrictions?.settings ?? [],
      fields: [
        text('setting', 'Setting', (s) => s.label, { width: 'wide' }),
        text('required', 'Required', (s) => s.required),
        text('actual', 'On the PC', (s) => s.actual),
        custom('state', 'State', (s) => sv(settingStateView[s.state], s.state)),
        text('source', 'From', (s) => s.source_label, { optional: true }),
        text('detail', 'Detail', (s) => s.detail, { optional: true, width: 'wide' }),
        time('checked', 'Checked', (s) => s.checked_at, { optional: true }),
      ],
      empty: 'No settings.',
    }),
    section<DeviceData, Unlock>({
      key: 'restriction_unlocks',
      title: 'Unlocks',
      description: 'Settings unlocked for a while: now and before.',
      optional: true,
      perm: RESTRICTION_PERMS,
      when: ({ restrictions }) => restrictions !== null,
      rows: ({ restrictions }) => [...(restrictions?.unlocks ?? []), ...(restrictions?.unlock_history ?? [])],
      fields: [
        text('setting', 'Setting', (u) => u.setting_label, { width: 'wide' }),
        time('from', 'From', (u) => u.starts_at),
        time('until', 'Until', (u) => u.ended_at ?? u.until),
        text('by', 'By', (u) => u.created_by),
        text('reason', 'Why', (u) => u.reason, { width: 'wide', multiline: true }),
      ],
      empty: 'No unlocks.',
    }),
    section<DeviceData, SwitchPort>({
      key: 'switch_ports',
      title: 'Switch ports',
      when: ({ d }) => d.type === 'switch' && !!d.switch,
      rows: ({ d }) => d.switch?.ports ?? [],
      fields: [
        text('name', 'Port', (p) => p.name),
        text('alias', 'Description', (p) => p.alias, { optional: true }),
        custom('state', 'State', (p) => (!p.admin_up ? { status: 'unknown', text: 'Disabled' } : p.oper_up ? { status: 'ok', text: 'Up' } : { status: 'warn', text: 'Down' })),
        num('speed', 'Speed (Mbps)', (p) => p.speed_mbps),
        bps('rx', 'In', (p) => p.rx_bps),
        bps('tx', 'Out', (p) => p.tx_bps),
        text('device', 'Connected device', (p) => p.connected_device?.hostname ?? p.neighbor),
        num('macs', 'MACs', (p) => p.macs.length, { optional: true }),
      ],
      empty: 'No ports reported.',
    }),
  ],
})
