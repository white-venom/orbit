// Managed switch ports: status, labels and counts (MASTER.md §3: status is never colour alone).
import type { StatusView } from './status'
import type { SwitchPort } from './types'

export type PortState = 'up' | 'down' | 'disabled'

export function portState(p: Pick<SwitchPort, 'admin_up' | 'oper_up'>): PortState {
  if (!p.admin_up) return 'disabled'
  return p.oper_up ? 'up' : 'down'
}

/** 10 → "10M", 1000 → "1G", 2500 → "2.5G", 10000 → "10G". */
export function speedLabel(mbps: number | null | undefined): string | null {
  if (!mbps || mbps <= 0) return null
  if (mbps >= 1000) {
    const g = mbps / 1000
    return `${Number.isInteger(g) ? g : g.toFixed(1)}G`
  }
  return `${mbps}M`
}

export function portErrors(p: Pick<SwitchPort, 'errors_in' | 'errors_out'>): number {
  return (p.errors_in ?? 0) + (p.errors_out ?? 0)
}

/**
 * A down access port is normal (the PC is off), so it stays grey; a down uplink is a real problem.
 * Up ports are green and carry the link speed in the label ("Up 1G").
 */
export function portStatus(p: SwitchPort): StatusView {
  const state = portState(p)
  if (state === 'disabled') return { kind: 'unknown', label: 'Disabled' }
  if (state === 'down') return { kind: p.uplink ? 'crit' : 'unknown', label: 'Down' }
  const speed = speedLabel(p.speed_mbps)
  return { kind: 'ok', label: speed ? `Up ${speed}` : 'Up' }
}

export interface PortSummary {
  total: number
  up: number
  down: number
  disabled: number
  withErrors: number
}

export function portSummary(ports: SwitchPort[]): PortSummary {
  const s: PortSummary = { total: ports.length, up: 0, down: 0, disabled: 0, withErrors: 0 }
  for (const p of ports) {
    s[portState(p)]++
    if (portErrors(p) > 0) s.withErrors++
  }
  return s
}

/** "0.35/s", "3.5/s", "12/s" */
export function formatErrorRate(v: number): string {
  return `${v >= 10 ? Math.round(v) : v >= 1 ? v.toFixed(1) : v.toFixed(2)}/s`
}
