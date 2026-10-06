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

const SHA256 = /^[0-9a-f]{64}$/i
const IPV4_HOST = /^\d{1,3}(\.\d{1,3}){3}$/
/** The here-doc end marker of the CA in the download command (a PEM line can never be this). */
export const CA_HEREDOC_END = 'ORBIT_CA'

/** The PEM only when it is exactly one certificate, without a key, and safe inside the here-doc. */
export function cleanCaPem(pem: string | null | undefined): string | null {
  const text = (pem ?? '').replace(/\r\n/g, '\n').trim()
  if (!text.startsWith('-----BEGIN CERTIFICATE-----') || !text.endsWith('-----END CERTIFICATE-----')) return null
  if (text.split('-----BEGIN CERTIFICATE-----').length !== 2 || /PRIVATE KEY/.test(text)) return null
  if (!text.split('\n').every((l) => /^[A-Za-z0-9+/=]*$/.test(l) || /^-----(BEGIN|END) CERTIFICATE-----$/.test(l))) return null
  return text
}

/**
 * The download address and curl's --resolve for a 1-hour link. The dashboard's certificate is issued for its name
 * ("orbit"), not for the host IPs, so a link to https://192.168.5.67:8443/... is fetched as https://orbit:8443/...
 * with `--resolve orbit:8443:192.168.5.67` (no hosts entry needed on the device, and the name check passes).
 */
export function pinnedDownload(link: string, siteName: string | null | undefined): { url: string; resolve: string | null } {
  let u: URL
  try {
    u = new URL(link)
  } catch {
    return { url: link, resolve: null }
  }
  const site = (siteName || 'orbit').toLowerCase()
  if (u.protocol !== 'https:' || !IPV4_HOST.test(u.hostname)) return { url: u.toString(), resolve: null }
  const port = u.port || '443'
  return { url: `https://${site}:${port}${u.pathname}${u.search}`, resolve: `${site}:${port}:${u.hostname}` }
}

/**
 * The lines to run on the Linux device (security review C11: never `curl -k`, and nothing runs after a failed check).
 *
 * With a 1-hour link and the Orbit root CA: ONE block to paste. It works in a fresh private folder (umask 077,
 * mktemp -d, removed at the end whatever happens, so the Zabbix key in the tarball doesn't stay behind), writes the CA
 * from a here-doc, downloads with `curl --cacert` (https only), checks the SHA-256 and only then unpacks and runs the
 * installer; `set -e` stops at the first failure.
 *
 * Without a link (or without the CA): the tarball is copied to the device by hand (scp / USB) and one && chain checks,
 * unpacks and installs, then the files are removed.
 */
export function linuxInstallCommands(
  filename: string,
  link: string | null,
  sha256: string | null,
  pin?: { caPem?: string | null; siteName?: string | null },
): { label: string; command: string }[] {
  const folder = linuxInstallerFolder(filename)
  const sha = sha256 && SHA256.test(sha256) ? sha256.toLowerCase() : null
  const ca = cleanCaPem(pin?.caPem)
  const f = shQuote(filename)
  const d = shQuote(folder)
  if (link && sha && ca) {
    const { url, resolve } = pinnedDownload(link, pin?.siteName)
    const curl = [
      'curl -fsS --proto =https --tlsv1.2 --cacert orbit-root-ca.crt',
      resolve ? `--resolve ${shQuote(resolve)}` : null,
      `-o ${f} ${shQuote(url)}`,
    ]
      .filter(Boolean)
      .join(' ')
    const command = [
      '( set -euo pipefail; umask 077',
      '  work="$(mktemp -d)"; trap \'cd /; rm -rf "$work"\' EXIT; cd "$work"',
      `  cat > orbit-root-ca.crt <<'${CA_HEREDOC_END}'`,
      ca,
      CA_HEREDOC_END,
      `  ${curl}`,
      `  echo '${sha}  ${filename}' | sha256sum -c -`,
      `  tar -xzf ${f}`,
      `  cd ${d}`,
      '  sudo bash install-orbit-linux.sh',
      ')',
    ].join('\n')
    return [{ label: 'Download, check and install', command }]
  }
  const install = `tar -xzf ${f} && cd ${d} && sudo bash install-orbit-linux.sh`
  return [
    sha
      ? { label: 'Check, unpack and install', command: `echo '${sha}  ${filename}' | sha256sum -c - && ${install}` }
      : { label: 'Unpack and install', command: install },
    { label: 'Remove the installer files', command: `cd .. && rm -rf ${d} ${f}` },
  ]
}
