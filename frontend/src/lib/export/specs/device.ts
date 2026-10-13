// One device: everything its page shows, one section per tab (summary, hardware, software, users, network, ports,
// sessions, logins, events, security).
import { api } from '@/lib/api'
import { activationStatus, antivirusStatus, formatRam } from '@/lib/device-columns'
import { absoluteTime, formatBytesGb, formatDuration, presentText } from '@/lib/format'
import { logonBadge, logonDomain, logonSource, logonTypeLabel } from '@/lib/logons'
import { groupOpenPorts, reachLabel, type PortGroup } from '@/lib/open-ports'
import {
  ADMIN_SOURCE_LABEL,
  bitlockerView,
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
  type DeviceEventItem,
} from '@/lib/pc-data'
import { riskStatus } from '@/lib/security'
import { deviceStatus, deviceTypeLabel, healthStatus, internetView, isRdpOnly, sessionStatus } from '@/lib/status'
import { formatMemMb, hasUsersView } from '@/lib/users'
import type { DeviceDetail, DeviceUser, LogonEvent, Printer, RdpSession, SecurityIssue, SwitchPort, LocalAdmin } from '@/lib/types'
import { custom, defineSpec, duration, list, mono, num, pct, section, status, text, time, where, yesNo, date, bps } from '../fields'
import { cutNote, fetchAllPages, istDayEnd, istDayStart } from '../model'
import type { ExportValue } from '../types'

const LIST_CAP = 2000

interface DeviceData {
  d: DeviceDetail
  logons: { items: LogonEvent[]; total: number } | null
  events: { items: DeviceEventItem[]; total: number } | null
}

type Disk = DeviceDetail['hardware']['disks'][number]
type Ip = DeviceDetail['ips'][number]
type Sw = DeviceDetail['software'][number]

/** A details section from label / value pairs: each pair is a field the admin can untick. */
function pairs(keys: [string, string, (d: DeviceDetail) => ExportValue, boolean?][]) {
  return keys.map(([key, label, get, optional]) => custom<DeviceDetail>(key, label, get, { optional }))
}

function sessionWhere(s: RdpSession): string | null {
  return where(s.client_branch_name, s.client_room_name)
}

export const spec = defineSpec<DeviceData>({
  page: 'device',
  title: 'Device',
  titleFrom: ({ d }) => (presentText(d.alias) ? `${d.alias} (${d.hostname})` : d.hostname),
  subtitleFrom: ({ d }) =>
    [deviceTypeLabel[d.type], where(d.branch_name, d.room_name), d.primary_ip].filter(Boolean).join(' · ') || null,
  filters: [
    { key: 'from', label: 'Logins and events from', type: 'date', default: '' },
    { key: 'to', label: 'Logins and events to', type: 'date', default: '' },
  ],
  load: async ({ params, filters, signal, progress }) => {
    const id = Number(params.id)
    const d = await api.device(id)
    const agentless = isRdpOnly(d)
    const from = istDayStart(filters.from)
    const to = istDayEnd(filters.to)
    const [logons, events] = await Promise.all([
      agentless
        ? Promise.resolve(null)
        : fetchAllPages((offset, limit) => api.logons({ device_id: id, from, to, limit, offset }), {
            cap: LIST_CAP,
            signal,
            onProgress: (n, total) => progress(`Loading logins: ${n} of ${total}`),
          }).catch(() => null),
      !agentless && hasPcDataTabs(d) && d.os_family !== 'linux'
        ? fetchAllPages((offset, limit) => pcDataApi.events(id, [], limit, offset), { cap: LIST_CAP, pageSize: 200, signal }).catch(() => null)
        : Promise.resolve(null),
    ])
    return { d, logons, events }
  },
  sections: [
    section<DeviceData, DeviceDetail>({
      key: 'summary',
      title: 'Summary',
      kind: 'details',
      description: 'Name, status, place, address, users and agent.',
      rows: ({ d }) => [d],
      fields: pairs([
        ['name', 'Name', (d) => presentText(d.alias)],
        ['hostname', 'Windows name', (d) => d.hostname],
        ['type', 'Type', (d) => deviceTypeLabel[d.type]],
        ['status', 'Status', (d) => ({ status: deviceStatus(d).kind, text: deviceStatus(d).label })],
        ['internet', 'Internet', (d) => ({ status: internetView(d).kind, text: internetView(d).label })],
        ['health', 'Health', (d) => ({ status: healthStatus[d.health].kind, text: healthStatus[d.health].label })],
        ['where', 'Branch › Room', (d) => where(d.branch_name, d.room_name) ?? 'No room yet'],
        ['serves', 'Serves', (d) => d.serves_branch_name, true],
        ['category', 'Category', (d) => d.category?.name],
        ['ip', 'IP address', (d) => d.primary_ip],
        ['os', 'Operating system', (d) => presentText(d.os.name) ?? d.os_name],
        ['logged_in', 'Logged-in user', (d) => (d.users_totals ? list((d.users ?? []).map((u) => u.username)) ?? 'No one' : d.logged_in_user)],
        ['assigned', 'User (PC helper)', (d) => d.assigned_user],
        ['department', 'Department', (d) => d.department],
        ['asset', 'Asset tag', (d) => d.asset_tag],
        ['seen', 'Last seen', (d) => absoluteTime(d.last_seen_at)],
        ['used', 'Last used', (d) => absoluteTime(d.last_input_at)],
        ['uptime', 'Uptime', (d) => (d.uptime_seconds != null ? formatDuration(d.uptime_seconds) : null)],
        ['agent', 'Orbit agent', (d) => d.agent_version],
        ['serial', 'Serial', (d) => d.serial],
        ['notes', 'Notes', (d) => d.notes, true],
      ]),
    }),
    section<DeviceData, DeviceDetail>({
      key: 'hardware',
      title: 'Hardware',
      kind: 'details',
      description: 'Maker, processor, memory, screens, keyboard and mouse.',
      when: ({ d }) => !isRdpOnly(d),
      rows: ({ d }) => [d],
      fields: pairs([
        ['model', 'Maker and model', (d) => makerAndModel(d.hardware.manufacturer, d.hardware.model) || null],
        ['cpu', 'Processor', (d) => (d.hardware.cpu ? `${d.hardware.cpu}${d.hardware.cpu_cores ? ` (${d.hardware.cpu_cores} cores)` : ''}` : null)],
        ['ram', 'RAM', (d) => (d.hardware.ram_gb != null ? formatRam(d.hardware.ram_gb) : null)],
        ['chassis', 'Chassis', (d) => presentText(d.hardware.chassis ?? null)],
        ['bios', 'BIOS serial', (d) => d.hardware.bios_serial],
        ['monitors', 'Monitors', (d) => (d.hardware.monitors ? list(d.hardware.monitors.map(monitorText), '; ') ?? 'None' : null)],
        ['keyboards', 'Keyboards', (d) => (d.hardware.peripherals ? namesText(d.hardware.peripherals.keyboards, 'keyboards') : null), true],
        ['mice', 'Mice', (d) => (d.hardware.peripherals ? namesText(d.hardware.peripherals.mice, 'mice') : null), true],
        ['link', 'Network link', (d) => (d.hardware.network_link ? linkText(d.hardware.network_link) : null)],
      ]),
    }),
    section<DeviceData, Disk>({
      key: 'disks',
      title: 'Disks',
      when: ({ d }) => !isRdpOnly(d),
      rows: ({ d }) => d.hardware.disks,
      fields: [
        mono('name', 'Drive', (x) => x.name),
        custom('size', 'Size', (x) => formatBytesGb(x.size_gb), { align: 'right', width: 'narrow' }),
        custom('free', 'Free', (x) => formatBytesGb(x.free_gb), { align: 'right', width: 'narrow' }),
        custom('used', 'Used', (x) => (x.size_gb > 0 ? `${Math.round(((x.size_gb - x.free_gb) / x.size_gb) * 100)}%` : null), { align: 'right', width: 'narrow' }),
        text('media', 'Media', (x) => x.media),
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
    section<DeviceData, DeviceDetail>({
      key: 'os',
      title: 'Operating system',
      kind: 'details',
      when: ({ d }) => !isRdpOnly(d),
      rows: ({ d }) => [d],
      fields: pairs([
        ['name', 'Name', (d) => d.os.name],
        ['version', 'Version', (d) => d.os.version],
        ['build', 'Build', (d) => d.os.build],
        ['kernel', 'Kernel', (d) => d.os.kernel, true],
        ['installed', 'Installed', (d) => absoluteTime(d.os.install_date)],
        ['boot', 'Last start', (d) => absoluteTime(d.os.last_boot_at)],
        [
          'activation',
          'Windows activation',
          (d) =>
            d.windows_activation
              ? {
                  status: activationStatus[d.windows_activation.status].kind,
                  text: [activationStatus[d.windows_activation.status].label, d.windows_activation.channel, d.windows_activation.product]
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
      fields: pairs([
        [
          'antivirus',
          'Antivirus',
          (d) => {
            const a = d.security.antivirus
            if (a) return { status: !a.enabled ? 'crit' : a.up_to_date ? 'ok' : 'warn', text: `${a.name}: ${!a.enabled ? 'off' : a.up_to_date ? 'on, up to date' : 'on, out of date'}` }
            return d.antivirus ? { status: antivirusStatus[d.antivirus.state].kind, text: antivirusStatus[d.antivirus.state].label } : null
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
        text('source', 'From', (a) => ADMIN_SOURCE_LABEL[a.source]),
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
        status('state', 'State', (u) => sessionStatus[u.state]),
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
    section<DeviceData, RdpSession & { ended?: boolean }>({
      key: 'sessions',
      title: 'RDP sessions',
      description: 'Sessions now and the latest ended ones.',
      when: ({ d }) => d.sessions.length > 0 || (d.session_history?.length ?? 0) > 0 || d.type === 'rdp_server' || !!d.session_host,
      rows: ({ d }) => [...d.sessions, ...(d.session_history ?? [])],
      fields: [
        text('server', 'Server', (s) => s.server_name),
        text('user', 'User', (s) => s.username),
        custom('state', 'State', (s) => (s.ended_at ? { status: 'unknown', text: 'Ended' } : { status: sessionStatus[s.state].kind, text: sessionStatus[s.state].label })),
        text('client', 'Client PC', (s) => list([s.client_name, s.client_ip], ' · ')),
        text('where', 'Client branch › room', (s) => sessionWhere(s), { optional: true }),
        time('logon', 'Signed in', (s) => s.logon_at),
        time('ended', 'Ended', (s) => s.ended_at),
        duration('idle', 'Idle', (s) => s.idle_seconds, { optional: true }),
      ],
      empty: 'No RDP sessions.',
    }),
    section<DeviceData, LogonEvent>({
      key: 'logins',
      title: 'Logins',
      description: 'Windows logons, logoffs, locks and failed logons.',
      when: ({ d }) => !isRdpOnly(d),
      rows: ({ logons }) => logons?.items ?? [],
      note: ({ logons }) => (logons ? cutNote(logons.items.length, logons.total, 'login events') : 'Login history could not be loaded.'),
      fields: [
        time('at', 'Time', (e) => e.at),
        status('event', 'Event', (e) => logonBadge(e)),
        text('user', 'User', (e) => (logonDomain(e) ? `${logonDomain(e)}\\${e.username}` : e.username)),
        text('type', 'Logon type', (e) => logonTypeLabel(e)),
        text('from', 'From', (e) => {
          const s = logonSource(e)
          return s.kind === 'local' ? s.text : list([s.host, s.ip], ' · ')
        }, { width: 'wide' }),
      ],
      empty: 'No login events in this period.',
    }),
    section<DeviceData, DeviceEventItem>({
      key: 'events',
      title: 'Events',
      description: 'USB drives, crashes, admin and hardware changes.',
      when: ({ events }) => events !== null,
      rows: ({ events }, f) => {
        const from = istDayStart(f.from)
        const to = istDayEnd(f.to)
        return (events?.items ?? []).filter((e) => (!from || e.at >= from) && (!to || e.at <= to))
      },
      note: ({ events }) => (events ? cutNote(events.items.length, events.total, 'events') : null),
      fields: [
        time('at', 'Time', (e) => e.at),
        custom('kind', 'Event', (e) => ({ status: EVENT_KIND_STATUS[e.kind], text: EVENT_KIND_LABEL[e.kind] })),
        text('title', 'What happened', (e) => e.title, { width: 'wide' }),
        text('detail', 'Details', (e) => list(eventDetailRows(e).map(([k, v]) => `${k}: ${v}`), '; '), { width: 'wide' }),
      ],
      empty: 'No events in this period.',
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
