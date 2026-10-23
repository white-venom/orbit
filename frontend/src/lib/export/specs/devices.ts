// Devices list: the table with every column of the page (and its filters).
import { api } from '@/lib/api'
import { categoryApi, NO_CATEGORY_LABEL } from '@/lib/categories'
import {
  ACTIVATION_FILTERS,
  activationStatus,
  ANTIVIRUS_FILTERS,
  antivirusListStatus,
  antivirusListText,
  AV_RISK_FILTERS,
  brandLabel,
  cpuLabel,
  formatRam,
  hasMultipleMonitors,
  MONITOR_FILTERS,
} from '@/lib/device-columns'
import { downUpLabel, DATA_SORT_LABEL } from '@/lib/data-usage'
import { formatBps, formatBytesGb } from '@/lib/format'
import { notReportedLabel } from '@/lib/security'
import { deviceStatus, deviceTypeLabel, internetView } from '@/lib/status'
import type { DeviceSummary, DeviceType } from '@/lib/types'
import { custom, defineSpec, duration, mono, num, section, status, text, time, where } from '../fields'
import { cutNote, fetchAllPages, ROW_CAP } from '../model'

const TYPES: DeviceType[] = ['pc', 'shared_pc', 'server', 'rdp_server', 'rdp_client', 'switch', 'printer', 'firewall', 'other', 'unknown']

export const DEVICE_TYPE_OPTIONS = TYPES.map((t) => ({ value: t, label: deviceTypeLabel[t] }))

export const STATUS_OPTIONS = [
  { value: 'online', label: 'Online' },
  { value: 'offline', label: 'Offline' },
  { value: 'unknown', label: 'Unknown' },
]

/** The Devices table's columns for a PDF (also used by the Pending and RDP-related exports). */
export function deviceFields() {
  return [
    text<DeviceSummary>('hostname', 'Hostname', (d) => d.hostname, { width: 'wide' }),
    status<DeviceSummary>('status', 'Status', (d) => deviceStatus(d)),
    text<DeviceSummary>('type', 'Type', (d) => deviceTypeLabel[d.type], { width: 'narrow' }),
    text<DeviceSummary>('category', 'Category', (d) => d.category?.name, { optional: true }),
    text<DeviceSummary>('where', 'Branch › Room', (d) => where(d.branch_name, d.room_name) ?? 'No room yet', { width: 'wide' }),
    mono<DeviceSummary>('ip', 'IP address', (d) => d.primary_ip),
    status<DeviceSummary>('internet', 'Internet', (d) => internetView(d)),
    time<DeviceSummary>('used', 'Last used', (d) => d.last_input_at),
    time<DeviceSummary>('seen', 'Last seen', (d) => d.last_seen_at, { optional: true }),
    text<DeviceSummary>('user', 'Logged-in user', (d) => d.logged_in_user, { optional: true }),
    text<DeviceSummary>('assigned_user', 'User (PC helper)', (d) => d.assigned_user),
    text<DeviceSummary>('alias', 'Name (PC helper)', (d) => d.alias, { optional: true }),
    text<DeviceSummary>('department', 'Department', (d) => d.department, { optional: true }),
    text<DeviceSummary>('asset_tag', 'Asset tag', (d) => d.asset_tag, { optional: true }),
    num<DeviceSummary>('users', 'Users', (d) => d.users_count, { optional: true }),
    custom<DeviceSummary>('data', 'Data today (down / up)', (d) => (d.data_today ? downUpLabel(d.data_today) : null), { optional: true, align: 'right' }),
    duration<DeviceSummary>('uptime', 'Uptime', (d) => d.uptime_seconds, { optional: true }),
    text<DeviceSummary>('os', 'Operating system', (d) => d.os_name, { optional: true, width: 'wide' }),
    text<DeviceSummary>('brand', 'Brand', (d) => brandLabel(d.manufacturer), { optional: true }),
    text<DeviceSummary>('model', 'Model', (d) => d.model, { optional: true }),
    text<DeviceSummary>('cpu', 'Processor', (d) => cpuLabel(d.cpu), { optional: true, width: 'wide' }),
    custom<DeviceSummary>('ram', 'RAM', (d) => (d.ram_gb != null ? formatRam(d.ram_gb) : null), { optional: true, align: 'right', width: 'narrow' }),
    custom<DeviceSummary>(
      'storage',
      'Storage (free)',
      (d) => (d.storage_total_gb != null ? `${formatBytesGb(d.storage_total_gb)}${d.storage_free_gb != null ? ` (${formatBytesGb(d.storage_free_gb)} free)` : ''}` : null),
      { optional: true, align: 'right' },
    ),
    num<DeviceSummary>('monitors', 'Monitors', (d) => d.monitors_count, { optional: true }),
    text<DeviceSummary>('specs', 'PC specs', (d) => d.specs?.line, { width: 'wide' }),
    custom<DeviceSummary>(
      'antivirus',
      'Antivirus',
      (d) => (d.antivirus ? { status: antivirusListStatus(d.antivirus).kind, text: antivirusListText(d.antivirus) } : null),
      { width: 'wide' },
    ),
    custom<DeviceSummary>(
      'activation',
      'Windows activation',
      (d) =>
        d.windows_activation
          ? {
              status: activationStatus[d.windows_activation.status].kind,
              text: `${activationStatus[d.windows_activation.status].label}${d.windows_activation.channel ? ` · ${d.windows_activation.channel}` : ''}`,
            }
          : null,
      { optional: true },
    ),
    mono<DeviceSummary>('serial', 'Serial', (d) => d.serial, { optional: true }),
    // The page's live "Network down / up" column (the rate when the list was loaded).
    custom<DeviceSummary>('net', 'Network now (down / up)', (d) => (d.rx_bps == null && d.tx_bps == null ? null : `${formatBps(d.rx_bps)} / ${formatBps(d.tx_bps)}`), {
      optional: true,
      align: 'right',
    }),
  ]
}

interface DevicesData {
  items: DeviceSummary[]
  total: number
}

export const spec = defineSpec<DevicesData>({
  page: 'devices',
  title: 'Devices',
  filters: [
    { key: 'q', label: 'Search', type: 'text', placeholder: 'Hostname, IP, serial or user' },
    { key: 'branch_id', label: 'Branch', type: 'branch' },
    { key: 'room_id', label: 'Room', type: 'room' },
    { key: 'type', label: 'Type', type: 'select', options: DEVICE_TYPE_OPTIONS, allLabel: 'All types' },
    {
      key: 'category',
      label: 'Category',
      type: 'select',
      options: [{ value: '0', label: NO_CATEGORY_LABEL }],
      loadOptions: async () => (await categoryApi.list()).items.map((c) => ({ value: String(c.id), label: c.name })),
      allLabel: 'All categories',
    },
    { key: 'online', label: 'Status', type: 'select', options: STATUS_OPTIONS, allLabel: 'Any status' },
    {
      key: 'internet',
      label: 'Internet',
      type: 'select',
      options: [
        { value: 'internet_ok', label: 'Internet OK' },
        { value: 'lan_only', label: 'LAN only' },
        { value: 'lan_only_expected', label: 'LAN only (expected)' },
        { value: 'offline', label: 'Offline' },
        { value: 'unknown', label: 'Unknown' },
      ],
      allLabel: 'Any internet',
    },
    { key: 'antivirus', label: 'Antivirus', type: 'select', options: ANTIVIRUS_FILTERS, allLabel: 'Any antivirus' },
    { key: 'av_risk', label: 'Antivirus risk', type: 'select', options: AV_RISK_FILTERS, allLabel: 'Any risk' },
    { key: 'activation', label: 'Windows activation', type: 'select', options: ACTIVATION_FILTERS, allLabel: 'Any activation' },
    { key: 'monitors', label: 'Monitors', type: 'select', options: MONITOR_FILTERS, allLabel: 'Any number' },
    {
      key: 'not_reported',
      label: 'Not reported',
      type: 'select',
      options: Object.entries(notReportedLabel).map(([value, label]) => ({ value, label })),
      allLabel: 'Anything',
    },
    { key: 'network', label: 'Network', type: 'text', placeholder: '192.168.5.0/24' },
    { key: 'sort', label: 'Order', type: 'select', options: [{ value: 'data_today', label: DATA_SORT_LABEL }], allLabel: 'By hostname' },
  ],
  load: async ({ filters, signal, progress }) => {
    const q = {
      q: filters.q,
      branch_id: filters.branch_id,
      room_id: filters.room_id,
      type: filters.type,
      category_id: filters.category,
      online: filters.online,
      internet: filters.internet,
      antivirus: filters.antivirus,
      av_risk: filters.av_risk,
      activation: filters.activation,
      not_reported: filters.not_reported,
      network: filters.network,
      sort: filters.sort,
    }
    const r = await fetchAllPages((offset, limit) => api.devices({ ...q, limit, offset }), {
      signal,
      onProgress: (n, total) => progress(`Loading devices: ${n} of ${total}`),
    })
    return r
  },
  sections: [
    section<DevicesData, DeviceSummary>({
      key: 'devices',
      title: 'Devices',
      description: 'One row per device, with the columns you pick.',
      perm: 'devices.view',
      rows: (d, f) => {
        const rows = f.monitors ? d.items.filter(hasMultipleMonitors) : d.items
        return f.sort === 'data_today' ? rows : [...rows].sort((a, b) => a.hostname.localeCompare(b.hostname, undefined, { numeric: true }))
      },
      note: (d, f) => (f.monitors ? null : cutNote(Math.min(d.items.length, ROW_CAP), d.total, 'devices', 'first', 'Pick a branch, room or type to export the rest.')),
      // The server's count, unless the monitors filter (applied here) leaves some of them out.
      total: (d, f) => (f.monitors ? undefined : d.total),
      fields: deviceFields(),
      empty: 'No devices match these filters.',
    }),
  ],
})
