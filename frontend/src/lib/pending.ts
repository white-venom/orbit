// Pending page helpers: the search box and the per-row "Approve" for PCs that asked for a room in Orbit Setup.
import { deviceTypeLabel } from './status'
import type { DeviceSummary } from './types'
import { KIND_LABEL } from './unknown-devices'

/** Everything the Pending search looks in: names, IP, serial, Windows, users, details from Orbit Setup, the room
 * the PC asked for, the type and (unknown devices) what it looks like and its branch. */
export function pendingSearchText(d: DeviceSummary): string {
  return [
    d.hostname,
    d.alias,
    d.primary_ip,
    d.serial,
    d.os_name,
    d.logged_in_user,
    d.assigned_user,
    d.department,
    d.asset_tag,
    d.placement_note,
    d.branch_name,
    d.room_name,
    deviceTypeLabel[d.type],
    d.guessed_kind ? (KIND_LABEL[d.guessed_kind] ?? d.guessed_kind) : null,
    // The newest request: the install code's name and the versions that sent it.
    d.request_code,
    d.request_agent_version,
    d.request_setup_version ? `Setup ${d.request_setup_version}` : null,
    // What the PC sent (T6): its notes and the room it asked for; the category it has.
    d.setup_request?.notes,
    d.setup_request?.branch_name,
    d.setup_request?.room_name,
    d.category?.name,
  ]
    .filter(Boolean)
    .join(' ')
    .toLowerCase()
}

/** True when every word typed is found somewhere in the device ("lab 10.0", "pankaj accounts"). */
export function matchesPending(d: DeviceSummary, query: string): boolean {
  const words = query.toLowerCase().split(/\s+/).filter(Boolean)
  if (!words.length) return true
  const text = pendingSearchText(d)
  return words.every((w) => text.includes(w))
}

/** "Head office → Lab (test PCs)" from "Requested in Orbit Setup: Head office → Lab (test PCs)"; null otherwise. */
export function requestedRoomText(d: Pick<DeviceSummary, 'placement_note'>): string | null {
  const m = /^(?:Requested in Orbit Setup|Chosen on the PC|Chosen by IT):\s*(.+)$/.exec(d.placement_note ?? '')
  return m ? m[1].trim() : null
}

/** The branch of the room a PC asked for ("Head office" from "Head office → Lab"); null when it asked for none. */
export function requestedBranchText(d: Pick<DeviceSummary, 'placement_note' | 'setup_request'>): string | null {
  if (d.setup_request?.branch_name) return d.setup_request.branch_name
  const where = requestedRoomText(d)
  return where ? (where.split(' → ')[0]?.trim() || null) : null
}
