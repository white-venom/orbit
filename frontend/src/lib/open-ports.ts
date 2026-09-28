// Device page → Open ports: one row per service (protocol + port + program) instead of one per address.
// Windows lists a listener once per address family and per network card (0.0.0.0, ::, 192.168.5.68 …), which
// made "3389" show up four times and pushed a critical VNC port to page 2.
import { SEVERITY_ORDER } from './security'
import type { DeviceDetail, RiskSeverity, RiskyPort } from './types'

type OpenPort = DeviceDetail['open_ports'][number]

export interface PortGroup {
  key: string
  proto: 'tcp' | 'udp'
  port: number
  process: string | null
  /** Distinct addresses, as the agent reported them. */
  addresses: string[]
  /** all = every address (0.0.0.0 / ::), local = this PC only (127.0.0.1 / ::1), some = the listed addresses. */
  reach: 'all' | 'local' | 'some'
  /** The worst risk among its addresses; undefined = not a risk. */
  risk: RiskyPort | undefined
}

const ANY_V4 = new Set(['0.0.0.0', '*'])
const ANY_V6 = new Set(['::', '[::]'])

function bare(address: string): string {
  return address.trim().replace(/^\[|\]$/g, '').split('%')[0].toLowerCase()
}

export function isLoopback(address: string): boolean {
  const a = bare(address)
  return a === 'localhost' || a === '::1' || /^127\./.test(a)
}

const portKey = (proto: string, port: number, address: string) => `${proto}-${port}-${bare(address)}`

/** Rank for sorting: critical 0, warning 1, info 2, no risk 3. */
export function riskRank(g: Pick<PortGroup, 'risk'>): number {
  return g.risk ? SEVERITY_ORDER[g.risk.severity] : 3
}

/** Open ports grouped by protocol + port + program, risky first (critical → warning → info → rest), then by port. */
export function groupOpenPorts(d: Pick<DeviceDetail, 'open_ports' | 'risky_ports'>): PortGroup[] {
  const risks = new Map<string, RiskyPort>()
  for (const r of d.risky_ports) risks.set(portKey(r.proto, r.port, r.address), r)

  const groups = new Map<string, PortGroup>()
  for (const p of d.open_ports as OpenPort[]) {
    const process = p.process?.trim() || null
    const key = `${p.proto}-${p.port}-${(process ?? '').toLowerCase()}`
    let g = groups.get(key)
    if (!g) {
      g = { key, proto: p.proto, port: p.port, process, addresses: [], reach: 'some', risk: undefined }
      groups.set(key, g)
    }
    if (!g.addresses.includes(p.address)) g.addresses.push(p.address)
    const r = risks.get(portKey(p.proto, p.port, p.address))
    if (r && (!g.risk || SEVERITY_ORDER[r.severity] < SEVERITY_ORDER[g.risk.severity])) g.risk = r
  }
  for (const g of groups.values()) {
    const bares = g.addresses.map(bare)
    if (bares.some((a) => ANY_V4.has(a) || ANY_V6.has(a))) g.reach = 'all'
    else if (g.addresses.every(isLoopback)) g.reach = 'local'
  }
  return [...groups.values()].sort((a, b) => riskRank(a) - riskRank(b) || a.port - b.port || a.proto.localeCompare(b.proto))
}

/** "All addresses", "All IPv4 addresses", "This PC only", or the addresses themselves. */
export function reachLabel(g: Pick<PortGroup, 'addresses' | 'reach'>): string {
  const bares = g.addresses.map(bare)
  if (g.reach === 'all') {
    const v4 = bares.some((a) => ANY_V4.has(a))
    const v6 = bares.some((a) => ANY_V6.has(a))
    return v4 && v6 ? 'All addresses' : v4 ? 'All IPv4 addresses' : 'All IPv6 addresses'
  }
  if (g.reach === 'local') return 'This PC only'
  return g.addresses.join(', ')
}

export interface PortSummary {
  total: number
  critical: number
  warning: number
  info: number
}

/** Risky rows by severity: the same rows the severity chips filter to. */
export function portGroupSummary(groups: PortGroup[]): PortSummary {
  const out: PortSummary = { total: 0, critical: 0, warning: 0, info: 0 }
  for (const g of groups) {
    if (!g.risk) continue
    out.total++
    out[g.risk.severity]++
  }
  return out
}

export function filterPortGroups(groups: PortGroup[], severity: RiskSeverity | null): PortGroup[] {
  return severity ? groups.filter((g) => g.risk?.severity === severity) : groups
}
