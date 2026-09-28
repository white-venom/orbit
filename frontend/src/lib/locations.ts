// Helpers for the Locations page (branches, rooms and which device is where).
import type { Branch, ImportAction, ImportRow, Room, Scope, Skipped } from './types'
import type { StatusView } from './status'

/** Same rule as the backend: `BR1-R2-PC05` → branch code BR1, room code R2. */
export const NAMING_RE = /^([A-Z0-9]+)-([A-Z0-9]+)-/i
export const CODE_RE = /^[A-Za-z0-9]{1,20}$/

export function namingMatch(hostname: string): { branch: string; room: string } | null {
  const m = NAMING_RE.exec(hostname.trim())
  return m ? { branch: m[1].toUpperCase(), room: m[2].toUpperCase() } : null
}

/** Branch add / rename / delete needs the "all branches" scope; room changes need the whole branch. */
export function canEditBranches(scope: Scope | undefined): boolean {
  return !!scope?.all
}

export function ownsBranch(scope: Scope | undefined, branchId: number): boolean {
  return !!scope && (scope.all || scope.branch_ids.includes(branchId))
}

export function findRoom(branches: Branch[], roomId: number | null | undefined): { branch: Branch; room: Room } | null {
  if (roomId == null) return null
  for (const branch of branches) {
    const room = branch.rooms.find((r) => r.id === roomId)
    if (room) return { branch, room }
  }
  return null
}

export function roomLabel(branches: Branch[], roomId: number | null | undefined): string {
  const f = findRoom(branches, roomId)
  return f ? `${f.branch.name} → ${f.room.name}` : 'No room'
}

export function plural(n: number, one: string, many = `${one}s`): string {
  return `${n} ${n === 1 ? one : many}`
}

/** Plain-English text for the bulk-update skip codes (docs/api-contract.md). */
export const BULK_SKIP_REASON: Record<string, string> = {
  not_found: 'no longer exists or is outside your access',
  not_approved: 'still waiting for approval',
  no_change: 'already there',
}

/** Plain-English text for the place-by-name "unmatched" codes. */
export const PLACE_REASON: Record<string, string> = {
  no_pattern: "Name doesn't follow the BR1-R2-PC05 pattern",
  unknown_branch: 'No branch with this code',
  unknown_room: 'The branch has no room with this code',
  not_found: 'No longer exists',
}

/** "10 moved; 2 skipped: PC01 (already there), PC02 (…)" */
export function bulkResultText(verb: string, updated: number, skipped: Skipped[], names: Map<number, string>): string {
  const head = `${plural(updated, 'device')} ${verb}`
  if (skipped.length === 0) return head
  const why = skipped
    .slice(0, 2)
    .map((s) => `${names.get(s.id) ?? `#${s.id}`} (${BULK_SKIP_REASON[s.reason] ?? 'could not be changed'})`)
    .join(', ')
  const more = skipped.length > 2 ? ` and ${skipped.length - 2} more` : ''
  return `${head}; ${skipped.length} skipped: ${why}${more}`
}

export function importCounts(rows: ImportRow[]): Record<ImportAction, number> {
  const out: Record<ImportAction, number> = { move: 0, update: 0, no_change: 0, error: 0 }
  for (const r of rows) out[r.action] += 1
  return out
}

export const importStatus: Record<ImportAction, StatusView> = {
  move: { kind: 'info', label: 'Will move' },
  update: { kind: 'info', label: 'Will update' },
  no_change: { kind: 'unknown', label: 'No change' },
  error: { kind: 'crit', label: 'Error' },
}
