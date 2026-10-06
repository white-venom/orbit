// Phase 2 control: screenshots (req 17). One picture per signed-in user session, taken on the PC and shown here.
import { apiGet, apiPost } from './api'
import { AGENT_DEVICE_TYPES } from './status'
import type { DeviceDetail } from './types'

export type ScreenshotJobStatus = 'queued' | 'running' | 'done' | 'cancelled'
export type ScreenshotTargetStatus =
  | 'queued'
  | 'waiting'
  | 'running'
  | 'ok'
  | 'failed'
  | 'refused'
  | 'skipped'
  | 'cancelled'
  | 'expired'

export interface Screenshot {
  id: number
  job_id: number | null
  session_id: number | null
  username: string | null
  taken_at: string
  taken_by: string | null
  width: number
  height: number
  size_bytes: number
  mime: string
}

export interface ScreenshotJob {
  id: number
  status: ScreenshotJobStatus
  target_status: ScreenshotTargetStatus
  reason: string | null
  taken: number
  /** The PC's notes on sessions it could not capture ("session 1: could not capture the screen (lock screen …)"). */
  skipped?: string[]
}

export interface ScreenshotList {
  as_of: string
  items: Screenshot[]
  job: ScreenshotJob | null
}

/** Whether to show the Screenshot button for this device: every agent device type (branch PCs are often "RDP-
 * connected PC"), and only when the Orbit agent (with MeshCentral) is on it. */
export function showsScreenshotButton(d: DeviceDetail): boolean {
  return AGENT_DEVICE_TYPES.includes(d.type) && d.discovered_by === 'agent'
}

const FINAL_TARGET: ScreenshotTargetStatus[] = ['ok', 'failed', 'refused', 'skipped', 'cancelled', 'expired']

/** True once a take is over (the job is done/cancelled, or its one device reached a final state). */
export function jobFinished(job: ScreenshotJob | null): boolean {
  if (!job) return false
  return job.status === 'done' || job.status === 'cancelled' || FINAL_TARGET.includes(job.target_status)
}

/** A short line describing where a running take is (for the progress view). */
export function progressText(job: ScreenshotJob | null): string {
  if (!job) return 'Starting…'
  if (job.target_status === 'waiting') return 'Waiting for the PC to come online…'
  if (job.taken > 0) return `${job.taken} picture${job.taken === 1 ? '' : 's'} so far…`
  return 'Taking the picture on the PC…'
}

/** A PC's skip note in plain words. */
export function skipText(note: string): string {
  const n = note.toLowerCase()
  if (n.includes('lock screen') || n.includes('secure desktop'))
    return 'The screen is locked, or a Windows security prompt is open. Windows allows no picture of it: try again while someone is working on the PC.'
  if (n.includes('nobody is signed in')) return 'No one is signed in on this PC right now, so there is no screen to capture.'
  if (n.includes('disconnected')) return 'The user’s session is disconnected, so it has no screen to capture.'
  if (n.includes('upload failed')) return 'The PC took the picture but could not send it to Orbit.'
  if (n.includes('too large')) return 'The picture was too large to send.'
  if (n.includes('could not be saved')) return 'The PC could not save the picture. Try again; if it repeats, tell IT.'
  if (n.includes('longer than 30 seconds')) return 'The PC took too long to take the picture. Try again in a minute.'
  if (n.includes('could not run in the session')) return 'Orbit could not start the capture in the user’s session. Try again; if it repeats, tell IT.'
  return note
}

/** One line per skipped session for the list under the pictures, e.g. "Session 3 (anil): disconnected". */
export function skipLine(note: string): string {
  const m = /^(session \d+(?: \([^)]*\))?):\s*(.*)$/i.exec(note.trim())
  if (!m) return skipText(note)
  const who = m[1].charAt(0).toUpperCase() + m[1].slice(1)
  const rest = m[2].toLowerCase().includes('disconnected') ? 'disconnected' : skipText(m[2])
  return `${who}: ${rest}`
}

/** Why a finished take produced no pictures, or null when it did. */
export function failureText(job: ScreenshotJob | null, pictures: number): boolean | string {
  if (!job || pictures > 0) return false
  if (job.target_status === 'ok' || job.status === 'done') {
    const why = [...new Set((job.skipped ?? []).map(skipText))]
    return why.length ? why.join(' ') : 'No one is signed in on this PC right now, so there is no screen to capture.'
  }
  return job.reason || 'The screenshot could not be taken. Open the job for details.'
}

export const imageUrl = (id: number) => `/api/screenshots/${id}/image`

export const screenshotApi = {
  take: (deviceId: number) => apiPost<{ job_id: number }>(`/devices/${deviceId}/screenshot`),
  list: (deviceId: number, jobId?: number) =>
    apiGet<ScreenshotList>(`/devices/${deviceId}/screenshots`, jobId ? { job_id: jobId } : undefined),
}
