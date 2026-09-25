// Maps API enums to design-system status kinds and labels (MASTER.md §3).
import type { DeviceType, Health, InternetState, LineState, OnlineState, SessionState } from './types'

export type StatusKind = 'ok' | 'warn' | 'crit' | 'info' | 'unknown'
export interface StatusView {
  kind: StatusKind
  label: string
}

export const onlineStatus: Record<OnlineState, StatusView> = {
  online: { kind: 'ok', label: 'Online' },
  offline: { kind: 'crit', label: 'Offline' },
  unknown: { kind: 'unknown', label: 'Unknown' },
}

export const internetStatus: Record<InternetState, StatusView> = {
  internet_ok: { kind: 'ok', label: 'Internet OK' },
  lan_only: { kind: 'warn', label: 'LAN only' },
  offline: { kind: 'crit', label: 'Offline' },
  unknown: { kind: 'unknown', label: 'Unknown' },
}

export const healthStatus: Record<Health, StatusView> = {
  ok: { kind: 'ok', label: 'Healthy' },
  warning: { kind: 'warn', label: 'Warning' },
  critical: { kind: 'crit', label: 'Critical' },
  unknown: { kind: 'unknown', label: 'Unknown' },
}

export const sessionStatus: Record<SessionState, StatusView> = {
  active: { kind: 'ok', label: 'Active' },
  idle: { kind: 'warn', label: 'Idle' },
  disconnected: { kind: 'unknown', label: 'Disconnected' },
}

export const lineStatus: Record<LineState, StatusView> = {
  up: { kind: 'ok', label: 'Up' },
  degraded: { kind: 'warn', label: 'Degraded' },
  down: { kind: 'crit', label: 'Down' },
  unknown: { kind: 'unknown', label: 'Unknown' },
}

export const deviceTypeLabel: Record<DeviceType, string> = {
  pc: 'PC',
  server: 'Server',
  rdp_server: 'RDP server',
  rdp_client: 'RDP-connected PC',
  firewall: 'Firewall',
  switch: 'Switch',
  printer: 'Printer',
  other: 'Other',
  unknown: 'Unknown',
}
