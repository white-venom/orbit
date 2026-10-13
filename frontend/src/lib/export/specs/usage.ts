// Internet usage: top sites (firewall logs), top devices on the internet and top data users (network cards).
import { api } from '@/lib/api'
import {
  formatBytes,
  purposeSplit,
  RANGE_LABEL,
  siteDetail,
  siteLabel,
  type FleetSite,
  type FleetSites,
  type SiteRange,
  type TopSource,
  type TopUser,
  type TopUsers,
} from '@/lib/data-usage'
import { deviceTypeLabel } from '@/lib/status'
import { custom, defineSpec, num, section, text, where } from '../fields'

interface UsageData {
  range: SiteRange
  sites: FleetSites
  users: TopUsers | null
}

const bytes = <R>(get: (r: R) => number | null | undefined) => (r: R) => formatBytes(get(r))

export const spec = defineSpec<UsageData>({
  page: 'usage',
  title: 'Internet usage',
  filters: [
    {
      key: 'range',
      label: 'Period',
      type: 'select',
      options: (Object.keys(RANGE_LABEL) as SiteRange[]).map((v) => ({ value: v, label: RANGE_LABEL[v] })),
      default: 'today',
    },
  ],
  load: async ({ filters }) => {
    const range = (filters.range === '7d' || filters.range === '30d' ? filters.range : 'today') as SiteRange
    const [sites, users] = await Promise.all([
      api.fleetSites(range, 100),
      api.topDataUsers({ range, kind: 'pcs', limit: 50 }).catch(() => null),
    ])
    return { range, sites, users }
  },
  subtitleFrom: (d) => {
    const t = d.sites.total
    return d.sites.source === 'none'
      ? RANGE_LABEL[d.range]
      : `${RANGE_LABEL[d.range]}: ${formatBytes(t.rx_bytes)} down, ${formatBytes(t.tx_bytes)} up through the firewalls`
  },
  sections: [
    section<UsageData, FleetSite>({
      key: 'sites',
      title: 'Top sites',
      description: 'From the firewalls\' traffic logs.',
      rows: (d) => d.sites.items,
      note: (d) => (d.sites.more > 0 ? `${d.sites.more} smaller sites are not listed (included in the totals).` : null),
      fields: [
        text<FleetSite>('site', 'Site', (s) => siteLabel(s.site), { width: 'wide' }),
        text<FleetSite>('detail', 'Category and app', (s) => siteDetail(s), { optional: true, width: 'wide' }),
        custom<FleetSite>('rx', 'Download', bytes((s) => s.rx_bytes), { align: 'right', width: 'narrow' }),
        custom<FleetSite>('tx', 'Upload', bytes((s) => s.tx_bytes), { align: 'right', width: 'narrow' }),
        num<FleetSite>('devices', 'Devices', (s) => s.devices),
        num<FleetSite>('sessions', 'Connections', (s) => s.sessions, { optional: true }),
        text<FleetSite>('share', 'Share', (s) => `${s.share_pct.toFixed(s.share_pct < 10 ? 1 : 0)}%`, { align: 'right', width: 'narrow' }),
        text<FleetSite>('top', 'Top devices', (s) => s.top_devices.map((x) => x.hostname ?? x.ip).filter(Boolean).join(', ') || null, {
          optional: true,
          width: 'wide',
        }),
      ],
      empty: 'No internet traffic in this period (or the firewalls send no traffic logs yet).',
    }),
    section<UsageData, TopSource>({
      key: 'devices',
      title: 'Top devices on the internet',
      description: 'By the firewall logs: internet traffic only.',
      rows: (d) => d.sites.top_devices,
      fields: [
        text<TopSource>('device', 'Device', (x) => x.hostname ?? x.ip, { width: 'wide' }),
        text<TopSource>('ip', 'IP address', (x) => x.ip, { optional: true, mono: true }),
        text<TopSource>('where', 'Branch › Room', (x) => where(x.branch_name, x.room_name), { width: 'wide' }),
        custom<TopSource>('rx', 'Download', bytes((x) => x.rx_bytes), { align: 'right', width: 'narrow' }),
        custom<TopSource>('tx', 'Upload', bytes((x) => x.tx_bytes), { align: 'right', width: 'narrow' }),
        num<TopSource>('sessions', 'Connections', (x) => x.sessions),
      ],
      empty: 'No internet traffic in this period.',
    }),
    section<UsageData, TopUser>({
      key: 'users',
      title: 'Top data users',
      description: 'PCs by their network cards: all traffic, office and trading included.',
      when: (d) => d.users !== null,
      rows: (d) => d.users?.items ?? [],
      fields: [
        text<TopUser>('device', 'Device', (u) => u.hostname, { width: 'wide' }),
        text<TopUser>('type', 'Type', (u) => deviceTypeLabel[u.type], { optional: true }),
        text<TopUser>('where', 'Branch › Room', (u) => where(u.branch_name, u.room_name), { width: 'wide' }),
        custom<TopUser>('total', 'Data used', bytes((u) => u.rx_bytes + u.tx_bytes), { align: 'right', width: 'narrow' }),
        custom<TopUser>('rx', 'Download', bytes((u) => u.rx_bytes), { align: 'right', width: 'narrow' }),
        custom<TopUser>('tx', 'Upload', bytes((u) => u.tx_bytes), { align: 'right', width: 'narrow' }),
        text<TopUser>('split', 'By network', (u) => purposeSplit(u.purposes) || null, { width: 'wide' }),
      ],
      empty: 'No numbers yet.',
    }),
  ],
})
