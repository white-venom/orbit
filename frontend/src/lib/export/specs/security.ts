// Security: the status tiles, risky ports, the issue list and disk health.
import { api } from '@/lib/api'
import { diskHealthApi, diskStateLabel, diskStatusKind, type FleetDisk, type FleetDiskHealth } from '@/lib/disk-health'
import {
  filterIssues,
  issueKindLabel,
  riskStatus,
  securityTiles,
  severityFilterLabel,
  SEVERITY_ORDER,
  type KindFilter,
  type SeverityFilter,
} from '@/lib/security'
import type { FleetIssue, SecurityFleet, SecurityIssueKind } from '@/lib/types'
import { custom, defineSpec, num, section, status, text, where } from '../fields'

interface SecurityData {
  fleet: SecurityFleet
  disks: FleetDiskHealth | null
}

type PortRow = SecurityFleet['risky_ports'][number]

interface TileRow {
  label: string
  problem: number | null
  of: number | null
  detail: string | null
}

const SEVERITIES: SeverityFilter[] = ['actionable', 'all', 'critical', 'warning', 'info']
const KINDS = Object.keys(issueKindLabel) as SecurityIssueKind[]

function parts(...p: [string, number | undefined][]): string | null {
  const out = p.filter(([, n]) => n).map(([l, n]) => `${n} ${l}`)
  return out.length ? out.join(', ') : null
}

function tileRows(fleet: SecurityFleet): TileRow[] {
  const t = securityTiles(fleet)
  const rows: TileRow[] = [
    { label: 'Devices with issues', problem: t.withIssues, of: t.devices, detail: parts(['critical', t.critical], ['warning', t.warning]) },
    {
      label: 'Antivirus off or outdated',
      problem: t.antivirusBad,
      of: t.windowsDevices,
      detail: parts(['off', t.antivirusOff], ['outdated', t.antivirusOutdated], ['not reported', t.antivirusUnknown]),
    },
    {
      label: 'Updates pending',
      problem: t.updatesPending,
      of: t.devices,
      detail: parts(['up to date', t.updatesUpToDate], ['not reported', t.updatesUnknown]),
    },
    {
      label: 'Windows not activated',
      problem: t.activationBad,
      of: t.windowsDevices,
      detail: parts(['activated', t.activationOk], ['not reported', t.activationUnknown]),
    },
    {
      label: 'Devices with risky ports',
      problem: t.riskyPortDevices,
      of: null,
      detail: parts(['critical', t.riskyPortCritical], ['warning', t.riskyPortWarning]),
    },
  ]
  const s = t.status
  if (s) {
    const extra = (x: { good: number; unknown: number; notReported: number }, good: string) =>
      parts([good, x.good], ['could not read', x.unknown], ['not reported', x.notReported])
    rows.push(
      { label: 'Disk not encrypted', problem: s.encryption.bad, of: t.devices, detail: extra(s.encryption, 'encrypted') },
      {
        label: 'Screen lock off or too long',
        problem: s.screenLock.bad,
        of: t.windowsDevices,
        detail: parts(['off', s.screenLock.off], [`over ${s.screenLock.maxMinutes} min`, s.screenLock.long], ['OK', s.screenLock.good], [
          'could not read',
          s.screenLock.unknown,
        ], ['not reported', s.screenLock.notReported]),
      },
      { label: t.linux > 0 ? 'Firewall off' : 'Windows Firewall off', problem: s.firewall.bad, of: t.devices, detail: extra(s.firewall, 'on') },
      { label: `More than ${s.admins.limit} local admins`, problem: s.admins.bad, of: t.devices, detail: extra(s.admins, 'OK') },
    )
  }
  const r = fleet.restrictions
  if (r)
    rows.push({
      label: 'Restrictions not compliant',
      problem: r.drift + r.error,
      of: r.devices,
      detail: parts(['compliant', r.compliant], ['changed on the PC', r.drift], ['error', r.error], ['pending', r.pending], ['paused', r.paused]),
    })
  return rows
}

function readSeverity(v: string | undefined): SeverityFilter {
  return SEVERITIES.includes(v as SeverityFilter) ? (v as SeverityFilter) : 'actionable'
}

function readKind(v: string | undefined): KindFilter {
  return v === 'antivirus' || KINDS.includes(v as SecurityIssueKind) ? (v as KindFilter) : ''
}

function portFilter(v: string | undefined): number | null {
  const n = Number(v)
  return Number.isInteger(n) && n > 0 ? n : null
}

export const spec = defineSpec<SecurityData>({
  page: 'security',
  title: 'Security',
  filters: [
    { key: 'q', label: 'Search issues', type: 'text', placeholder: 'Device or issue' },
    {
      key: 'severity',
      label: 'Severity',
      type: 'select',
      options: SEVERITIES.map((s) => ({ value: s, label: severityFilterLabel[s] })),
      default: 'actionable',
    },
    {
      key: 'kind',
      label: 'Issue type',
      type: 'select',
      options: [{ value: 'antivirus', label: 'Antivirus (off or outdated)' }, ...KINDS.map((k) => ({ value: k, label: issueKindLabel[k] }))],
      allLabel: 'All issue types',
    },
    { key: 'port', label: 'Port number', type: 'text', placeholder: 'e.g. 3389' },
  ],
  load: async () => {
    const [fleet, disks] = await Promise.all([api.security(), diskHealthApi.fleet().catch(() => null)])
    return { fleet, disks }
  },
  sections: [
    section<SecurityData, TileRow>({
      key: 'tiles',
      title: 'Status summary',
      description: 'The tiles at the top of the page: devices with a problem, out of the devices checked.',
      rows: (d) => tileRows(d.fleet),
      fields: [
        text<TileRow>('label', 'Check', (r) => r.label, { width: 'wide' }),
        num<TileRow>('problem', 'With a problem', (r) => r.problem),
        num<TileRow>('of', 'Devices checked', (r) => r.of),
        text<TileRow>('detail', 'Breakdown', (r) => r.detail, { width: 'wide' }),
      ],
      note: (d) => `Checked ${d.fleet.totals.devices} PCs and servers.`,
    }),
    section<SecurityData, PortRow>({
      key: 'ports',
      title: 'Risky ports',
      description: 'Open ports that other machines can reach.',
      rows: (d) => [...d.fleet.risky_ports].sort((a, b) => SEVERITY_ORDER[a.severity] - SEVERITY_ORDER[b.severity] || a.port - b.port),
      fields: [
        custom<PortRow>('port', 'Port', (g) => `${g.port} ${g.proto.toUpperCase()}`, { width: 'narrow' }),
        text<PortRow>('name', 'Service', (g) => g.name, { width: 'wide' }),
        status<PortRow>('severity', 'Severity', (g) => riskStatus[g.severity]),
        num<PortRow>('devices', 'Devices', (g) => g.device_count),
      ],
      empty: 'No risky ports found.',
    }),
    section<SecurityData, FleetIssue>({
      key: 'issues',
      title: 'Issues',
      description: 'Every finding per device, with why and how to fix it. Follows the filters.',
      rows: (d, f) =>
        filterIssues(d.fleet.issues, {
          severity: readSeverity(f.severity),
          kind: readKind(f.kind),
          port: portFilter(f.port),
          q: f.q ?? '',
        }),
      note: (d, f) => {
        const shown = filterIssues(d.fleet.issues, {
          severity: readSeverity(f.severity),
          kind: readKind(f.kind),
          port: portFilter(f.port),
          q: f.q ?? '',
        }).length
        return `${shown} shown of ${d.fleet.issues.length}`
      },
      fields: [
        text<FleetIssue>('host', 'Device', (i) => i.hostname, { width: 'wide' }),
        text<FleetIssue>('where', 'Branch › Room', (i) => where(i.branch_name, i.room_name) ?? 'No room yet', { width: 'wide' }),
        status<FleetIssue>('severity', 'Severity', (i) => riskStatus[i.severity]),
        text<FleetIssue>('kind', 'Type', (i) => issueKindLabel[i.kind], { optional: true }),
        text<FleetIssue>('title', 'Issue', (i) => i.title, { width: 'wide' }),
        text<FleetIssue>('detail', 'Detail', (i) => i.detail, { width: 'wide' }),
      ],
      empty: 'No issues match these filters.',
    }),
    section<SecurityData, FleetDisk>({
      key: 'disks',
      title: 'Disks needing attention',
      description: 'Failing, predicted-to-fail, worn or hot disks.',
      perm: 'devices.view',
      when: (d) => d.disks !== null,
      rows: (d) => d.disks?.items ?? [],
      note: (d) => {
        const t = d.disks?.totals
        return t && t.needs_agent > 0 ? `${t.needs_agent} devices still need agent 0.2.3 for disk health.` : null
      },
      fields: [
        text<FleetDisk>('host', 'Device', (x) => x.hostname, { width: 'wide' }),
        text<FleetDisk>('user', 'User', (x) => x.user_name, { optional: true }),
        text<FleetDisk>('where', 'Branch › Room', (x) => where(x.branch_name, x.room_name) ?? 'No room yet', { width: 'wide' }),
        custom<FleetDisk>('state', 'State', (x) => ({ status: diskStatusKind[x.state], text: diskStateLabel[x.state] })),
        text<FleetDisk>('reasons', 'Why', (x) => x.reasons.join('; ') || null, { width: 'wide' }),
      ],
      empty: 'No disks need attention.',
    }),
  ],
})
