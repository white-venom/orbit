// Orbit Doctor (request 142, PC Helper 0.7.3+; backend app/orbit_doctor.py): the device page card's words.
import type { StatusView } from './status'
import type { OrbitDoctor } from './types'

const CHECK_LABELS: Record<string, string> = {
  data: "Orbit's data files",
  files: 'Program files',
  hosts: 'The hosts line',
  tasks: 'Scheduled tasks',
  monitor: 'Monitoring service',
  remote: 'Remote control',
  install: 'Interrupted install',
  clock: 'Clock',
  wmi: 'WMI',
}

/** The fails after which a check waits a day (15 min, 1 h, 4 h, then 24 h): the alert's step too. */
export const DAY_STEP = 4

export function doctorCheckLabel(check: string): string {
  return CHECK_LABELS[check] ?? check
}

/** The card's badge: what the last run found, in a few words. */
export function doctorStatus(doc: OrbitDoctor): StatusView {
  if (!doc.doctor) return { kind: 'unknown', label: 'Not run yet' }
  if (doc.backoff.some((b) => b.fails >= DAY_STEP)) return { kind: 'crit', label: 'Needs a look' }
  if (doc.backoff.length > 0 || doc.remote_stuck) return { kind: 'warn', label: 'Retrying' }
  if (doc.last_result === 'repaired') return { kind: 'info', label: 'Repaired something' }
  return { kind: 'ok', label: 'All fine' }
}
