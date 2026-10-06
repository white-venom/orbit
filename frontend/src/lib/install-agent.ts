// "Install agent" dialog: types for /api/agent-installer and the pure helpers behind its commands.
import { apiPost } from './api'
import { isRdpOnly } from './status'
import type { DeviceType, DiscoveredBy } from './types'

/** The Linux agent tarball (Orbit-Agent-Linux-<version>.tar.gz) new Linux installs get: the newest on the server. */
export interface LinuxInstallerInfo {
  available: boolean
  version: string | null
  filename: string | null
  size_bytes: number | null
  /** The dialog's `sha256sum -c` line checks the download on the device with it. */
  sha256: string | null
  built_at: string | null
  /** Plain English, when `available` is false. */
  reason: string | null
  /** The Orbit root CA from the tarball (PEM, public): the download line pins it with curl --cacert, never -k. */
  root_ca_pem?: string | null
  /** The name the dashboard's certificate is for ("orbit"): curl --resolve <name>:<port>:<host IP>. */
  site_name?: string | null
}

export interface AgentInstallerInfo {
  available: boolean
  version: string | null
  filename: string | null
  size_bytes: number | null
  sha256: string | null
  built_at: string | null
  /** Plain English, when `available` is false. */
  reason: string | null
  /** A super admin picked this version for new installs (else it is the newest). Older backends: missing. */
  chosen?: boolean
  /** It comes with a signed release, so Orbit Setup accepts it. */
  signed?: boolean
  /** The version chosen for new installs is gone; new installs get the newest. */
  warning?: string | null
  /** The Linux tarball (the dialog's Linux tab). Older backends: missing. */
  linux?: LinuxInstallerInfo | null
}

/** A 1-hour link to the Linux tarball (audited, like the zip's). */
export const linuxInstallerLink = (deviceId?: number) =>
  apiPost<AgentInstallerLink>('/agent-installer/link', { device_id: deviceId ?? null, os: 'linux' })
/** Direct download of the Linux tarball with the session. */
export const linuxInstallerDownloadUrl = (deviceId?: number) =>
  `/api/agent-installer/download?os=linux${deviceId ? `&device_id=${deviceId}` : ''}`

export interface AgentInstallerLink {
  /** Relative (/api/agent-installer/download?token=…); linkUrl() adds an address the PC can reach. */
  url: string
  expires_at: string
  version: string
  filename: string
}

/** The Orbit host's LAN addresses, as in agent/installer/Install-Orbit.ps1 ($DefaultServers). */
export const ORBIT_HOST_IPS = ['192.168.5.67', '192.168.72.67'] as const
const MAIN_IP = ORBIT_HOST_IPS[0]
const IPV4 = /^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$/

const net24 = (ip: string) => ip.split('.').slice(0, 3).join('.')

/**
 * The Orbit address a PC should use: the host IP on the PC's own /24 (a PC on 192.168.72.x has no route
 * to 192.168.5.67), else the main LAN address (other subnets are routed through the firewall).
 */
export function orbitAddressFor(pcIp?: string | null): string {
  if (!pcIp || !IPV4.test(pcIp)) return MAIN_IP
  return ORBIT_HOST_IPS.find((h) => net24(h) === net24(pcIp)) ?? MAIN_IP
}

/** The Zabbix port that goes with the dashboard's HTTPS port: the Alt port set (9443) uses 20051. */
export function zabbixPortFor(httpsPort: string): number {
  return httpsPort === '9443' ? 20051 : 10051
}

/**
 * The Orbit addresses a PC should test before the install: the host IP on its own /24 when it is on one of the
 * host's two LANs; otherwise (IP not known, or another subnet) both, because Orbit can't tell which one the PC
 * reaches. The installer lists both addresses too, so the agent uses the one that answers.
 */
export function orbitAddressesFor(pcIp?: string | null): string[] {
  const own = pcIp && IPV4.test(pcIp) ? ORBIT_HOST_IPS.find((h) => net24(h) === net24(pcIp)) : undefined
  return own ? [own] : [...ORBIT_HOST_IPS]
}

/** One Test-NetConnection line per address from orbitAddressesFor(). */
export function networkCheckCommands(pcIp: string | null | undefined, httpsPort: string): string[] {
  const port = zabbixPortFor(httpsPort)
  return orbitAddressesFor(pcIp).map((ip) => `Test-NetConnection ${ip} -Port ${port}`)
}

export function installerFilename(version: string | null | undefined): string {
  return `Orbit-Agent-Installer-${version ?? '<version>'}.zip`
}

export const INSTALL_OK_LINE = '=== Orbit install finished OK ==='

/** The admin PowerShell lines, run one at a time on the PC (same as docs/setup/05-first-test-pcs.md). */
export function installCommands(filename: string): { label: string; command: string }[] {
  return [
    {
      label: 'Unpack the installer',
      command: `Expand-Archive -LiteralPath "$env:USERPROFILE\\Downloads\\${filename}" -DestinationPath C:\\Orbit-Agent -Force`,
    },
    { label: 'Run the installer', command: '& C:\\Orbit-Agent\\agent\\installer\\Install-Orbit.cmd' },
    { label: 'Check the result', command: 'Get-Content C:\\ProgramData\\Orbit\\install.log -Tail 1' },
  ]
}

/**
 * The full 1-hour link for a browser on the PC. When the dashboard is open on the name "orbit" or on a host IP,
 * the link uses the host IP on the PC's own LAN instead: the PC gets the "orbit" hosts entry only from the
 * installer, and a 192.168.72.x PC can't reach 192.168.5.67. Anywhere else (e.g. a test setup) it keeps the origin.
 */
export function linkUrl(path: string, loc: Pick<Location, 'protocol' | 'hostname' | 'port' | 'origin'>, pcIp?: string | null): string {
  const host = loc.hostname.toLowerCase()
  if (host === 'orbit' || (ORBIT_HOST_IPS as readonly string[]).includes(host)) {
    return `${loc.protocol}//${orbitAddressFor(pcIp)}${loc.port ? `:${loc.port}` : ''}${path}`
  }
  return `${loc.origin}${path}`
}

/**
 * Copies text to the clipboard. Falls back to a hidden textarea + execCommand where the Clipboard API is missing
 * or refused; `host` is where the textarea goes (inside an open dialog, so its focus trap doesn't interfere).
 */
export async function copyText(text: string, host?: HTMLElement | null): Promise<boolean> {
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text)
      return true
    }
  } catch {
    // fall back below
  }
  try {
    const ta = document.createElement('textarea')
    ta.value = text
    ta.setAttribute('readonly', '')
    ta.setAttribute('aria-hidden', 'true')
    ta.style.position = 'fixed'
    ta.style.opacity = '0'
    ;(host ?? document.body).appendChild(ta)
    ta.select()
    const ok = document.execCommand('copy')
    ta.remove()
    return ok
  } catch {
    return false
  }
}

const AGENT_TYPES: DeviceType[] = ['pc', 'server', 'rdp_server', 'shared_pc', 'rdp_client']

/**
 * A PC or server Orbit knows without the agent: seen via RDP, found by the network scan (a Windows or Linux
 * machine, or given a PC/server type) or added by hand. Its page offers "Install agent".
 */
export function needsAgent(d: {
  type: DeviceType
  discovered_by?: DiscoveredBy
  agent_version?: string | null
  guessed_kind?: string | null
}): boolean {
  if (isRdpOnly(d)) return true
  if (d.agent_version || (d.discovered_by !== 'scan' && d.discovered_by !== 'manual')) return false
  return AGENT_TYPES.includes(d.type) || (d.type === 'unknown' && (d.guessed_kind === 'windows' || d.guessed_kind === 'linux'))
}
