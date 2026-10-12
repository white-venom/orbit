// Firewall add/edit form: validation and request bodies (monitoring settings only; control is phase 4).
import { formatNumber } from './format'
import { emptySnmpV3, snmpV3Body, snmpV3Touched, type SnmpV3Value } from './snmp'
import type { Firewall, FirewallBrand, FirewallInput, FirewallTestResult, Line, LogIntake } from './types'

/** The Firewalls page's "Log intake" line (security review C6): what the syslog and SNMP trap receivers took in over
 *  the window and what their limits dropped. `lost` > 0 turns the line into a warning. */
export function intakeSummary(i: LogIntake): { lost: number; parts: string[] } {
  const parts: string[] = []
  let lost = 0
  if (i.syslog) {
    const s = i.syslog
    lost += s.over_limit + s.dropped
    parts.push(
      `Syslog: ${formatNumber(s.received)} received, ${formatNumber(s.over_limit)} over the rate limit, ${formatNumber(s.dropped)} dropped (queue full)`,
    )
  }
  if (i.traps) {
    const t = i.traps
    lost += t.too_large + t.over_limit + t.log_full
    parts.push(
      `SNMP traps: ${formatNumber(t.received)} received, ${formatNumber(t.over_limit)} over the rate limit, ${formatNumber(t.too_large)} too large, ${formatNumber(t.log_full)} not written (log full)`,
    )
  }
  return { lost, parts }
}

export const BRAND_LABEL: Record<FirewallBrand, string> = { fortigate: 'FortiGate', sophos: 'Sophos' }
/** HTTPS admin port Orbit uses when none is saved (same as backend firewalls/credentials.py). */
export const DEFAULT_API_PORT: Record<FirewallBrand, number> = { fortigate: 443, sophos: 4444 }
/** The prep guide's SNMPv3 privacy protocol: FortiGate AES256, Sophos "AES" (= AES128). */
export const DEFAULT_PRIV: Record<FirewallBrand, 'aes256' | 'aes128'> = { fortigate: 'aes256', sophos: 'aes128' }
/** Under the privacy protocol: the firewall's own names, the most common mismatch ("AES" is AES-128). */
export const PRIV_HELP: Record<FirewallBrand, string> = {
  fortigate: 'Same as on the FortiGate: its "AES" is AES-128, "AES256" is AES-256.',
  sophos: 'Same as on the Sophos: its "AES" is AES-128.',
}

/** No stats at all yet: SNMP not answering and no CPU, memory, sessions or uptime. */
export function firewallHasNoData(f: Pick<Firewall, 'snmp_connected' | 'cpu_pct' | 'mem_pct' | 'sessions' | 'uptime_seconds'>): boolean {
  return !f.snmp_connected && f.cpu_pct === null && f.mem_pct === null && f.sessions === null && f.uptime_seconds === null
}

/** Short "How to connect" steps per brand (the full guide is docs/setup/04-firewall-prep.md). */
export const CONNECT_STEPS: Record<FirewallBrand, string[]> = {
  fortigate: [
    'On the FortiGate, create an SNMPv3 user "orbit" (read-only, authPriv: SHA256 + AES256) and allow SNMP on the LAN interface, only from the Orbit server.',
    'Enter that SNMPv3 user and its passwords here (Edit). Orbit adds the firewall to Zabbix with the template "FortiGate by SNMP".',
    'Optional: send syslog to the Orbit server (UDP 514) for "Threats blocked", and create a read-only API user for the Test button.',
    'Click Test connection here. It says what is still missing; CPU, memory and uptime appear within 5 minutes.',
  ],
  sophos: [
    'On the Sophos, turn on the SNMP agent and add an SNMPv3 user "orbit" that accepts queries only from the Orbit server; tick SNMP for the LAN zone.',
    'Enter that SNMPv3 user and its passwords here (Edit). Orbit adds the firewall to Zabbix with the template "Orbit Sophos SFOS by SNMP".',
    'Optional: add the Orbit server as a syslog server (UDP 514, Device standard format), and an API admin with a read-only profile for the Test button.',
    'Click Test connection here. It says what is still missing; CPU, memory and uptime appear within 5 minutes.',
  ],
}

export type ConnKind = 'ok' | 'off' | 'fail' | 'untested'

/**
 * One connection (SNMP or API) on the firewall card: its state in words and, when it fails, the reason with what
 * to ask the firewall team for (from the server). An API login that hasn't been tested since the server started is
 * "not tested yet", not a failure: only Test connection checks the API.
 */
export function connectionView(
  f: Pick<Firewall, 'snmp_connected' | 'snmp_saved' | 'snmp_error' | 'api_connected' | 'api_saved' | 'api_error'>,
  part: 'snmp' | 'api',
): { kind: ConnKind; label: string; reason: string | null } {
  const name = part === 'snmp' ? 'SNMP' : 'API'
  const ok = part === 'snmp' ? f.snmp_connected : f.api_connected
  const saved = part === 'snmp' ? f.snmp_saved : f.api_saved
  const reason = (part === 'snmp' ? f.snmp_error : f.api_error) || null
  if (ok) return { kind: 'ok', label: `${name} connected`, reason: null }
  if (!saved && !reason) return { kind: 'off', label: `${name} not set up`, reason: null }
  if (part === 'api' && !reason) return { kind: 'untested', label: 'API not tested yet', reason: null }
  return { kind: 'fail', label: `${name} not answering`, reason }
}

/** The two lines of a Test connection result. Demo mode sends one combined message only. */
export function testResultLines(r: Pick<FirewallTestResult, 'message' | 'snmp_message' | 'api_message'>): { label: string | null; text: string }[] {
  if (!r.snmp_message && !r.api_message) return [{ label: null, text: r.message }]
  const out: { label: string | null; text: string }[] = []
  if (r.snmp_message) out.push({ label: 'SNMP', text: r.snmp_message })
  if (r.api_message) out.push({ label: 'API', text: r.api_message })
  return out
}
/** Where the full steps are, in plain words (the file is docs/setup/04-firewall-prep.md in the Orbit folder). */
export const CONNECT_GUIDE = 'setup guide 04 (firewall preparation)'

const IPV4_RE = /^(25[0-5]|2[0-4]\d|1?\d?\d)(\.(25[0-5]|2[0-4]\d|1?\d?\d)){3}$/
const IFACE_RE = /^[A-Za-z0-9._:/@-]+$/
const MIN_SNMP_PASSWORD = 8

export function parseIPv4(value: string): number[] | null {
  const v = value.trim()
  return IPV4_RE.test(v) ? v.split('.').map(Number) : null
}

/** Same refusals as the server (loopback, link-local, multicast, unspecified, reserved). */
export function mgmtIpError(value: string): string | null {
  if (!value.trim()) return 'Management IP is required'
  const o = parseIPv4(value)
  if (!o) return 'Enter a valid IPv4 address (e.g. 192.168.5.1)'
  const [a, b] = o
  if (a === 0 || a === 127 || (a === 169 && b === 254) || a >= 224) return "Use the firewall's LAN or WAN address"
  return null
}

export function isPrivateIPv4(value: string): boolean {
  const o = parseIPv4(value)
  if (!o) return false
  const [a, b] = o
  return a === 10 || (a === 172 && b >= 16 && b <= 31) || (a === 192 && b === 168)
}

/** Shown under a valid public address: Orbit normally talks to the firewall on its LAN side. */
export function mgmtIpHint(value: string): string | null {
  if (mgmtIpError(value) || isPrivateIPv4(value)) return null
  return 'This is a public address. Orbit usually reaches the firewall on its LAN address (10.x, 172.16–31.x or 192.168.x).'
}

// Invisible marks that come along when a fingerprint is copied (the Windows certificate dialog adds U+200E).
const INVISIBLE_RE = /[\u200b-\u200f\u202a-\u202e\u2060\ufeff]/g
// A leading label as browsers, openssl and FortiOS print it: "SHA-256", "SHA256 Fingerprint=", "sha256/".
const LABEL_RE = /^(?:sha[\s-]?256)?\s*(?:fingerprint)?\s*[:=/]?\s*/

function fingerprintHex(value: string): string {
  return value.replace(INVISIBLE_RE, '').trim().toLowerCase().replace(LABEL_RE, '').replace(/[\s:-]/g, '')
}

/** 'AB:CD:…' / 'ab cd …' / 'sha256/abcd…' / 'SHA256 Fingerprint=AB:…' → 64 lowercase hex characters, or null. Mirrors the server. */
export function normalizeFingerprint(value: string): string | null {
  const text = fingerprintHex(value)
  return /^[0-9a-f]{64}$/.test(text) ? text : null
}

export function fingerprintError(value: string): string | null {
  if (!value.trim()) return null
  if (normalizeFingerprint(value)) return null
  if (/^[0-9a-f]{40}$/.test(fingerprintHex(value))) return 'This is the SHA-1 fingerprint (40 hex characters). Copy the SHA-256 one (64).'
  return 'A SHA-256 fingerprint has 64 hex characters (colons are fine)'
}

export function portError(value: string): string | null {
  const v = value.trim()
  if (!v) return null
  if (!/^\d+$/.test(v) || Number(v) < 1 || Number(v) > 65535) return 'Enter a port from 1 to 65535'
  return null
}

export function wanPortError(value: string): string | null {
  const v = value.trim()
  if (!v) return null
  if (v.length > 40) return 'At most 40 characters'
  if (!IFACE_RE.test(v)) return 'Use the interface name without spaces, e.g. wan1 or Port2'
  return null
}

// ---- form ---------------------------------------------------------------------------------------

export interface FirewallForm {
  name: string
  brand: FirewallBrand
  model: string
  mgmtIp: string
  /** '' = no branch */
  branchId: string
  snmp: SnmpV3Value
  clearSnmp: boolean
  /** FortiGate: REST API key. Sophos: the API admin's password. */
  apiSecret: string
  apiUsername: string
  apiPort: string
  apiCert: string
  clearApi: boolean
}

export type FirewallFormErrors = Partial<
  Record<'name' | 'mgmtIp' | 'branchId' | 'snmpUser' | 'snmpAuthPass' | 'snmpPrivPass' | 'apiSecret' | 'apiUsername' | 'apiPort' | 'apiCert', string>
>

export function initialForm(fw: Firewall | null, brand: FirewallBrand = 'fortigate'): FirewallForm {
  const b = fw?.brand ?? brand
  return {
    name: fw?.name ?? '',
    brand: b,
    model: fw?.model ?? '',
    mgmtIp: fw?.mgmt_ip ?? '',
    branchId: fw?.branch_id != null ? String(fw.branch_id) : '',
    // Saved settings: protocols default to "keep saved"; new ones to the prep guide's choice.
    snmp: fw?.snmp_saved ? emptySnmpV3('', '') : emptySnmpV3(DEFAULT_PRIV[b]),
    clearSnmp: false,
    apiSecret: '',
    apiUsername: '',
    apiPort: '',
    apiCert: '',
    clearApi: false,
  }
}

export function ipChanged(f: FirewallForm, fw: Firewall | null): boolean {
  return !!fw && f.mgmtIp.trim() !== fw.mgmt_ip
}

/** What is still saved on the server after this edit. A new management IP drops saved credentials. */
export function savedAfterEdit(f: FirewallForm, fw: Firewall | null): { snmp: boolean; api: boolean } {
  if (!fw || ipChanged(f, fw)) return { snmp: false, api: false }
  return { snmp: fw.snmp_saved, api: fw.api_saved }
}

/** "Keep saved" protocols fall back to the defaults once nothing is saved any more (e.g. a new IP). */
export function effectiveSnmp(f: FirewallForm, fw: Firewall | null): SnmpV3Value {
  if (savedAfterEdit(f, fw).snmp) return f.snmp
  return { ...f.snmp, authProto: f.snmp.authProto || 'sha256', privProto: f.snmp.privProto || DEFAULT_PRIV[f.brand] }
}

function apiTouched(f: FirewallForm): boolean {
  return !!(f.apiSecret || f.apiUsername.trim() || f.apiPort.trim() || f.apiCert.trim())
}

export function validateFirewallForm(f: FirewallForm, fw: Firewall | null, opts: { branchRequired?: boolean } = {}): FirewallFormErrors {
  const e: FirewallFormErrors = {}
  const saved = savedAfterEdit(f, fw)
  if (!f.name.trim()) e.name = 'Name is required'
  else if (f.name.trim().length > 120) e.name = 'At most 120 characters'
  const ip = mgmtIpError(f.mgmtIp)
  if (ip) e.mgmtIp = ip
  if (opts.branchRequired && !f.branchId) e.branchId = 'Choose a branch'

  if (!f.clearSnmp && snmpV3Touched(f.snmp, saved.snmp)) {
    const s = effectiveSnmp(f, fw)
    if (!saved.snmp) {
      if (!s.user.trim()) e.snmpUser = 'Enter the SNMPv3 username'
      if (!s.authPass) e.snmpAuthPass = 'Enter the auth password'
      if (!s.privPass) e.snmpPrivPass = 'Enter the privacy password'
    }
    if (s.authPass && s.authPass.length < MIN_SNMP_PASSWORD) e.snmpAuthPass = `At least ${MIN_SNMP_PASSWORD} characters`
    if (s.privPass && s.privPass.length < MIN_SNMP_PASSWORD) e.snmpPrivPass = `At least ${MIN_SNMP_PASSWORD} characters`
  }

  if (!f.clearApi && apiTouched(f)) {
    const sophos = f.brand === 'sophos'
    if (!saved.api && !f.apiSecret) e.apiSecret = sophos ? "Enter the API admin's password" : 'Enter the API token'
    if (sophos && !saved.api && !f.apiUsername.trim()) e.apiUsername = 'Enter the API username'
    const port = portError(f.apiPort)
    if (port) e.apiPort = port
    const cert = fingerprintError(f.apiCert)
    if (cert) e.apiCert = cert
  }
  return e
}

/** POST body for a new firewall, or a PATCH body with only what changed. */
export function firewallBody(f: FirewallForm, fw: Firewall | null): FirewallInput {
  const saved = savedAfterEdit(f, fw)
  const body: FirewallInput = {}
  const name = f.name.trim()
  const model = f.model.trim()
  const ip = f.mgmtIp.trim()
  const branch = f.branchId ? Number(f.branchId) : null
  if (!fw) {
    Object.assign(body, { name, brand: f.brand, mgmt_ip: ip, branch_id: branch })
    if (model) body.model = model
  } else {
    if (name !== fw.name) body.name = name
    if ((model || null) !== fw.model) body.model = model || null
    if (ip !== fw.mgmt_ip) body.mgmt_ip = ip
    if (branch !== fw.branch_id) body.branch_id = branch
  }

  if (fw && f.clearSnmp) body.snmp = null
  else if (snmpV3Touched(f.snmp, saved.snmp)) body.snmp = snmpV3Body(effectiveSnmp(f, fw))

  if (fw && f.clearApi) body.api_token = null
  else if (apiTouched(f)) {
    if (f.apiSecret) body.api_token = f.apiSecret
    if (f.brand === 'sophos' && f.apiUsername.trim()) body.api_username = f.apiUsername.trim()
    if (f.apiPort.trim()) body.api_port = Number(f.apiPort.trim())
    if (f.apiCert.trim()) body.api_cert_sha256 = normalizeFingerprint(f.apiCert) ?? f.apiCert.trim()
  }
  return body
}

// ---- WAN ports (lines linked to this firewall) ----------------------------------------------------

export interface WanRow {
  lineId: number
  port: string
}

export function initialWanRows(lines: Line[], fwId: number | null): WanRow[] {
  if (fwId === null) return []
  return lines.filter((l) => l.firewall_id === fwId).map((l) => ({ lineId: l.id, port: l.firewall_port ?? '' }))
}

export interface LineChange {
  id: number
  name: string
  body: { firewall_id: number | null; firewall_port: string | null }
}

/** PATCH /lines/{id} calls that make the lines match the rows: link + port, or unlink removed ones. */
export function wanLineChanges(rows: WanRow[], lines: Line[], fwId: number): LineChange[] {
  const out: LineChange[] = []
  const inRows = new Set(rows.map((r) => r.lineId))
  for (const r of rows) {
    const l = lines.find((x) => x.id === r.lineId)
    if (!l) continue
    const port = r.port.trim() || null
    if (l.firewall_id !== fwId || (l.firewall_port ?? null) !== port)
      out.push({ id: l.id, name: l.name, body: { firewall_id: fwId, firewall_port: port } })
  }
  for (const l of lines)
    if (l.firewall_id === fwId && !inRows.has(l.id)) out.push({ id: l.id, name: l.name, body: { firewall_id: null, firewall_port: null } })
  return out
}
