// Firewalls: health, internet lines (WAN ports), VPN tunnels and log intake. Never any saved SNMP or API login (the API
// does not return them either).
import { api } from '@/lib/api'
import { formatNumber } from '@/lib/format'
import { BRAND_LABEL, connectionView, intakeSummary } from '@/lib/firewall'
import { healthStatus, lineStatus, onlineStatus } from '@/lib/status'
import type { Firewall, LogIntake } from '@/lib/types'
import { bps, custom, defineSpec, duration, mono, num, pct, section, status, text } from '../fields'

interface FirewallsData {
  items: Firewall[]
  intake: LogIntake | null
}

interface WanRow {
  firewall: string
  port: string
  state: Firewall['wan'][number]['state']
  rx: number | null
  tx: number | null
}

interface VpnRow {
  firewall: string
  tunnel: string
  up: boolean
}

interface IntakeRow {
  text: string
}

const connText = (f: Firewall, part: 'snmp' | 'api') => connectionView(f, part).label
const connStatus = (f: Firewall, part: 'snmp' | 'api') => {
  const v = connectionView(f, part)
  return { status: v.kind === 'ok' ? ('ok' as const) : v.kind === 'fail' ? ('crit' as const) : ('unknown' as const), text: v.label }
}

export const spec = defineSpec<FirewallsData>({
  page: 'firewalls',
  title: 'Firewalls',
  load: async () => {
    const r = await api.firewalls()
    return { items: r.items, intake: r.intake ?? null }
  },
  sections: [
    section<FirewallsData, Firewall>({
      key: 'firewalls',
      title: 'Firewalls',
      description: 'One row per firewall with its health.',
      rows: (d) => d.items,
      fields: [
        text<Firewall>('name', 'Name', (f) => f.name, { width: 'wide' }),
        text<Firewall>('brand', 'Brand', (f) => BRAND_LABEL[f.brand]),
        text<Firewall>('model', 'Model', (f) => f.model, { optional: true }),
        mono<Firewall>('ip', 'Management IP', (f) => f.mgmt_ip),
        text<Firewall>('branch', 'Branch', (f) => f.branch_name),
        status<Firewall>('online', 'Status', (f) => onlineStatus[f.online]),
        status<Firewall>('health', 'Health', (f) => healthStatus[f.health]),
        pct<Firewall>('cpu', 'CPU', (f) => f.cpu_pct),
        pct<Firewall>('mem', 'Memory', (f) => f.mem_pct),
        num<Firewall>('sessions', 'Sessions', (f) => f.sessions),
        duration<Firewall>('uptime', 'Uptime', (f) => f.uptime_seconds),
        num<Firewall>('threats', 'Threats blocked (24h)', (f) => f.threats_24h, { optional: true }),
        mono<Firewall>('firmware', 'Firmware', (f) => f.firmware, { optional: true }),
        custom<Firewall>('snmp', 'SNMP', (f) => connStatus(f, 'snmp'), { optional: true }),
        custom<Firewall>('api', 'API', (f) => connStatus(f, 'api'), { optional: true }),
        text<Firewall>('snmp_why', 'SNMP problem', (f) => connectionView(f, 'snmp').reason, { optional: true, width: 'wide' }),
        text<Firewall>('api_why', 'API problem', (f) => connectionView(f, 'api').reason, { optional: true, width: 'wide' }),
        custom<Firewall>('conn', 'Connections', (f) => `SNMP ${connText(f, 'snmp')}; API ${connText(f, 'api')}`, { optional: true, width: 'wide' }),
      ],
      empty: 'No firewalls added yet.',
    }),
    section<FirewallsData, WanRow>({
      key: 'wan',
      title: 'Internet lines (WAN ports)',
      description: 'Each WAN port of each firewall, with its traffic.',
      rows: (d) => d.items.flatMap((f) => f.wan.map((w) => ({ firewall: f.name, port: w.name, state: w.state, rx: w.rx_bps, tx: w.tx_bps }))),
      fields: [
        text<WanRow>('firewall', 'Firewall', (r) => r.firewall, { width: 'wide' }),
        mono<WanRow>('port', 'Port', (r) => r.port),
        status<WanRow>('state', 'State', (r) => lineStatus[r.state]),
        bps<WanRow>('rx', 'Download', (r) => r.rx),
        bps<WanRow>('tx', 'Upload', (r) => r.tx),
      ],
      empty: 'No internet line is linked to a firewall.',
    }),
    section<FirewallsData, VpnRow>({
      key: 'vpn',
      title: 'VPN tunnels',
      rows: (d) => d.items.flatMap((f) => f.vpn_tunnels.map((t) => ({ firewall: f.name, tunnel: t.name, up: t.up }))),
      fields: [
        text<VpnRow>('firewall', 'Firewall', (r) => r.firewall, { width: 'wide' }),
        text<VpnRow>('tunnel', 'Tunnel', (r) => r.tunnel, { width: 'wide' }),
        custom<VpnRow>('state', 'State', (r) => (r.up ? { status: 'ok', text: 'Up' } : { status: 'crit', text: 'Down' }), { width: 'narrow' }),
      ],
      empty: 'No VPN tunnels reported.',
    }),
    section<FirewallsData, IntakeRow>({
      key: 'intake',
      title: 'Log intake',
      description: 'What the syslog and SNMP trap receivers took in and dropped.',
      optional: true,
      when: (d) => d.intake !== null,
      rows: (d) => (d.intake ? intakeSummary(d.intake).parts.map((t) => ({ text: t })) : []),
      note: (d) => (d.intake ? `Last ${formatNumber(d.intake.window_hours)} hours.` : null),
      fields: [text<IntakeRow>('text', 'Counter', (r) => r.text, { width: 'wide' })],
    }),
  ],
})
