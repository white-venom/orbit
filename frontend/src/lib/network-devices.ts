// Network devices page (switches, routers, inferred switches, gateways not added yet): types and helpers.
import type { OnlineState, SwitchPort, Ts } from './types'
import type { StatusView } from './status'

export interface UplinkLoad {
  port: string
  bps: number
  /** of the link speed; null when the speed is unknown */
  pct: number | null
}

export interface NetSwitch {
  id: number
  name: string
  ip: string | null
  online: OnlineState
  /** Orbit reads its ports over SNMP */
  managed: boolean
  model: string | null
  firmware: string | null
  uptime_seconds: number | null
  ports_total: number
  ports_up: number
  error_ports: number
  busiest_uplink: UplinkLoad | null
  ports: SwitchPort[]
}

export interface NetRouter {
  id: number
  name: string
  ip: string
  brand: 'fortigate' | 'sophos'
  model: string | null
  firmware: string | null
  online: OnlineState
  health: 'ok' | 'warning' | 'critical' | 'unknown'
  uptime_seconds: number | null
  cpu_pct: number | null
  mem_pct: number | null
  wan_up: number
  wan_total: number
  gateway_for: string[]
}

export interface InferredSwitch {
  via_switch_id: number
  via_switch_name: string
  via_port: string
  mac_count: number
  devices_known: number
}

export interface GatewayNotAdded {
  ip: string
  networks: string[]
  devices: number
}

export interface NetworkDevices {
  summary: {
    switches_up: number
    switches_down: number
    routers_up: number
    routers_down: number
    ports_with_errors: number
    unmanaged: number
  }
  switches: NetSwitch[]
  routers: NetRouter[]
  inferred: InferredSwitch[]
  gateways_not_added: GatewayNotAdded[]
  has_snmp_data: boolean
  as_of: Ts
}

/** "Up", "Down" or "Unknown": never colour alone. */
export function onlineView(state: OnlineState): StatusView {
  if (state === 'online') return { kind: 'ok', label: 'Up' }
  if (state === 'offline') return { kind: 'crit', label: 'Down' }
  return { kind: 'unknown', label: 'Unknown' }
}

/** "7.2.5" for a firmware string, or the model alone, or both: "FortiGate 40F · 7.2.5". */
export function modelLine(model: string | null, firmware: string | null): string | null {
  const parts = [model, firmware ? `v${firmware.replace(/^v/i, '')}` : null].filter(Boolean)
  return parts.length ? parts.join(' · ') : null
}

/** One-line port summary for a card: "18 / 24 ports up". */
export function portsLine(up: number, total: number): string {
  return `${up} / ${total} ports up`
}

/** "34% of 1G" style label of the busiest uplink, or null when there is none. */
export function uplinkLabel(u: UplinkLoad | null, format: (bps: number) => string): string | null {
  if (!u) return null
  return `${u.port} ${format(u.bps)}${u.pct !== null ? ` (${Math.round(u.pct)}%)` : ''}`
}

/** Chips shown at the top: only the ones that have something to say are flagged. */
export function hasProblems(s: NetworkDevices['summary']): boolean {
  return s.switches_down + s.routers_down + s.ports_with_errors > 0
}
