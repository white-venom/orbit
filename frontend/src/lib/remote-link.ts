// Remote control's link to MeshCentral (T7, backend app/remote_link.py): the device page's chip and its details, the
// "Repair remote control" request (the PC's own updater reinstalls its MeshCentral agent), and the Devices filter
// "Remote control broken". The reasons and fixes come from the backend in plain English; this only labels them.
import { apiPost } from './api'
import { relativeTime } from './format'
import type { StatusView } from './status'
import type { AntivirusCause, MeshAgentReport, MeshRepair, RemoteLink, RemoteLinkState } from './types'

export const remoteLinkApi = {
  /** devices.manage + remote.control, "confirm it's you". Returns the device's new link state with the request.
   *  replaceUnknown: "Replace anyway" for a MeshCentral agent Orbit can't identify (no readable .msh). */
  repair: (deviceId: number, replaceUnknown = false) =>
    apiPost<RemoteLink>(`/devices/${deviceId}/remote-link/repair`, { replace_unknown: replaceUnknown }),
}

const SHORT: Record<RemoteLinkState, string> = {
  ok: 'works',
  offline: 'agent not connected',
  unknown_node: 'unknown to MeshCentral',
  no_mesh_agent: 'no MeshCentral agent',
  other_server: 'other server',
  blocked: 'blocked',
  not_reported: 'not reported',
}

/** The header chip, or null when there is nothing to say (it works, the PC is off, or remote control never applies). */
export function remoteLinkChip(link: RemoteLink | null | undefined): StatusView | null {
  // O78: right after Orbit starts, it is still reading MeshCentral's list: "checking", not "not connected".
  if (link?.checking && link.applies) return { kind: 'unknown', label: 'Checking remote control…' }
  if (!link || !link.applies || !link.broken) return null
  if (link.state === 'blocked' && (link.antivirus === 'yes' || link.antivirus === 'likely')) {
    return { kind: 'crit', label: 'Remote control: blocked by antivirus' }
  }
  return { kind: link.state === 'offline' ? 'warn' : 'crit', label: `Remote control: ${SHORT[link.state]}` }
}

/** The fallback when the backend sends no antivirus_note (older backends). */
export const ANTIVIRUS_TEXT: Record<AntivirusCause, string> = {
  yes: 'Yes: Microsoft Defender flagged the MeshCentral agent',
  likely: 'Probably: its program file was removed',
  no: 'No sign of it on the PC',
  unknown: "Can't tell from what the PC reports",
}

/** "Is an antivirus the cause?" in plain words: the backend's note, else the general answer. */
export function antivirusText(link: Pick<RemoteLink, 'antivirus' | 'antivirus_note'>): string {
  return link.antivirus_note || ANTIVIRUS_TEXT[link.antivirus]
}

const SERVICE_TEXT: Record<string, string> = {
  running: 'Running',
  stopped: 'Stopped',
  starting: 'Starting',
  stopping: 'Stopping',
  paused: 'Paused',
  missing: 'Not installed',
  unknown: 'Unknown',
}

/** The PC's own report as label / value rows (empty without a report). */
export function reportRows(r: MeshAgentReport | null | undefined): [string, string][] {
  if (!r) return []
  const rows: [string, string][] = []
  const disabled = r.start_type === 'disabled' ? ' (disabled)' : ''
  rows.push(['MeshCentral agent service', `${SERVICE_TEXT[r.service] ?? r.service}${disabled}`])
  rows.push(['Program file (MeshAgent.exe)', r.exe ? 'Present' : 'Missing'])
  if (r.msh === false && r.service !== 'missing') rows.push(['Settings file (.msh)', 'Not readable'])
  if (r.skipped) rows.push(['Installed', 'Without MeshCentral, on purpose'])
  if (r.server_host) {
    const where = r.server_port ? `${r.server_host}:${r.server_port}` : r.server_host
    rows.push(['Its server', `${where}${r.server_ours === false ? " (not Orbit's)" : r.server_ours ? " (Orbit's)" : ''}`])
  }
  if (r.group_ours === false) rows.push(['Its device group', "Not one of Orbit's"])
  if (r.reachable !== null && r.checked_host) {
    rows.push([`Reaches ${r.checked_host}:${r.checked_port ?? ''}`.replace(/:$/, ''), r.reachable ? 'Yes' : 'No'])
  }
  if (r.defender_threat) {
    const when = r.defender_at ? `, ${r.defender_at.slice(0, 10)}` : ''
    const action = r.defender_action ? ` (${r.defender_action})` : ''
    rows.push(['Defender detection', `${r.defender_threat}${when}${action}`])
  }
  if (r.checked_at) rows.push(['Checked', relativeTime(r.checked_at)])
  return rows
}

/** One line on the last repair. */
export function repairText(r: MeshRepair | null | undefined, now: number = Date.now()): string | null {
  if (!r) return null
  const who = r.requested_by ? ` by ${r.requested_by}` : ''
  switch (r.status) {
    case 'requested':
      if (r.waits_for_close)
        return `Repair asked${who} ${relativeTime(r.requested_at, now)}: this is a Trading PC, so it runs after the market closes (${r.waits_for_close}).`
      return `Repair asked${who} ${relativeTime(r.requested_at, now)}: waiting for the PC (its updater checks in every 15 minutes).`
    case 'sent':
      return `Repair sent to the PC ${relativeTime(r.sent_at, now)}: it is reinstalling its MeshCentral agent.`
    case 'done':
      return `Repaired ${relativeTime(r.finished_at, now)}: ${r.detail ?? 'the MeshCentral agent was reinstalled'}. Orbit links the new agent as soon as MeshCentral sees it (usually within minutes).`
    case 'failed':
      return `Repair failed ${relativeTime(r.finished_at, now)}: ${r.detail ?? 'see update.log on the PC'}`
    case 'refused':
      return `The PC refused the repair ${relativeTime(r.finished_at, now)}: ${r.detail ?? 'see update.log on the PC'}`
    case 'expired':
      return `Repair asked ${relativeTime(r.requested_at, now)}, but the PC did not pick it up in 24 hours.`
  }
}

/** A repair is on its way (no new one until it ends or expires). */
export function repairOpen(r: MeshRepair | null | undefined): boolean {
  return !!r && (r.status === 'requested' || r.status === 'sent')
}

// ---- the Devices filter ----------------------------------------------------------------------------------------------

export type RemoteFilter = 'broken'
export const REMOTE_FILTERS: { value: RemoteFilter; label: string }[] = [{ value: 'broken', label: 'Remote control broken' }]

export function readRemoteFilter(v: string | null): RemoteFilter | '' {
  return REMOTE_FILTERS.some((f) => f.value === v) ? (v as RemoteFilter) : ''
}
