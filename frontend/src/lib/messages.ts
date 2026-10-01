// Message to PCs (Phase 2b): a pop-up on every signed-in session of the chosen PCs (msg.exe on the PC). A message is
// a control job of kind "message" (lib/jobs.ts); the recent messages are those jobs. Types mirror
// docs/api-contract.md "Message to PCs".
import { apiPost } from './api'
import { listJobs, type Job } from './jobs'

export const MAX_TEXT = 500
export const MIN_MINUTES = 1
export const MAX_MINUTES = 60
export const DEFAULT_MINUTES = 5
export const MINUTE_CHOICES = [1, 2, 5, 10, 15, 30, 60]

export type TargetMode = 'devices' | 'branches' | 'rooms'

export interface MessageInput {
  device_ids: number[]
  branch_ids: number[]
  room_ids: number[]
  text: string
  minutes: number
}

export const sendMessage = (b: MessageInput) => apiPost<Job>('/messages', b)
export const recentMessages = () => listJobs({ kind: 'message', limit: 20 })

/**
 * The message as the PC shows it (the backend's normalize_text): one line, double quotes become single quotes,
 * no control characters, no trailing backslash. msg.exe's command line can't carry line breaks or double quotes.
 */
export function normalizeMessage(text: string): string {
  return (text ?? '')
    .replace(/[\r\n\t\v\f\u2028\u2029]+/g, ' ')
    .replace(/[\u0000-\u001f\u007f]/g, '') // eslint-disable-line no-control-regex
    .replace(/"/g, "'")
    .replace(/ {2,}/g, ' ')
    .trim()
    .replace(/\\+$/, '')
    .trimEnd()
}

/**
 * The pop-up's first words: who in IT sent it (the backend's shown_text). Windows titles every such box "Message from
 * SYSTEM", which anyone could imitate, so the text names the sender.
 */
export function senderLine(user: { full_name?: string | null; username: string } | null | undefined): string {
  const who = normalizeMessage((user?.full_name ?? '').trim() || user?.username || '').slice(0, 60).trim() || 'IT'
  return `Orbit message from ${who}:`
}

/** Why the message can't be sent yet, or null. */
export function messageError(text: string, minutes: number): string | null {
  const t = normalizeMessage(text)
  if (!t) return 'Write a message'
  if (t.length > MAX_TEXT) return `At most ${MAX_TEXT} characters (now ${t.length})`
  if (!Number.isInteger(minutes) || minutes < MIN_MINUTES || minutes > MAX_MINUTES)
    return `Show it for ${MIN_MINUTES} to ${MAX_MINUTES} minutes`
  return null
}

/** The target in words for the send button and the summary line. */
export function targetText(mode: TargetMode, count: number): string {
  if (count === 0) return mode === 'devices' ? 'No PCs picked' : mode === 'branches' ? 'No branches picked' : 'No rooms picked'
  const noun =
    mode === 'devices' ? (count === 1 ? 'PC' : 'PCs') : mode === 'branches' ? (count === 1 ? 'branch' : 'branches') : count === 1 ? 'room' : 'rooms'
  return `${count} ${noun}`
}

/** "Shown for 5 minutes, or until the user clicks OK." */
export function durationText(minutes: number): string {
  return `Shown for ${minutes} ${minutes === 1 ? 'minute' : 'minutes'}, or until the user clicks OK.`
}

/** The text of a message job (its params), for the recent list. */
export function jobText(j: Pick<Job, 'params'>): string {
  return typeof j.params.text === 'string' ? j.params.text : ''
}
