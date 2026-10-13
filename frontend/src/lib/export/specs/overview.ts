// Overview: the counts of the dashboard's tiles, each branch, and the recent events.
import { api } from '@/lib/api'
import { deviceTypeLabel } from '@/lib/status'
import type { LineCounts, OrbitEvent, Overview } from '@/lib/types'
import { custom, defineSpec, num, section, text, time } from '../fields'
import type { ExportStatus } from '../types'

interface Tile {
  what: string
  value: string
  detail: string | null
  state: ExportStatus | null
}

function lineTile(what: string, c: LineCounts | undefined): Tile {
  const counts = c ?? { total: 0, up: 0, degraded: 0, down: 0 }
  const unknown = Math.max(0, counts.total - counts.up - counts.degraded - counts.down)
  return {
    what,
    value: `${counts.up} of ${counts.total} up`,
    detail: [counts.degraded ? `${counts.degraded} degraded` : null, counts.down ? `${counts.down} down` : null, unknown ? `${unknown} no data yet` : null]
      .filter(Boolean)
      .join(', ') || null,
    state: counts.total === 0 ? null : counts.down > 0 ? { status: 'crit', text: 'Down' } : counts.degraded > 0 ? { status: 'warn', text: 'Degraded' } : { status: 'ok', text: 'OK' },
  }
}

function tiles(o: Overview): Tile[] {
  const r = o.rdp_servers
  const i = o.internet
  const f = o.firewalls
  const hosts = r.hosts_by_type
    ? Object.entries(r.hosts_by_type)
        .map(([t, n]) => `${n} ${deviceTypeLabel[t as keyof typeof deviceTypeLabel] ?? t}`)
        .join(', ')
    : null
  return [
    {
      what: 'Systems up',
      value: `${o.systems.online} of ${o.systems.total}`,
      detail: o.systems.offline ? `${o.systems.offline} offline` : null,
      state: o.systems.offline > 0 ? { status: 'warn', text: `${o.systems.offline} offline` } : { status: 'ok', text: 'All up' },
    },
    { what: 'RDP hosts up', value: `${r.online} of ${r.total}`, detail: hosts, state: r.offline > 0 ? { status: 'crit', text: `${r.offline} offline` } : { status: 'ok', text: 'All up' } },
    {
      what: 'RDP sessions',
      value: String(r.sessions_active + r.sessions_idle + r.sessions_disconnected),
      detail: `${r.sessions_active} active, ${r.sessions_idle} idle, ${r.sessions_disconnected} disconnected`,
      state: null,
    },
    {
      what: 'Internet OK',
      value: String(i.internet_ok),
      detail: [`${i.lan_only} LAN only`, i.lan_only_expected ? `${i.lan_only_expected} LAN only (expected)` : null, `${i.offline} offline`, `${i.unknown} unknown`]
        .filter(Boolean)
        .join(', '),
      state: i.lan_only > 0 ? { status: 'warn', text: `${i.lan_only} LAN only` } : { status: 'ok', text: 'OK' },
    },
    lineTile('Trading lines up', o.lines.exchange),
    lineTile('Internet lines up', o.lines.internet ?? o.lines),
    {
      what: 'Firewalls healthy',
      value: `${f.ok} of ${f.total}`,
      detail: [f.warning ? `${f.warning} warning` : null, f.critical ? `${f.critical} critical` : null, f.unknown ? `${f.unknown} unknown` : null].filter(Boolean).join(', ') || null,
      state: f.total === 0 ? null : f.critical > 0 ? { status: 'crit', text: 'Critical' } : f.warning > 0 ? { status: 'warn', text: 'Warning' } : { status: 'ok', text: 'Healthy' },
    },
    { what: 'Waiting for approval', value: String(o.pending_devices), detail: o.unknown_devices ? `${o.unknown_devices} unknown devices found` : null, state: null },
  ]
}

const SEVERITY: Record<OrbitEvent['severity'], ExportStatus> = {
  critical: { status: 'crit', text: 'Critical' },
  warning: { status: 'warn', text: 'Warning' },
  info: { status: 'info', text: 'Info' },
}

export const spec = defineSpec<Overview>({
  page: 'overview',
  title: 'Network overview',
  load: () => api.overview(),
  sections: [
    section<Overview, Tile>({
      key: 'tiles',
      title: 'At a glance',
      rows: (o) => tiles(o),
      fields: [
        text('what', 'What', (t) => t.what, { width: 'wide' }),
        text('value', 'Now', (t) => t.value),
        custom('state', 'State', (t) => t.state),
        text('detail', 'Detail', (t) => t.detail, { width: 'wide' }),
      ],
    }),
    section<Overview, Overview['branches'][number]>({
      key: 'branches',
      title: 'Branches',
      description: 'Online systems per branch.',
      rows: (o) => o.branches,
      fields: [
        text('name', 'Branch', (b) => b.name, { width: 'wide' }),
        text('code', 'Code', (b) => b.code, { width: 'narrow' }),
        num('online', 'Online', (b) => b.online),
        num('total', 'Total', (b) => b.total),
        custom('pct', 'Online %', (b) => (b.total ? `${Math.round((b.online / b.total) * 100)}%` : null), { align: 'right', width: 'narrow' }),
      ],
      empty: 'No branches yet.',
    }),
    section<Overview, OrbitEvent>({
      key: 'events',
      title: 'Recent events',
      rows: (o) => o.recent_events,
      fields: [
        time('at', 'Time', (e) => e.at),
        custom('severity', 'Severity', (e) => SEVERITY[e.severity], { width: 'narrow' }),
        text('title', 'Event', (e) => e.title, { width: 'wide' }),
        text('outcome', 'Since', (e) => e.outcome ?? null, { optional: true }),
      ],
      empty: 'All quiet: no recent events.',
    }),
  ],
})
