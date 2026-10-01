// Staff page helpers: what an edit really changes, and whether it needs "confirm it's you".
import type { Permission, Role, Scope, User } from './types'

export interface StaffForm {
  full_name: string
  designation: string
  role: Role
  permissions: Permission[]
  scope: Scope
  is_active: boolean
}

export type StaffPatch = Partial<StaffForm>

const sortedNums = (xs: number[]) => [...new Set(xs)].sort((a, b) => a - b)
const sameList = <T>(a: T[], b: T[]) => a.length === b.length && a.every((x, i) => x === b[i])

function sameScope(a: Scope, b: Scope): boolean {
  return a.all === b.all && sameList(sortedNums(a.branch_ids), sortedNums(b.branch_ids)) && sameList(sortedNums(a.room_ids), sortedNums(b.room_ids))
}

/**
 * Only the fields that change. Rights and access matter for staff only: for a super admin (who has every right and
 * every branch) they are not sent, so saving a super admin's name never touches them.
 */
export function staffChanges(user: User, form: StaffForm): StaffPatch {
  const out: StaffPatch = {}
  if (form.full_name !== user.full_name) out.full_name = form.full_name
  if (form.designation !== user.designation) out.designation = form.designation
  if (form.role !== user.role) out.role = form.role
  if (form.is_active !== user.is_active) out.is_active = form.is_active
  if (form.role === 'staff') {
    const before = [...user.permissions].sort()
    const after = [...new Set(form.permissions)].sort()
    // A demoted super admin's "rights" were all of them (effective); send the chosen ones explicitly.
    if (user.role !== 'staff' || !sameList(before, after)) out.permissions = after
    if (user.role !== 'staff' || !sameScope(user.scope, form.scope)) out.scope = form.scope
  }
  return out
}

/** Changing another super admin (or making someone one) asks for your password first (security review D2). */
export function needsConfirmation(user: User | null, meId: number | undefined, role: Role): boolean {
  if (user === null) return role === 'super_admin'
  if (user.id === meId) return false
  return user.role === 'super_admin' || role === 'super_admin'
}

/** The last phase whose features are built. Rights of later phases can be given but do nothing yet. */
export const BUILT_PHASE = 2

/** The note under a right in the staff dialogs: only for rights of phases not built yet. */
export function rightPhaseNote(phase: number): string | undefined {
  return phase > BUILT_PHASE ? `Available from phase ${phase}` : undefined
}

/** Rights grouped as the catalog lists them ("Devices", "Remote", "Scripts and software" …), in catalog order. */
export function groupRights<T extends { group: string }>(perms: T[]): [string, T[]][] {
  const m = new Map<string, T[]>()
  for (const p of perms) m.set(p.group, [...(m.get(p.group) ?? []), p])
  return [...m.entries()]
}
