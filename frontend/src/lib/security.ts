// Security view helpers: severity → status mapping, labels and the filters used by the Security page.
import type { StatusView } from './status'
import type { DeviceDetail, FleetIssue, NotReported, RiskSeverity, RiskyPort, SecurityFleet, SecurityIssueKind } from './types'

export const riskStatus: Record<RiskSeverity, StatusView> = {
  critical: { kind: 'crit', label: 'Critical' },
  warning: { kind: 'warn', label: 'Warning' },
  info: { kind: 'info', label: 'Info' },
}

export const SEVERITY_ORDER: Record<RiskSeverity, number> = { critical: 0, warning: 1, info: 2 }

export const issueKindLabel: Record<SecurityIssueKind, string> = {
  antivirus_off: 'Antivirus off',
  antivirus_outdated: 'Antivirus out of date',
  updates_pending: 'Updates pending',
  windows_not_activated: 'Windows not activated',
  risky_port: 'Risky port',
  risky_software: 'Risky software',
  disk_low: 'Low disk space',
  disk_not_encrypted: 'Disk not encrypted',
  screen_lock_off: 'Screen lock off or too long',
  firewall_off: 'Windows Firewall off',
  too_many_admins: 'Too many local admins',
  restriction_drift: 'Restriction changed on the PC',
}

/** Risky-software categories (backend risk.SOFTWARE_CATEGORY_LABEL). */
export const softwareCategoryLabel: Record<'remote_control' | 'torrent' | 'game', string> = {
  remote_control: 'Remote-control tool',
  torrent: 'Torrent program',
  game: 'Game',
}

/** The device list behind a "not reported" number on the Security page. */
export const NOT_REPORTED_LINK: Record<NotReported, string> = {
  antivirus: '/devices?not_reported=antivirus',
  updates: '/devices?not_reported=updates',
}

/** Device lists behind the Security page's Windows activation numbers. */
export const ACTIVATION_LINK = {
  notActivated: '/devices?activation=not_licensed',
  notReported: '/devices?activation=unknown',
} as const

/** Chip text on the Devices page, and the explanation above the list. */
export const notReportedLabel: Record<NotReported, string> = {
  antivirus: 'Antivirus not reported',
  updates: 'Windows Update not reported',
}
export const notReportedHint: Record<NotReported, string> = {
  antivirus:
    'PCs and servers that have not sent their antivirus status yet. The agent sends it every 5 minutes. A device that stays on this list usually has an older agent, or an antivirus that does not report to Windows Security.',
  updates:
    'PCs and servers that have not sent their Windows Update status yet. The agent sends it every 5 minutes. A device that stays on this list usually has an older agent, or the Windows Update service is turned off.',
}

export function readNotReported(v: string | null): NotReported | null {
  return v === 'antivirus' || v === 'updates' ? v : null
}

/** 'actionable' = critical + warning (the default, hides info-only findings). */
export type SeverityFilter = 'actionable' | 'all' | RiskSeverity
/** 'antivirus' = off or out of date. */
export type KindFilter = '' | 'antivirus' | SecurityIssueKind

export const severityFilterLabel: Record<SeverityFilter, string> = {
  actionable: 'Critical and warning',
  all: 'All severities',
  critical: 'Critical',
  warning: 'Warning',
  info: 'Info',
}

export interface IssueFilter {
  severity: SeverityFilter
  kind: KindFilter
  port: number | null
  q: string
}

export function filterIssues(issues: FleetIssue[], f: IssueFilter): FleetIssue[] {
  const q = f.q.trim().toLowerCase()
  return issues.filter((i) => {
    if (f.severity === 'actionable' ? i.severity === 'info' : f.severity !== 'all' && i.severity !== f.severity) return false
    if (f.kind === 'antivirus' ? !i.kind.startsWith('antivirus_') : f.kind !== '' && i.kind !== f.kind) return false
    if (f.port !== null && i.port !== f.port) return false
    if (q && !`${i.hostname} ${i.user_name ?? ''} ${i.title}`.toLowerCase().includes(q)) return false
    return true
  })
}

export interface SecurityTiles {
  withIssues: number
  devices: number
  /** Linux devices among `devices`: never counted in antivirus, Windows activation or screen lock. */
  linux: number
  /** The devices the Windows-only tiles count (antivirus, activation, screen lock): devices - linux. */
  windowsDevices: number
  critical: number
  warning: number
  antivirusBad: number
  antivirusOff: number
  antivirusOutdated: number
  antivirusUnknown: number
  updatesPending: number
  updatesUpToDate: number
  updatesUnknown: number
  activationBad: number
  activationOk: number
  activationUnknown: number
  riskyPortDevices: number
  riskyPortCritical: number
  riskyPortWarning: number
  /** Security status from agent 0.2.4; null when the backend sends no counts (older backend). */
  status: StatusTiles | null
}

/** One security-status tile (agent 0.2.4): the problem count, the good count and the two "no answer" counts. */
export interface StatusTile {
  bad: number
  good: number
  /** The agent sent the field but could not tell (e.g. access denied). */
  unknown: number
  /** The agent is older than 0.2.4: nothing sent yet. */
  notReported: number
}

export interface StatusTiles {
  encryption: StatusTile
  screenLock: StatusTile & { off: number; long: number; maxMinutes: number }
  firewall: StatusTile
  admins: StatusTile & { limit: number }
}

export function statusTiles(s: SecurityFleet): StatusTiles | null {
  const { encryption: e, screen_lock: l, firewall: f, local_admins: a } = s
  if (!e || !l || !f || !a) return null
  return {
    encryption: { bad: e.not_encrypted, good: e.encrypted, unknown: e.unknown, notReported: e.not_reported },
    screenLock: {
      bad: l.off + l.long,
      off: l.off,
      long: l.long,
      good: l.ok,
      unknown: l.unknown,
      notReported: l.not_reported,
      maxMinutes: l.max_minutes,
    },
    firewall: { bad: f.off, good: f.on, unknown: f.unknown, notReported: f.not_reported },
    admins: { bad: a.too_many, good: a.ok, unknown: a.unknown, notReported: a.not_reported, limit: a.limit },
  }
}

/** Numbers for the stat tiles. Risky ports count devices (not ports) with a critical or warning port. */
export function securityTiles(s: SecurityFleet): SecurityTiles {
  const worst = new Map<number, RiskSeverity>()
  for (const i of s.issues) {
    if (i.kind !== 'risky_port' || i.severity === 'info') continue
    const prev = worst.get(i.device_id)
    if (!prev || SEVERITY_ORDER[i.severity] < SEVERITY_ORDER[prev]) worst.set(i.device_id, i.severity)
  }
  const worstList = [...worst.values()]
  const linux = s.totals.linux ?? 0
  return {
    withIssues: s.totals.with_issues,
    devices: s.totals.devices,
    linux,
    windowsDevices: s.totals.devices - linux,
    critical: s.totals.critical,
    warning: s.totals.warning,
    antivirusBad: s.antivirus.off + s.antivirus.outdated,
    antivirusOff: s.antivirus.off,
    antivirusOutdated: s.antivirus.outdated,
    antivirusUnknown: s.antivirus.unknown,
    updatesPending: s.updates.pending,
    updatesUpToDate: s.updates.up_to_date,
    updatesUnknown: s.updates.unknown,
    // An older backend sends no activation counts: everything is "not reported" then.
    activationBad: s.activation?.not_licensed ?? 0,
    activationOk: s.activation?.licensed ?? 0,
    activationUnknown: s.activation?.unknown ?? s.totals.devices - linux,
    riskyPortDevices: worst.size,
    riskyPortCritical: worstList.filter((v) => v === 'critical').length,
    riskyPortWarning: worstList.filter((v) => v === 'warning').length,
    status: statusTiles(s),
  }
}

const portKey = (proto: string, port: number, address: string) => `${proto}-${port}-${address}`

/** Looks up the risk (if any) for each row of the device's open ports table. */
export function riskByPortRow(d: Pick<DeviceDetail, 'risky_ports'>): (row: DeviceDetail['open_ports'][number]) => RiskyPort | undefined {
  const map = new Map(d.risky_ports.map((r) => [portKey(r.proto, r.port, r.address), r]))
  return (row) => map.get(portKey(row.proto, row.port, row.address))
}

/** Distinct risky port numbers, for the "3 risky ports" summary line. */
export function riskyPortSummary(risky: RiskyPort[]): { total: number; critical: number; warning: number; info: number } {
  const worst = new Map<number, RiskSeverity>()
  for (const r of risky) {
    const prev = worst.get(r.port)
    if (!prev || SEVERITY_ORDER[r.severity] < SEVERITY_ORDER[prev]) worst.set(r.port, r.severity)
  }
  const v = [...worst.values()]
  return {
    total: worst.size,
    critical: v.filter((x) => x === 'critical').length,
    warning: v.filter((x) => x === 'warning').length,
    info: v.filter((x) => x === 'info').length,
  }
}
