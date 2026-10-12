// Settings → "Data kept" (super admins): how many days each kind of history is kept before the nightly clean-up
// deletes it (backend app/retention.py). API calls, types and the small rules the card uses.
import { apiGet, apiPatch } from './api'
import type { Ts } from './types'

export interface RetentionKind {
  /** logons | events | audit | rdp_sessions | jobs | device_events | pc_activity | restrictions | clipboard */
  key: string
  label: string
  /** One line: what this kind is. */
  help: string
  days: number
  default_days: number
  min_days: number
  max_days: number
}

export interface RetentionSettings {
  kinds: RetentionKind[]
  /** Kept by their own rule (not changed here), e.g. screenshots. */
  fixed: { label: string; days: number }[]
  /** "01:30": the clean-up starts every night at about this time (IST). */
  run_at: string
  last_run: { at: Ts; seconds: number; removed: number; more: boolean } | null
}

export const retentionApi = {
  get: () => apiGet<RetentionSettings>('/settings/retention'),
  /** Only the kinds to change. Needs "Confirm it's you" (asked by lib/api.ts). */
  update: (days: Record<string, number>) => apiPatch<RetentionSettings>('/settings/retention', { days }),
}

/** The error under a field, or null when the text is a whole number of days within the kind's limits. */
export function daysError(text: string, kind: Pick<RetentionKind, 'min_days' | 'max_days'>): string | null {
  const t = text.trim()
  const n = Number(t)
  if (!/^\d+$/.test(t) || n < kind.min_days || n > kind.max_days) return `A whole number from ${kind.min_days} to ${kind.max_days}`
  return null
}

/** The kinds whose value differs from the saved one (only those are sent); null while any value is not valid. */
export function changedDays(kinds: RetentionKind[], values: Record<string, string>): Record<string, number> | null {
  const out: Record<string, number> = {}
  for (const k of kinds) {
    const text = values[k.key] ?? String(k.days)
    if (daysError(text, k)) return null
    const n = Number(text.trim())
    if (n !== k.days) out[k.key] = n
  }
  return out
}

/** A number of days in words: "1 year", "about 13 months", "about 2.5 years". */
export function daysInWords(days: number): string {
  if (!Number.isFinite(days) || days <= 0) return ''
  if (days % 365 === 0) return days === 365 ? '1 year' : `${days / 365} years`
  if (days < 730) {
    const months = Math.max(1, Math.round(days / 30.44))
    return `about ${months} ${months === 1 ? 'month' : 'months'}`
  }
  return `about ${(Math.round((days / 365) * 2) / 2).toString()} years`
}
