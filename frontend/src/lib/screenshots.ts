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

/** Why a finished take produced no pictures, or null when it did. */
export function failureText(job: ScreenshotJob | null, pictures: number): boolean | string {
  if (!job || pictures > 0) return false
  if (job.target_status === 'ok' || job.status === 'done') return 'The PC reported no signed-in session to capture.'
  return job.reason || 'The screenshot could not be taken. Open the job for details.'
}

export const imageUrl = (id: number) => `/api/screenshots/${id}/image`

export const screenshotApi = {
  take: (deviceId: number) => apiPost<{ job_id: number }>(`/devices/${deviceId}/screenshot`),
  list: (deviceId: number, jobId?: number) =>
    apiGet<ScreenshotList>(`/devices/${deviceId}/screenshots`, jobId ? { job_id: jobId } : undefined),
}
