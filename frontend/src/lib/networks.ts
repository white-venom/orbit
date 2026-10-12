// Network purpose (backend app/net_purpose.py): where a subnet is used, and so whether its devices should
// reach the internet. Only "trading" means no internet expected; management NICs are neutral.
import type { Network, NetworkInput, NetworkPurpose } from './types'
import type { StatusView } from './status'

export const PURPOSES: NetworkPurpose[] = ['trading', 'internet', 'office', 'branch', 'management', 'unknown']

export const purposeLabel: Record<NetworkPurpose, string> = {
  trading: 'Trading LAN',
  internet: 'Internet access',
  office: 'Office LAN',
  branch: 'Branch LAN',
  management: 'Management',
  unknown: 'Not set',
}

/** One line per purpose for the select and the tooltips. */
export const purposeHint: Record<NetworkPurpose, string> = {
  trading: 'Exchange / trading LAN. No internet expected: "LAN only" is normal for devices only on this network.',
  internet: 'A network whose job is internet access (e.g. broadband). Internet expected.',
  office: 'A normal office LAN. Internet expected.',
  branch: 'A branch office LAN. Internet expected.',
  management: 'Switch, firewall or server management network. Neutral: it never decides whether internet is expected.',
  unknown: 'Purpose not set yet. Treated like an office LAN (internet expected).',
}

export function purposeStatus(p: NetworkPurpose): StatusView {
  if (p === 'trading') return { kind: 'info', label: purposeLabel.trading }
  if (p === 'unknown') return { kind: 'warn', label: purposeLabel.unknown }
  return { kind: 'unknown', label: purposeLabel[p] }
}

// ---- Add / edit form checks (the backend checks again and normalises the CIDR) ----------------------------

const IPV4_RE = /^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$/

/** 32-bit number of an IPv4 address, or null when it isn't one. */
export function ipv4ToInt(ip: string): number | null {
  const m = IPV4_RE.exec(ip.trim())
  if (!m) return null
  const parts = m.slice(1).map(Number)
  if (parts.some((p) => p > 255)) return null
  return ((parts[0] << 24) >>> 0) + (parts[1] << 16) + (parts[2] << 8) + parts[3]
}

function intToIpv4(n: number): string {
  return [n >>> 24, (n >>> 16) & 255, (n >>> 8) & 255, n & 255].join('.')
}

/** IPv4 CIDR parts, or null. Accepts host bits ("192.168.5.7/24"): the network address is worked out. */
export function parseCidr(v: string): { network: string; prefix: number; base: number; mask: number } | null {
  const [ip, bits, extra] = v.trim().split('/')
  if (extra !== undefined || bits === undefined || !/^\d{1,2}$/.test(bits)) return null
  const n = ipv4ToInt(ip)
  const prefix = Number(bits)
  if (n === null || prefix > 32) return null
  const mask = prefix === 0 ? 0 : (0xffffffff << (32 - prefix)) >>> 0
  const base = (n & mask) >>> 0
  return { network: `${intToIpv4(base)}/${prefix}`, prefix, base, mask }
}

/** True for an IPv4 address outside the private, shared (CGNAT), loopback, link-local and multicast ranges:
 *  an internet (public) address, such as a leased line's static IP. */
export function isPublicIpv4(ip: string): boolean {
  const n = ipv4ToInt(ip)
  if (n === null) return false
  const inRange = (base: string, prefix: number) => {
    const mask = prefix === 0 ? 0 : (0xffffffff << (32 - prefix)) >>> 0
    return ((n & mask) >>> 0) === ipv4ToInt(base)
  }
  const notPublic: [string, number][] = [
    ['0.0.0.0', 8], ['10.0.0.0', 8], ['100.64.0.0', 10], ['127.0.0.0', 8], ['169.254.0.0', 16],
    ['172.16.0.0', 12], ['192.168.0.0', 16], ['224.0.0.0', 3],
  ]
  return !notPublic.some(([base, prefix]) => inRange(base, prefix))
}

/** Help for an address typed without a usable range: a public IP (alone or /32) belongs on the Lines page
 *  (an internet line's static IP), an office address alone gets its /24 as a one-click suggestion. */
export function networkInputHint(v: string): { kind: 'public'; ip: string } | { kind: 'host'; suggestion: string } | null {
  const s = v.trim()
  const ip = s.endsWith('/32') ? s.slice(0, -3) : s
  if (ipv4ToInt(ip) === null) return null
  if (isPublicIpv4(ip)) return { kind: 'public', ip }
  if (s.includes('/')) return null
  const p = parseCidr(`${ip}/24`)
  return p ? { kind: 'host', suggestion: p.network } : null
}

/** Error text for the Network field, or null when it is fine. IPv6 is left to the server. */
export function cidrError(v: string): string | null {
  const s = v.trim()
  if (!s) return 'Enter the network, e.g. 192.168.5.0/24'
  if (s.includes(':')) return /^[0-9a-f:.]+\/\d{1,3}$/i.test(s) ? null : 'Not a valid network, e.g. 192.168.5.0/24'
  const hint = networkInputHint(s)
  if (hint?.kind === 'public') return 'This is an internet (public) IP, not an office network. Add it on the Lines page.'
  if (hint?.kind === 'host') return `Add the whole range, e.g. ${hint.suggestion}`
  const p = parseCidr(s)
  if (!p) return 'Not a valid network, e.g. 192.168.5.0/24'
  if (p.prefix < 8) return 'Too large: use /8 or smaller (a bigger number after the slash)'
  return null
}

/** "Saved as 192.168.5.0/24" when the admin typed a host address inside the network. */
export function cidrSavedAs(v: string): string | null {
  const p = v.includes(':') ? null : parseCidr(v)
  return p && p.network !== v.trim() ? p.network : null
}

/** Error text for the Gateway field (optional), or null. */
export function gatewayError(gw: string, cidr: string): string | null {
  const s = gw.trim()
  if (!s) return null
  if (s.includes(':')) return /^[0-9a-f:.]+$/i.test(s) ? null : 'Not a valid IP address'
  const n = ipv4ToInt(s)
  if (n === null) return 'Not a valid IP address, e.g. 192.168.5.1'
  const p = parseCidr(cidr)
  if (p && ((n & p.mask) >>> 0) !== p.base) return `The gateway must be inside ${p.network}`
  return null
}

/** Error text for the VLAN field (optional), or null. */
export function vlanError(v: string): string | null {
  const s = v.trim()
  if (!s) return null
  if (!/^\d+$/.test(s) || Number(s) < 1 || Number(s) > 4094) return 'VLAN is a number from 1 to 4094'
  return null
}

/** The Add / Edit network form (text fields as typed). */
export interface NetworkForm {
  cidr: string
  name: string
  purpose: NetworkPurpose
  branchId: string
  gateway: string
  vlan: string
}

export function initialNetworkForm(n: Network | null): NetworkForm {
  return {
    cidr: n?.cidr ?? '',
    name: n?.name ?? '',
    purpose: n?.purpose ?? 'office',
    branchId: n?.branch_id ? String(n.branch_id) : '',
    gateway: n?.gateway ?? '',
    vlan: n?.vlan ? String(n.vlan) : '',
  }
}

/** The request body: everything for a new network, only the changed fields for an edit. */
export function networkBody(f: NetworkForm, n: Network | null): NetworkInput {
  const full: NetworkInput = {
    cidr: f.cidr.trim(),
    name: f.name.trim() || null,
    purpose: f.purpose,
    branch_id: f.branchId ? Number(f.branchId) : null,
    gateway: f.gateway.trim() || null,
    vlan: f.vlan.trim() ? Number(f.vlan) : null,
  }
  if (!n) return full
  const out: NetworkInput = {}
  if (full.cidr !== n.cidr) out.cidr = full.cidr
  if (full.name !== n.name) out.name = full.name
  if (full.purpose !== n.purpose) out.purpose = full.purpose
  if (full.branch_id !== n.branch_id) out.branch_id = full.branch_id
  if (full.gateway !== n.gateway) out.gateway = full.gateway
  if (full.vlan !== n.vlan) out.vlan = full.vlan
  return out
}

/**
 * Why a network can't be removed in Orbit, or null when it can. Firewall networks are what the firewall
 * reports; a network still in use would only confuse the "LAN only" rules of its devices.
 */
export function removeBlockReason(n: Pick<Network, 'cidr' | 'source' | 'devices_total'>): string | null {
  if (n.source === 'firewall')
    return `${n.cidr} comes from a firewall, so it can't be removed here. It goes away when it is removed on the firewall.`
  if (n.devices_total > 0)
    return `${n.cidr} still has ${n.devices_total} ${n.devices_total === 1 ? 'device' : 'devices'}. Move or retire them first, or keep the network and change its purpose.`
  return null
}

/**
 * A hint for the admin, or null: "set the purpose" for unknown networks, and "trading LAN?" when most
 * online devices of an office-type network report LAN only.
 */
export function purposeNudge(n: Pick<Network, 'purpose' | 'devices_online' | 'devices_lan_only'>): string | null {
  const lan = n.devices_lan_only ?? 0
  if (n.purpose === 'trading') return null
  if (n.devices_online > 0 && lan * 2 >= n.devices_online && lan >= 2)
    return `${lan} of ${n.devices_online} online devices report LAN only. If this is the trading LAN, set its purpose to Trading LAN.`
  if (n.purpose === 'unknown') return 'Set the purpose so Orbit knows whether devices here should reach the internet.'
  return null
}
