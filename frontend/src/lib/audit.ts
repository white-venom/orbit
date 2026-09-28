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
