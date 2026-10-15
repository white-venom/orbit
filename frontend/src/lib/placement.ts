// PC placement: is every PC in its assigned room, and used only for its role (app/placement.py,
// routers/placement.py). Types, API calls, hooks and the small display rules.
import { useQuery } from '@tanstack/react-query'
import { apiDelete, apiGet, apiPatch, apiPost } from './api'
import type { StatusKind, StatusView } from './status'
import type { Ts } from './types'

export type PlacementStatus = 'ok' | 'possible_move' | 'moved' | 'role_misuse' | 'unknown'
export type PlacementFilter = 'attention' | PlacementStatus | 'snoozed' | 'all'
export type RoomKind = 'office' | 'trading' | 'server' | 'other'

export interface PlacementCounts {
  ok: number
  possible_move: number
  moved: number
  role_misuse: number
  unknown: number
  snoozed: number
}

export interface PlacementSummary {
  counts: PlacementCounts
  total: number
  last_checked_at: Ts | null
  rooms_with_ranges: number
  trading_rooms: number
  server_rooms: number
  as_of: Ts
}

export interface PlacementRow {
  device_id: number
  hostname: string
  user_name?: string | null
  alias: string | null
  type: string
  status: PlacementStatus
  snoozed: boolean
  keep_in_room?: boolean // request 102: placed by hand
  assigned_room_id: number | null
  assigned_room: string | null
  seen_room_id: number | null
  seen_room: string | null
  confidence: number
  since: Ts | null
  last_checked_at: Ts | null
  headline: string
}

export interface PlacementEvidence {
  signal: string
  room_id: number | null
  room: string | null
  weight: number
  against: boolean
  text: string
}

export interface PlacementHistoryItem {
  id: number
  at: Ts
  kind: string
  from_room: string | null
  to_room: string | null
  by_user: string
  note: string | null
}

export interface PlacementDetail extends PlacementRow {
  room_status: PlacementStatus
  role_text: string | null
  evidence: PlacementEvidence[]
  role: PlacementEvidence[]
  role_check_active: boolean
  mismatch_streak: number
  baseline_at: Ts | null
  snooze_until: Ts | null
  snooze_reason: string | null
  snoozed_by: string | null
  move_back_requested_at: Ts | null
  move_back_requested_by: string | null
  history: PlacementHistoryItem[]
  keep_in_room_by?: string | null
  keep_in_room_at?: Ts | null
  can_manage: boolean
}

/** The light read for the chip on the device page (no evidence or history). */
export interface PlacementChipData {
  device_id: number
  status: PlacementStatus
  snoozed: boolean
  keep_in_room?: boolean
  last_checked_at: Ts | null
  headline: string
}

export interface RoomIpRange {
  id: number
  room_id: number
  start_ip: string
  end_ip: string
  label: string
  size: number
  created_by: string
  created_at: Ts
}

/** Request 101: placement by room IP ranges on or off (super admins change it). */
export interface PlacementSettings {
  use_ip_ranges: boolean
}

export const placementApi = {
  summary: () => apiGet<PlacementSummary>('/placement/summary'),
  list: (status: PlacementFilter) => apiGet<{ items: PlacementRow[]; total: number; as_of: Ts }>('/placement/devices', { status }),
  device: (id: number) => apiGet<PlacementDetail>(`/devices/${id}/placement`),
  chip: (id: number) => apiGet<PlacementChipData>(`/devices/${id}/placement/chip`),
  evaluateAll: () => apiPost<PlacementSummary>('/placement/evaluate'),
  evaluate: (id: number) => apiPost<PlacementDetail>(`/devices/${id}/placement/evaluate`),
  moveBack: (id: number, note?: string) => apiPost<PlacementDetail>(`/devices/${id}/placement/move-back`, { note: note || null }),
  changeRoom: (id: number, roomId: number, note?: string) =>
    apiPost<PlacementDetail>(`/devices/${id}/placement/change-room`, { room_id: roomId, note: note || null }),
  snooze: (id: number, hours: number, reason: string) =>
    apiPost<PlacementDetail>(`/devices/${id}/placement/snooze`, { hours, reason }),
  rebaseline: (id: number, note?: string) => apiPost<PlacementDetail>(`/devices/${id}/placement/rebaseline`, { note: note || null }),
  keepInRoom: (id: number, on: boolean) => apiPost<PlacementDetail>(`/devices/${id}/placement/keep-in-room`, { on }),
  settings: () => apiGet<PlacementSettings>('/placement/settings'),
  updateSettings: (b: { use_ip_ranges: boolean }) => apiPatch<PlacementSettings>('/placement/settings', b),
  ranges: (roomId: number) => apiGet<{ items: RoomIpRange[] }>(`/rooms/${roomId}/ip-ranges`),
  addRange: (roomId: number, b: { start_ip: string; end_ip?: string | null; label?: string }) =>
    apiPost<RoomIpRange>(`/rooms/${roomId}/ip-ranges`, b),
  deleteRange: (roomId: number, rangeId: number) => apiDelete<void>(`/rooms/${roomId}/ip-ranges/${rangeId}`),
}

export const usePlacementSummary = (enabled = true) =>
  useQuery({ queryKey: ['placement', 'summary'], queryFn: placementApi.summary, enabled, refetchInterval: 60_000 })

export const usePlacementList = (status: PlacementFilter, enabled = true) =>
  useQuery({ queryKey: ['placement', 'list', status], queryFn: () => placementApi.list(status), enabled, refetchInterval: 60_000 })

export const useDevicePlacement = (id: number, enabled = true) =>
  useQuery({ queryKey: ['placement', 'device', id], queryFn: () => placementApi.device(id), enabled })

/** The device-page chip: a light read; the full detail loads only when the dialog opens. */
export const useDevicePlacementChip = (id: number, enabled = true) =>
  useQuery({ queryKey: ['placement', 'chip', id], queryFn: () => placementApi.chip(id), enabled })

export const usePlacementSettings = (enabled = true) =>
  useQuery({ queryKey: ['placement', 'settings'], queryFn: placementApi.settings, enabled })

export const useRoomRanges = (roomId: number, enabled = true) =>
  useQuery({ queryKey: ['placement', 'ranges', roomId], queryFn: () => placementApi.ranges(roomId), enabled })

/** The chip / badge for a PC's placement. A snoozed PC says so, whatever it found. */
export function placementView(status: PlacementStatus, snoozed = false): StatusView {
  if (snoozed) return { kind: 'info', label: 'Allowed for a while' }
  switch (status) {
    case 'ok':
      return { kind: 'ok', label: 'In place' }
    case 'possible_move':
      return { kind: 'warn', label: 'Possibly moved' }
    case 'moved':
      return { kind: 'crit', label: 'Wrong room' }
    case 'role_misuse':
      return { kind: 'crit', label: 'Wrong role' }
    default:
      return { kind: 'unknown', label: 'Not checked' }
  }
}

/** The filter chips on the Placement page, in order. */
export const PLACEMENT_CHIPS: { filter: PlacementFilter; label: string; kind: StatusKind; count: (c: PlacementCounts) => number }[] = [
  { filter: 'ok', label: 'In place', kind: 'ok', count: (c) => c.ok },
  { filter: 'possible_move', label: 'Possibly moved', kind: 'warn', count: (c) => c.possible_move },
  { filter: 'moved', label: 'Wrong room', kind: 'crit', count: (c) => c.moved },
  { filter: 'role_misuse', label: 'Wrong role', kind: 'crit', count: (c) => c.role_misuse },
  { filter: 'snoozed', label: 'Allowed for a while', kind: 'info', count: (c) => c.snoozed },
]

export const ROOM_KINDS: { value: RoomKind; label: string; help: string }[] = [
  { value: 'office', label: 'Office', help: 'Normal desks' },
  { value: 'trading', label: 'Trading', help: 'Trading desks: trading apps and the trading network belong here' },
  { value: 'server', label: 'Server room', help: 'Racks and servers: never used as a trading desk' },
  { value: 'other', label: 'Other', help: 'Store room, meeting room…' },
]

export function roomKindLabel(kind: RoomKind | undefined | null): string {
  return ROOM_KINDS.find((k) => k.value === kind)?.label ?? 'Office'
}

/** "Office room", "Server room": the kind label with "room" once. */
export function roomKindPhrase(kind: RoomKind | undefined | null): string {
  const label = roomKindLabel(kind)
  return /room$/i.test(label) ? label : `${label} room`
}

const HISTORY_LABEL: Record<string, string> = {
  detected: 'Seen in another room',
  resolved: 'Back to normal',
  move_back_requested: 'Asked to move it back',
  room_changed: 'Room changed',
  snoozed: 'Allowed for a while',
  rebaselined: 'New position accepted',
  role_misuse: 'Used in the wrong role',
  keep_in_room: 'Kept in this room by hand',
  keep_in_room_off: 'No longer kept in this room by hand',
}

export function historyLabel(kind: string): string {
  return HISTORY_LABEL[kind] ?? kind
}

/** Snooze lengths offered in "Allow for a while". */
export const SNOOZE_CHOICES: { hours: number; label: string }[] = [
  { hours: 4, label: '4 hours' },
  { hours: 24, label: '1 day' },
  { hours: 72, label: '3 days' },
  { hours: 168, label: '1 week' },
  { hours: 720, label: '30 days' },
]

const IPV4 = /^(25[0-5]|2[0-4]\d|1?\d?\d)(\.(25[0-5]|2[0-4]\d|1?\d?\d)){3}$/

/**
 * What the admin typed for a room's IP range: "192.168.5.10-192.168.5.40", "192.168.5.10 to 192.168.5.40",
 * "192.168.5.0/26" or one address. Returns the API body, or an error in plain words.
 */
export function parseRangeInput(text: string): { start_ip: string; end_ip: string | null } | { error: string } {
  const t = text.trim()
  if (!t) return { error: 'Type a range, a network or one address' }
  if (t.includes('/')) {
    const [ip, bits] = t.split('/')
    const n = Number(bits)
    if (!IPV4.test(ip.trim()) || !Number.isInteger(n) || n < 16 || n > 32)
      return { error: 'A network looks like 192.168.5.0/26 (from /16 to /32)' }
    return { start_ip: `${ip.trim()}/${n}`, end_ip: null }
  }
  const parts = t.split(/\s*(?:-|–|to)\s*/i).filter(Boolean)
  if (parts.length > 2 || !parts.every((p) => IPV4.test(p))) return { error: 'Use IPv4 addresses like 192.168.5.10-192.168.5.40' }
  return { start_ip: parts[0], end_ip: parts[1] ?? null }
}

/** "192.168.5.10 – 192.168.5.40 (31)" or "192.168.5.7" for a range of one address. */
export function rangeText(r: Pick<RoomIpRange, 'start_ip' | 'end_ip' | 'size'>): string {
  return r.start_ip === r.end_ip ? r.start_ip : `${r.start_ip} – ${r.end_ip} (${r.size})`
}

/** The evidence split for the dialog: what says "moved" first, then what says "in place". */
export function splitEvidence(items: PlacementEvidence[]): { against: PlacementEvidence[]; support: PlacementEvidence[] } {
  return {
    against: items.filter((e) => e.against).sort((a, b) => b.weight - a.weight),
    support: items.filter((e) => !e.against).sort((a, b) => b.weight - a.weight),
  }
}

/** The setup hint on the Placement page: what Orbit still needs to tell rooms apart. */
export function setupHints(s: Pick<PlacementSummary, 'rooms_with_ranges' | 'trading_rooms' | 'server_rooms'>): string[] {
  const out: string[] = []
  if (s.rooms_with_ranges === 0) out.push('Add IP ranges to rooms (Locations → room → IP ranges), so each address points to a room.')
  if (s.trading_rooms === 0 && s.server_rooms === 0)
    out.push('Mark trading rooms and server rooms (Locations → Edit room → Kind) to turn on the wrong-role check.')
  return out
}
