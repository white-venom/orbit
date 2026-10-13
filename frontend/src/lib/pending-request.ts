// T6: everything a waiting PC sent (Orbit Setup, or the tray's "Change details") on the Pending page, and IT's changes
// to it before approval (PATCH /devices/{id}/request, lib/setup.ts setupApi.updateRequest). The name, user,
// department, asset tag, category and consent are the device's own fields (the backend copied them from what the PC
// sent); the room it asked for and its notes come in `setup_request`.
import { absoluteTime } from './format'
import { cleanField, type PendingRequestInput } from './setup'
import type { DeviceSummary, PendingRequest } from './types'

/** The edit form's values: text as typed; room and category as select values ('' = none). */
export interface RequestForm {
  alias: string
  assigned_user: string
  department: string
  asset_tag: string
  notes: string
  room: string
  category: string
}

export function requestForm(d: DeviceSummary): RequestForm {
  return {
    alias: d.alias ?? '',
    assigned_user: d.assigned_user ?? '',
    department: d.department ?? '',
    asset_tag: d.asset_tag ?? '',
    notes: d.setup_request?.notes ?? '',
    room: d.setup_request?.room_id != null ? String(d.setup_request.room_id) : '',
    category: d.category ? String(d.category.id) : '',
  }
}

/** Only what changed (text trimmed, empty clears). A cleared room is not sent: a request keeps a room once it has one. */
export function requestChanges(d: DeviceSummary, f: RequestForm): PendingRequestInput {
  const before = requestForm(d)
  const out: PendingRequestInput = {}
  for (const k of ['alias', 'assigned_user', 'department', 'asset_tag', 'notes'] as const) {
    const v = cleanField(f[k])
    if (v !== cleanField(before[k])) out[k] = v
  }
  if (f.room && f.room !== before.room) out.room_id = Number(f.room)
  if (f.category !== before.category) out.category_id = f.category ? Number(f.category) : null
  return out
}

export function hasChanges(b: PendingRequestInput): boolean {
  return Object.keys(b).length > 0
}

/** "From Orbit Setup, 13 Oct 2026, 10:48" / "Changed on the PC, …" / "Room chosen by IT · asked …". */
export function requestSourceText(r: PendingRequest | null | undefined): string | null {
  if (!r) return null
  const when = absoluteTime(r.sent_at)
  if (r.source === 'pc') return `Changed on the PC, ${when}`
  if (r.source === 'admin') return `Room chosen by IT · asked ${when}`
  return `From Orbit Setup, ${when}`
}

/** "Head Office → Sales", the branch alone, or null. */
export function requestedPlace(r: PendingRequest | null | undefined): string | null {
  if (!r) return null
  if (r.room_name) return r.branch_name ? `${r.branch_name} → ${r.room_name}` : r.room_name
  return r.branch_name
}
