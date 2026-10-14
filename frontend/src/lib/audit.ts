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
  'auth.change_password_locked': 'Password change blocked (too many tries)',
  'auth.totp_disable_locked': 'Turning off 2-step verification blocked (too many tries)',
  'auth.options': 'Changed the sign-in options ("Remember me")',
  'branch.create': 'Added a branch',
  'branch.update': 'Changed a branch',
  'branch.delete': 'Deleted a branch',
  'room.create': 'Added a room',
  'room.update': 'Changed a room',
  'room.delete': 'Deleted a room',
  'room.ip_range_add': 'Added an IP range to a room',
  'room.ip_range_delete': 'Removed an IP range from a room',
  'placement.move_back': 'Asked for a PC to be moved back to its room',
  'placement.change_room': 'Changed a PC\'s room to where it is now',
  'placement.rebaseline': 'Accepted a PC\'s new position',
  'placement.snooze': 'Allowed a PC to stay out of place for a while',
  'device.approve': 'Approved a device',
  'device.approve_bulk': 'Approved devices',
  'device.bulk_update': 'Moved or changed devices',
  'device.create': 'Added a device',
  'device.update': 'Changed a device',
  'device_category.create': 'Added a device category',
  'device_category.update': 'Changed a device category',
  'device_category.delete': 'Deleted a device category',
  'device_category.reorder': 'Changed the order of the device categories',
  'device.retire': 'Retired a device',
  'device.purge': 'Deleted a device for good',
  'device.ignore': 'Ignored an unknown device',
  'device.restore': 'Restored an ignored device',
  'device.export_layout': 'Downloaded the layout CSV',
  'device.import_layout': 'Imported a layout CSV',
  'device.place_by_name': 'Placed devices by name',
  'device.serves_rule': 'Re-applied a server rule',
  'device.identity_keep': 'Kept the current agent of a device',
  'device.identity_move': 'Moved a device to its new agent',
  'device.identity_accept_mesh': 'Accepted a new remote-control link',
  'device.identity_accept_os': 'Accepted a new operating system for a device',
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
  'user.reset_password_locked': 'Password reset blocked (too many tries)',
  'agent_update.rollout': 'Started an agent rollout',
  'agent_update.rollback': 'Started an agent rollback',
  'agent_update.pause': 'Paused an agent rollout',
  'agent_update.resume': 'Resumed an agent rollout',
  'agent_update.percent': 'Changed the share of an agent rollout',
  'agent_update.reset_identity': "Reset a PC's update identity",
  'agent.installer_download': 'Downloaded the agent installer',
  'agent.installer_link': 'Made a 1-hour installer download link',
  'agent_update.release_upload': 'Uploaded a signed agent release',
  'agent_update.release_refused': 'Agent release refused (signature or file check)',
  'agent_update.installer_version': 'Chose the installer for new installs',
  // Automatic agent updates (the dashboard's "Automatic updates" writes the ones without a person)
  'agent_update.auto_settings': 'Changed the automatic agent update settings',
  'agent_update.auto_start': 'Automatic agent update started',
  'agent_update.auto_stage': 'Automatic agent update moved to the next stage',
  'agent_update.auto_pause': 'Automatic agent update paused',
  'agent_update.auto_resume': 'Automatic agent update resumed',
  'agent_update.auto_stop': 'Automatic agent update stopped (turned off)',
  'agent_update.auto_done': 'Automatic agent update finished',
  // Phase 2: scripts, software and jobs
  'script.create': 'Added a script to the library',
  'script.update': 'Changed a script',
  'script.delete': 'Deleted a script',
  'script.deactivate': 'Turned off a script (jobs had used it)',
  'script.run': 'Ran a script',
  'software.upload': 'Uploaded an installer',
  'software.update': 'Changed a software package',
  'software.delete': 'Deleted a software package',
  'software.install': 'Installed software',
  'software.download': 'A PC downloaded an installer',
  'job.cancel': 'Cancelled a job',
  'remote.screenshot': 'Took a screenshot',
  'remote.screenshot_view': 'Viewed a screenshot',
  screenshot: 'Took a screenshot again (retry)',
  // Phase 2: remote sessions
  'remote.session': 'Started a remote session',
  'remote.session_end': 'Ended a remote session early',
  'remote.shadow': "Got the command to shadow a user's session",
  'remote.settings': 'Changed the remote control settings',
  // Remote > Files (Orbit's file explorer)
  'files.open': "Opened a PC's files",
  'files.mkdir': 'Made a folder on a PC',
  'files.rename': 'Renamed a file or folder on a PC',
  'files.delete': 'Deleted files on a PC',
  'files.upload': 'Uploaded a file to a PC',
  'files.download': 'Downloaded a file from a PC',
  'files.upload_folder': 'Uploaded a folder to a PC',
  'files.download_zip': 'Downloaded files from a PC as a .zip',
  // Phase 2: power
  'power.restart': 'Restarted a device',
  'power.shutdown': 'Shut down a device',
  'power.sleep': 'Put a device to sleep',
  'power.wake': 'Woke a device',
  'power.cancel': 'Stopped a pending restart or shutdown',
  'power.fix_wake': 'Fixed wake settings on a device',
  'power.protect': 'Changed "Never switch off"',
  'power.trading_pc': 'Changed "Trading PC" (moved the device between categories)',
  'power.schedule_create': 'Added a power schedule',
  'power.schedule_update': 'Changed a power schedule',
  'power.schedule_delete': 'Deleted a power schedule',
  'power.schedule_run': 'A power schedule ran',
  'power.schedule_run_now': 'Ran a power schedule now',
  // Phase 2b: Orbit Setup
  'install_code.create': 'Made an install code',
  'install_code.revoke': 'Cancelled an install code',
  'install_code.reveal': 'Showed an install code again',
  'agent.push_install_download': 'A relay PC downloaded the installer (Install by IP)',
  'setup.enroll': 'Orbit Setup installed on a PC',
  'setup.enroll_refused': 'Orbit Setup refused on a PC',
  'setup.settings': 'Changed the public download page',
  // Phase 2b: messages, Windows updates, reports
  message: 'Sent a message to a PC',
  'windows.update': 'Installed Windows updates',
  'report.work_hours_download': 'Downloaded the work hours report',
  'report.app_usage_download': 'Downloaded the app usage report',
  'report.compliance_download': 'Downloaded the compliance report',
  'report.settings': "Changed the firm's name on reports",
  // Restrictions (USB, downloads, copy-paste and the other blocks)
  'restrictions.settings': 'Changed the restriction settings',
  'restrictions.profile_create': 'Added a restriction profile',
  'restrictions.profile_update': 'Changed a restriction profile',
  'restrictions.profile_delete': 'Deleted a restriction profile',
  'restrictions.assign': 'Assigned restriction profiles',
  'restrictions.pause': 'Paused all restrictions',
  'restrictions.resume': 'Turned restrictions back on',
  'restrictions.exception': 'Added a restriction exception',
  'restrictions.exception_delete': 'Removed a restriction exception',
  'restrictions.unlock': 'Unlocked a restriction for a while',
  'restrictions.unlock_end': 'Ended a restriction unlock early',
  'restrictions.request_approve': 'Approved a USB access request',
  'restrictions.request_decline': 'Declined a USB access request',
  'restrictions.assign_refused': 'Restriction change refused',
  'alerts.ack': 'Acknowledged an alert',
  'alerts.resolve': 'Resolved an alert',
  'alerts.mute': 'Muted an alert',
  'alerts.rules': 'Changed the alert rules',
  'retention.run':'Nightly clean-up of old history',
  'policy.apply': 'Sent the restrictions to PCs now',
  'retention.settings': 'Changed how long history is kept',
  'export.pdf': 'Exported a PDF',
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
  agent_auto_run: 'Automatic agent update',
  agent_version: 'Agent version',
  power_schedule: 'Power schedule',
  script: 'Script',
  software_package: 'Software package',
  control_job: 'Job',
  install_code: 'Install code',
  enrollment: 'Orbit Setup details',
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

/** A change recorded as {from, to}: a device's category, a category's name or colour. */
function isChange(v: unknown): v is { from: unknown; to: unknown } {
  if (typeof v !== 'object' || v === null || Array.isArray(v)) return false
  const keys = Object.keys(v)
  return keys.length === 2 && keys.includes('from') && keys.includes('to')
}

/** Detail values as short text: lists joined, objects as "key: value" pairs, {from, to} as "from -> to". */
export function auditValue(v: unknown): string {
  if (v === null || v === undefined || v === '') return '—'
  if (Array.isArray(v)) return v.length ? v.map(auditValue).join(', ') : 'none'
  if (isChange(v)) {
    const side = (x: unknown) => (x === null || x === undefined || x === '' ? 'none' : auditValue(x))
    return `${side(v.from)} → ${side(v.to)}`
  }
  if (typeof v === 'object')
    return Object.entries(v as Record<string, unknown>)
      .map(([k, x]) => `${k.replace(/_/g, ' ')}: ${auditValue(x)}`)
      .join('; ')
  if (typeof v === 'boolean') return v ? 'yes' : 'no'
  return String(v)
}
