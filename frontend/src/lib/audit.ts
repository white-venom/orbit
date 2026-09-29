// Plain-English names for audit log actions (the backend records keys such as "device.approve").

const ACTION_LABEL: Record<string, string> = {
  'auth.login': 'Signed in',
  'auth.login_failed': 'Sign-in failed',
  'auth.login_locked': 'Sign-in blocked (too many tries)',
  'auth.logout': 'Signed out',
  'auth.change_password': 'Changed own password',
  'auth.change_password_denied': 'Password change refused',
  'auth.totp_setup': 'Started 2-step verification setup',
  'auth.totp_enable': 'Turned on 2-step verification',
  'auth.totp_disable': 'Turned off 2-step verification',
  'auth.totp_disable_denied': 'Turning off 2-step verification refused',
  'auth.step_up': 'Confirmed it was them (password or 2FA code)',
  'auth.step_up_denied': 'Confirmation refused (wrong password or code)',
  'auth.step_up_locked': 'Confirmation blocked (too many tries)',
  'branch.create': 'Added a branch',
  'branch.update': 'Changed a branch',
  'branch.delete': 'Deleted a branch',
  'room.create': 'Added a room',
  'room.update': 'Changed a room',
  'room.delete': 'Deleted a room',
  'device.approve': 'Approved a device',
  'device.approve_bulk': 'Approved devices',
  'device.bulk_update': 'Moved or changed devices',
  'device.create': 'Added a device',
  'device.update': 'Changed a device',
  'device.retire': 'Retired a device',
  'device.ignore': 'Ignored an unknown device',
  'device.restore': 'Restored an ignored device',
  'device.export_layout': 'Downloaded the layout CSV',
  'device.import_layout': 'Imported a layout CSV',
  'device.place_by_name': 'Placed devices by name',
  'device.serves_rule': 'Re-applied a server rule',
  'device.identity_keep': 'Kept the current agent of a device',
  'device.identity_move': 'Moved a device to its new agent',
  'device.identity_accept_mesh': 'Accepted a new remote-control link',
  'discovery.run': 'Started a network scan',
  'firewall.create': 'Added a firewall',
  'firewall.update': 'Changed a firewall',
  'firewall.delete': 'Removed a firewall',
  'firewall.test': 'Tested a firewall connection',
  'line.create': 'Added an internet line',
  'line.update': 'Changed an internet line',
  'line.delete': 'Removed an internet line',
  'network.create': 'Added a network',
  'network.update': 'Changed a network',
  'network.delete': 'Removed a network',
  'user.create': 'Created a staff account',
  'user.update': 'Changed a staff account',
  'user.reset_password': "Reset someone's password",
  'user.reset_password_denied': 'Password reset refused',
  'agent_update.rollout': 'Started an agent rollout',
  'agent_update.rollback': 'Started an agent rollback',
  'agent_update.pause': 'Paused an agent rollout',
  'agent_update.resume': 'Resumed an agent rollout',
  'agent_update.percent': 'Changed the share of an agent rollout',
  'agent_update.reset_identity': "Reset a PC's update identity",
  'agent.installer_download': 'Downloaded the agent installer',
  'agent.installer_link': 'Made a 1-hour installer download link',
}

/** "device.approve" → "Approved a device"; unknown keys become "Device: approve". */
export function auditActionLabel(action: string): string {
  const known = ACTION_LABEL[action]
  if (known) return known
  const [area, ...rest] = action.split('.')
  const what = rest.join(' ').replace(/_/g, ' ')
  const head = area.charAt(0).toUpperCase() + area.slice(1).replace(/_/g, ' ')
  return what ? `${head}: ${what}` : head
}

const TARGET_LABEL: Record<string, string> = {
  device: 'Device',
  branch: 'Branch',
  room: 'Room',
  line: 'Internet line',
  firewall: 'Firewall',
  network: 'Network',
  user: 'Staff account',
  agent_rollout: 'Agent rollout',
}

export function auditTargetLabel(type: string): string {
  return TARGET_LABEL[type] ?? type.charAt(0).toUpperCase() + type.slice(1).replace(/_/g, ' ')
}

/**
 * The Target column: "Staff account: admin", "Device: HO-R1-PC01", "Devices: A, B and 3 more" (a bulk approval),
 * or "Branch #3" when the backend has no name (deleted since). `linkId` = the device page to open, if one.
 */
export function auditTarget(e: {
  target_type: string | null
  target_id: number | string | null
  target_name?: string | null
  detail?: Record<string, unknown> | null
}): { text: string; linkId: number | null } | null {
  if (!e.target_type) return null
  const label = auditTargetLabel(e.target_type)
  const ids = Array.isArray(e.detail?.approved_ids) ? (e.detail.approved_ids as unknown[]).filter((x): x is number => typeof x === 'number') : []
  const bulk = e.target_type === 'device' && e.target_id === null && ids.length > 0
  const linkId =
    e.target_type === 'device' ? (typeof e.target_id === 'number' ? e.target_id : bulk && ids.length === 1 ? ids[0] : null) : null
  if (e.target_name) return { text: `${bulk && ids.length > 1 ? 'Devices' : label}: ${e.target_name}`, linkId }
  return { text: `${label}${e.target_id !== null ? ` #${e.target_id}` : ''}`, linkId }
}

/** Detail values as short text: lists joined, objects as "key: value" pairs. */
export function auditValue(v: unknown): string {
  if (v === null || v === undefined || v === '') return '—'
  if (Array.isArray(v)) return v.length ? v.map(auditValue).join(', ') : 'none'
  if (typeof v === 'object')
    return Object.entries(v as Record<string, unknown>)
      .map(([k, x]) => `${k.replace(/_/g, ' ')}: ${auditValue(x)}`)
      .join('; ')
  if (typeof v === 'boolean') return v ? 'yes' : 'no'
  return String(v)
}
