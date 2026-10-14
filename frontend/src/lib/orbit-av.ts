// Antivirus versus PC Helper (T11): the device page's rows for the agent's orbit.antivirus item (backend
// app/orbit_av.py). Is Orbit's folder on Windows Security's allowed list, which other antivirus runs, and what an
// antivirus did to Orbit's files in the last 30 days. Plain functions; components/orbit-av-rows.tsx draws them.
import type { OrbitAv, OrbitAvState } from '@/lib/types'
import type { StatusView } from '@/lib/status'

/** Where IT finds the steps (the docs are not served by the dashboard: named in plain words, like the firewall guide). */
export const ORBIT_AV_GUIDE = 'the guide "Allow PC Helper in your antivirus" (docs/setup/antivirus-allow-pc-helper.md)'

export interface OrbitAvView {
  status: StatusView
  note: string | null
}

const BLOCKED_NOTE: Record<string, string> = {
  policy: 'A Group Policy makes Windows Security ignore exclusions made on the PC. Add Orbit’s folder in the policy.',
  tamper_protection: 'Tamper Protection refused the change. Add Orbit’s folder by hand in Windows Security.',
  not_admin: 'Windows refused the change. Add Orbit’s folder by hand in Windows Security.',
}

const NO_NOTE: Record<string, string> = {
  not_tried: 'Orbit was installed before this check. The next Orbit install or update adds it.',
  removed: 'It was on the list and has been removed on the PC. The next Orbit update adds it again (unless it is switched off for this PC).',
  users_can_write: 'Not added: normal users can write into that folder.',
}

/** "Orbit allowed in Windows Security": yes / no / blocked by policy / blocked / off / not in use / unknown / unsafe. */
export function exclusionView(av: OrbitAv): OrbitAvView {
  const ex = av.exclusion
  const reason = ex.reason ?? ''
  const views: Record<OrbitAvState, OrbitAvView> = {
    yes: { status: { kind: 'ok', label: 'Yes' }, note: null },
    no: { status: { kind: 'warn', label: 'No' }, note: NO_NOTE[reason] ?? null },
    blocked: {
      status: { kind: 'crit', label: reason === 'policy' ? 'Blocked by policy' : 'Blocked' },
      note: BLOCKED_NOTE[reason] ?? 'Windows did not keep the change. Add Orbit’s folder by hand in Windows Security.',
    },
    unsafe: {
      status: { kind: 'crit', label: 'Unsafe folder' },
      note:
        `An allowed Orbit folder is no longer safe (${(ex.unsafe ?? []).join(', ') || 'see the PC'}): ` +
        'a normal user owns it or can write into it. The next Orbit install or update takes it off the list; check who changed it.',
    },
    off: { status: { kind: 'unknown', label: 'Off' }, note: 'Switched off when Orbit was installed on this PC.' },
    no_defender: {
      status: { kind: 'unknown', label: 'Not in use' },
      note: 'Microsoft Defender is not running here; another antivirus protects this PC.',
    },
    unknown: {
      status: { kind: 'unknown', label: 'Unknown' },
      note: reason === 'hidden' ? 'Windows hides the allowed list on this PC.' : null,
    },
  }
  return views[ex.state] ?? views.unknown
}

/** The other antivirus programs, turned-on ones first ("Quick Heal Total Security (off)"). */
export function otherAvText(av: OrbitAv): string | null {
  const list = av.other_av ?? []
  if (list.length === 0) return null
  return [...list]
    .sort((a, b) => Number(b.enabled) - Number(a.enabled))
    .map((p) => `${p.name}${p.enabled ? '' : ' (off)'}`)
    .join(', ')
}

/** True when the PC's user or IT must allow PC Helper by hand (another antivirus is on, or Windows refused). */
export function needsManualAllow(av: OrbitAv): boolean {
  return av.other_av.some((p) => p.enabled) || av.exclusion.state === 'blocked' || av.exclusion.state === 'no'
}

/** "Quarantine: Trojan:Win32/Wacatac.B!ml" for the newest detection; null without one. */
export function latestDetectionText(av: OrbitAv): string | null {
  const d = av.detections[0]
  if (!d) return null
  return `${d.action ?? 'Detected'}: ${d.threat ?? 'unknown threat'}`
}
