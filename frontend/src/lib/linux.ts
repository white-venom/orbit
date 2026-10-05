// Linux devices (the Linux Orbit agent): what the dashboard shows instead of the Windows-only rows and controls, and
// the commands of the "Install agent" dialog's Linux tab. Shapes in docs/api-contract.md ("Linux devices").
import { daysAgo } from './format'
import type { StatusView } from './status'
import type { LinuxFirewall, LinuxUpdates, Luks } from './types'

/** Why a Windows-only control is missing on a Linux device's page (one short line, with what to use instead). */
export const LINUX_CONTROLS_HINT =
  'Screenshots, messages, Windows updates and software installs are for Windows PCs. On this Linux device use Remote (desktop, terminal, files), Power and bash scripts.'

/** Agent updates: Linux devices don't take automatic updates; a newer Linux installer is run again. */
export const LINUX_AGENT_UPDATE_HINT = 'Automatic agent updates are for Windows PCs. Run the newer Linux installer again to update.'

/** "3 security updates pending", "Up to date", ... with the last upgrade and the restart note. */
export function linuxUpdatesView(u: LinuxUpdates): { status: StatusView; note: string | null } {
  const sec = u.security_count
  const all = u.pending_count
  let status: StatusView
  if (sec !== null && sec > 0) status = { kind: 'warn', label: `${sec} security ${sec === 1 ? 'update' : 'updates'} pending` }
  else if (sec === null && all !== null && all > 0) status = { kind: 'warn', label: `${all} ${all === 1 ? 'update' : 'updates'} pending` }
  else if (all !== null && all > 0) status = { kind: 'info', label: `${all} ${all === 1 ? 'update' : 'updates'} pending (none for security)` }
  else if (all === 0 || sec === 0) status = { kind: 'ok', label: 'Up to date' }
  else status = { kind: 'unknown', label: 'Not checked yet' }
  const parts: string[] = []
  if (sec !== null && sec > 0 && all !== null && all > sec) parts.push(`${all} package updates in all`)
  parts.push(u.last_upgrade_at ? `last upgrade ${daysAgo(u.last_upgrade_at)}` : 'last upgrade date not reported')
  if (u.manager) parts.push(u.manager)
  if (u.reboot_required) parts.push('a restart is needed to finish the last upgrade')
  return { status, note: parts.join(' · ') }
}

export function linuxFirewallView(f: LinuxFirewall): StatusView {
  const tool = f.tool ? ` (${f.tool})` : ''
  if (f.enabled === true) return { kind: 'ok', label: `On${tool}` }
  if (f.enabled === false) return { kind: 'warn', label: `Off${tool}` }
  return { kind: 'unknown', label: `Could not be read${tool}` }
}

export function luksView(l: Luks): { status: StatusView; note: string | null } {
  const encrypted = l.volumes.filter((v) => v.encrypted).length
  const note = l.volumes.length > 0 ? `${encrypted} of ${l.volumes.length} ${l.volumes.length === 1 ? 'volume' : 'volumes'} on LUKS` : null
  if (l.root === 'on') return { status: { kind: 'ok', label: 'Encrypted (LUKS)' }, note }
  if (l.root === 'off') return { status: { kind: 'warn', label: 'Not encrypted' }, note }
  return { status: { kind: 'unknown', label: 'Could not be read' }, note }
}

// ---- "Install agent" dialog, Linux tab ---------------------------------------------------------------------------

export function linuxInstallerFilename(version: string | null | undefined): string {
  return `Orbit-Agent-Linux-${version ?? '<version>'}.tar.gz`
}

/** The folder the tarball unpacks to (infra/tools/New-OrbitLinuxInstaller.ps1). */
export function linuxInstallerFolder(filename: string): string {
  return filename.replace(/\.tar\.gz$/, '')
}

/** bash's own TCP test (no nc / telnet needed): one line per Orbit address. */
export function linuxNetworkCheckCommands(ips: string[], zabbixPort: number): string[] {
  return ips.map((ip) => `timeout 3 bash -c '</dev/tcp/${ip}/${zabbixPort}' && echo "Orbit reachable"`)
}

/** Single-quoted for bash: a 1-hour link has no quote, but never trust that. */
const shQuote = (s: string) => `'${s.replace(/'/g, `'\\''`)}'`

/**
 * The lines to run on the Linux device. With a 1-hour link: download it there with curl (-k: the device doesn't trust
 * Orbit's certificate until the installer adds it, so the SHA-256 line checks the file instead). Without one: the
 * tarball is copied to the device by hand (scp / USB) and the steps start at the check.
 */
export function linuxInstallCommands(filename: string, link: string | null, sha256: string | null): { label: string; command: string }[] {
  const folder = linuxInstallerFolder(filename)
  const out: { label: string; command: string }[] = []
  if (link) out.push({ label: 'Download the installer', command: `curl -fkLo ${filename} ${shQuote(link)}` })
  if (sha256) out.push({ label: 'Check the download', command: `echo '${sha256}  ${filename}' | sha256sum -c -` })
  out.push({ label: 'Unpack it', command: `tar -xzf ${filename} && cd ${folder}` })
  out.push({ label: 'Run the installer', command: 'sudo bash install-orbit-linux.sh' })
  return out
}
