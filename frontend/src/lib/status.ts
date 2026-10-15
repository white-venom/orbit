// Maps API enums to design-system status kinds and labels (MASTER.md §3).
import type {
  DeviceState,
  DeviceType,
  DiscoveredBy,
  Health,
  InternetState,
  LineState,
  OnlineState,
  OsFamily,
  SessionState,
} from './types'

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

/** A retired device reports nothing any more: its status says so (neutral), never "Unknown". */
export const retiredStatus: StatusView = { kind: 'unknown', label: 'Retired' }

/**
 * Online only through MeshCentral: its monitoring agent (Zabbix) is silent, so Orbit has no fresh data, but the PC is
 * on and remote control works (request 117). Never "Offline".
 */
export const monitoringMissingStatus: StatusView = { kind: 'warn', label: 'Online, monitoring agent missing' }
export const MONITORING_MISSING_HINT =
  'The PC is on and remote control works, but its monitoring agent (Zabbix) sends nothing, so CPU, users, internet and software are not current. Run Orbit Setup again on the PC, or start the "Zabbix Agent 2" service.'

/** The status to show for a device: "Retired" for a retired one, else Online / Offline / Unknown. */
export function deviceStatus(d: { online: OnlineState; state?: DeviceState; monitoring_missing?: boolean }): StatusView {
  if (d.state === 'retired') return retiredStatus
  if (d.online === 'online' && d.monitoring_missing) return monitoringMissingStatus
  return onlineStatus[d.online]
}

export const internetStatus: Record<InternetState, StatusView> = {
  internet_ok: { kind: 'ok', label: 'Internet OK' },
  lan_only: { kind: 'warn', label: 'LAN only' },
  offline: { kind: 'crit', label: 'Offline' },
  unknown: { kind: 'unknown', label: 'Unknown' },
}

/** "LAN only" on a device that sits only on trading networks: normal there, so neutral, never a warning. */
export const lanOnlyExpectedStatus: StatusView = { kind: 'info', label: 'LAN only (expected)' }
export const LAN_ONLY_EXPECTED_HINT =
  'All IP addresses of this device are on trading networks, which have no internet on purpose. Change the purpose on the Networks page if this is wrong.'

/** The internet status to show for a device, taking the purpose of its networks into account. */
export function internetView(d: { internet: InternetState; internet_expected?: boolean }): StatusView {
  if (d.internet === 'lan_only' && d.internet_expected === false) return lanOnlyExpectedStatus
  return internetStatus[d.internet]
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

/** A PC Orbit knows only from RDP session data (no Orbit agent installed). */
export function isRdpOnly(d: { discovered_by?: DiscoveredBy }): boolean {
  return d.discovered_by === 'rdp'
}

export const noAgentStatus: StatusView = { kind: 'info', label: 'No agent · seen via RDP' }
export const NO_AGENT_HINT = 'Install the Orbit agent on this PC to see hardware, software and screenshots.'

const AGENT_TYPES: DeviceType[] = ['pc', 'server', 'rdp_server', 'shared_pc', 'rdp_client']

/**
 * Plain-English reason why a device value is empty, instead of a bare dash (MASTER.md §10: never a
 * misleading 0, and say why when we know).
 */
export function missingReason(d: {
  type: DeviceType
  discovered_by?: DiscoveredBy
  agent_version?: string | null
  online: OnlineState
}): string {
  if (isRdpOnly(d)) return 'Needs the Orbit agent'
  if (!AGENT_TYPES.includes(d.type)) return 'Not collected for this device type'
  if ((d.discovered_by === 'scan' || d.discovered_by === 'manual') && !d.agent_version) return 'Needs the Orbit agent'
  if (d.online === 'offline') return 'Not reported (device is offline)'
  return 'Not reported yet'
}

/**
 * True when the OS is known and is not Windows (e.g. the Orbit server's own Linux VM): Windows-only rows such as
 * the build number and Windows activation don't apply there. An unknown OS is not "non-Windows".
 */
export function isKnownNonWindows(osName: string | null | undefined): boolean {
  const name = (osName ?? '').trim()
  return name !== '' && !/windows/i.test(name)
}

// A distribution name in the OS name (same list as the backend's app/linux.py).
const LINUX_NAME =
  /\b(linux|gnu|ubuntu|kubuntu|xubuntu|lubuntu|debian|fedora|centos|red hat|rhel|rocky|almalinux|suse|opensuse|sles|raspbian|alpine|kali|pop!_os|elementary os|zorin os|nixos)\b/i

/**
 * windows / linux: the backend's os_family (the Linux agent's os.family), else the OS name; null when not known.
 * An unknown OS is never Linux, so every Windows control stays as it was until the agent reports.
 */
export function osFamily(d: { os_family?: OsFamily | null; os_name?: string | null; os?: { family?: OsFamily | null; name?: string | null } }): OsFamily | null {
  const family = d.os_family ?? d.os?.family
  if (family === 'linux' || family === 'windows') return family
  const name = (d.os_name ?? d.os?.name ?? '').trim()
  if (/\bwindows\b/i.test(name)) return 'windows'
  return LINUX_NAME.test(name) ? 'linux' : null
}

/** A Linux device (the Linux Orbit agent): Windows-only controls and rows are left out for it. */
export function isLinux(d: Parameters<typeof osFamily>[0]): boolean {
  return osFamily(d) === 'linux'
}

export const osFamilyLabel: Record<OsFamily, string> = { windows: 'Windows', linux: 'Linux' }

export const deviceTypeLabel: Record<DeviceType, string> = {
  pc: 'PC',
  server: 'Server',
  rdp_server: 'RDP server',
  shared_pc: 'Shared PC',
  rdp_client: 'RDP-connected PC',
  firewall: 'Firewall',
  switch: 'Switch',
  printer: 'Printer',
  other: 'Other',
  unknown: 'Unknown',
}

/** Types an admin can give an agent device (Pending approve, bulk change type). */
export const AGENT_DEVICE_TYPES: DeviceType[] = ['pc', 'shared_pc', 'server', 'rdp_server', 'rdp_client']

/** The type the Pending page's select starts on: Orbit's guess, else the current type. */
export function approveTypeDefault(d: { type: DeviceType; type_guess?: DeviceType | null }): DeviceType {
  return d.type_guess ?? d.type
}
