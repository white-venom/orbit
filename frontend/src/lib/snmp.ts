// SNMPv3 settings shared by the switch (Add device) and firewall forms.
import type { SwitchSnmp } from './types'

export type SnmpAuthProto = NonNullable<SwitchSnmp['auth_protocol']>
export type SnmpPrivProto = NonNullable<SwitchSnmp['priv_protocol']>

export const SNMP_AUTH_PROTOCOLS: SnmpAuthProto[] = ['sha256', 'sha512', 'sha384', 'sha224', 'sha1', 'md5']
export const SNMP_PRIV_PROTOCOLS: SnmpPrivProto[] = ['aes128', 'aes256', 'aes256c', 'aes192', 'des']

/** Option labels with the names the firewalls show, so "AES" on a FortiGate or Sophos is matched to AES-128. */
export const SNMP_AUTH_LABEL: Record<SnmpAuthProto, string> = {
  sha256: 'SHA-256',
  sha512: 'SHA-512',
  sha384: 'SHA-384',
  sha224: 'SHA-224',
  sha1: 'SHA-1 (shown as "SHA")',
  md5: 'MD5',
}
export const SNMP_PRIV_LABEL: Record<SnmpPrivProto, string> = {
  aes128: 'AES-128 (shown as "AES")',
  aes256: 'AES-256 ("AES256")',
  aes256c: 'AES-256 Cisco ("AES256 Cisco")',
  aes192: 'AES-192',
  des: 'DES',
}

/** Form state. An empty protocol means "keep the saved one" (only offered when settings are saved). */
export interface SnmpV3Value {
  user: string
  authProto: SnmpAuthProto | ''
  authPass: string
  privProto: SnmpPrivProto | ''
  privPass: string
}

export function emptySnmpV3(privProto: SnmpPrivProto | '' = 'aes128', authProto: SnmpAuthProto | '' = 'sha256'): SnmpV3Value {
  return { user: '', authProto, authPass: '', privProto, privPass: '' }
}

/** True when something was typed (or, for saved settings, a protocol was picked). */
export function snmpV3Touched(v: SnmpV3Value, saved: boolean): boolean {
  if (v.user.trim() || v.authPass || v.privPass) return true
  return saved && (v.authProto !== '' || v.privProto !== '')
}

/** The API body: only the filled values, so the server keeps saved ones for the rest. */
export function snmpV3Body(v: SnmpV3Value): Partial<SwitchSnmp> {
  const body: Partial<SwitchSnmp> = { version: '3' }
  if (v.user.trim()) body.security_name = v.user.trim()
  if (v.authProto) body.auth_protocol = v.authProto
  if (v.authPass) body.auth_passphrase = v.authPass
  if (v.privProto) body.priv_protocol = v.privProto
  if (v.privPass) body.priv_passphrase = v.privPass
  return body
}
