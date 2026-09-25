// "RDP server serves a branch": helpers shared by the device page, Locations, RDP and Pending pages.
import type { Branch, DeviceSummary, Scope, ServesRuleMove } from './types'

export const SERVING_TYPES = ['rdp_server', 'server'] as const

export function canServeBranch(d: Pick<DeviceSummary, 'type'>): boolean {
  return (SERVING_TYPES as readonly string[]).includes(d.type)
}

/** "Branch 1" or "Branch 1 → Billing (default room)". */
export function servesLabel(d: Pick<DeviceSummary, 'serves_branch_name' | 'serves_room_name'>): string | null {
  if (!d.serves_branch_name) return null
  return d.serves_room_name ? `${d.serves_branch_name} → ${d.serves_room_name}` : d.serves_branch_name
}

/** Servers that serve `branchId`, by hostname. */
export function serversOfBranch<T extends DeviceSummary>(servers: T[], branchId: number): T[] {
  return servers.filter((s) => s.serves_branch_id === branchId).sort((a, b) => a.hostname.localeCompare(b.hostname))
}

/**
 * RDP page filter "Servers of branch…": '' = all servers, 'none' = servers that serve no branch,
 * otherwise a branch id.
 */
export function matchesServesFilter(s: Pick<DeviceSummary, 'serves_branch_id'>, filter: string): boolean {
  if (!filter) return true
  if (filter === 'none') return s.serves_branch_id == null
  return s.serves_branch_id === Number(filter)
}

/** Branches this user may pick for a server: changing it needs the whole branch in scope. */
export function pickableBranches(branches: Branch[], scope: Scope | undefined): Branch[] {
  if (!scope) return []
  return scope.all ? branches : branches.filter((b) => scope.branch_ids.includes(b.id))
}

export function onlyMultiBranch<T extends Pick<DeviceSummary, 'rdp_multi_branch'>>(items: T[], on: boolean): T[] {
  return on ? items.filter((d) => d.rdp_multi_branch) : items
}

export const RULE_LABEL: Record<ServesRuleMove['rule'], string> = {
  naming: 'Naming rule',
  server: 'Server default room',
  general: 'Branch "General" room',
}
