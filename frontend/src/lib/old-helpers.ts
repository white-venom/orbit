// "Old PC Helper" on the Devices page (request 167; backend GET /agent-updates/old-helpers): which PCs run an older PC Helper
// than the one new installs get, and the "Update all" run. Per PC the update is the same call as the device page's
// "Update to latest" (lib/update-to-latest.ts), so every rule (warning, step-up, holds) stays on the server.
// Windows only: the Linux agent has its own releases and no update-to-latest action yet.
import { ApiError, apiGet } from './api'
import { isStepUpCancelled } from './step-up'
import { updateToLatestApi } from './update-to-latest'
import type { Permission } from './types'

export interface OldHelperRow {
  device_id: number
  hostname: string
  user_name: string | null
  current_version: string | null
  online: boolean
  can_update: boolean
  update_status: 'started' | 'updated' | 'failed' | 'rejected' | null
  update_error: string | null
}

export interface OldHelpers {
  target_version: string | null
  items: OldHelperRow[]
}

export const oldHelpersApi = { list: () => apiGet<OldHelpers>('/agent-updates/old-helpers') }

/** Same rights as the device page button: devices.manage and remote.control. */
export function canSeeOldHelpers(can: (p: Permission) => boolean): boolean {
  return can('devices.manage') && can('remote.control')
}

/** -1 / 0 / 1 like a <=> b, numerically per part ("0.10.0" is newer than "0.9.9"). */
export function compareVersions(a: string, b: string): number {
  const pa = a.split('.').map((n) => Number.parseInt(n, 10) || 0)
  const pb = b.split('.').map((n) => Number.parseInt(n, 10) || 0)
  for (let i = 0; i < Math.max(pa.length, pb.length); i++) {
    const d = (pa[i] ?? 0) - (pb[i] ?? 0)
    if (d !== 0) return d < 0 ? -1 : 1
  }
  return 0
}

/** The PCs "Update all" starts now: online and controllable. The others update when switched on (the PC's updater). */
export function updatable(rows: OldHelperRow[]): OldHelperRow[] {
  return rows.filter((r) => r.online && r.can_update)
}

/** The last update result as one short line, or null when there is nothing to say. */
export function lastResult(r: Pick<OldHelperRow, 'update_status' | 'update_error'>): string | null {
  if (r.update_status === 'failed' || r.update_status === 'rejected') {
    return r.update_error ? `Failed: ${r.update_error}` : 'Failed'
  }
  if (r.update_status === 'started') return 'Started'
  if (r.update_status === 'updated') return 'Updated'
  return null
}

export type BulkState =
  | { kind: 'waiting' }
  | { kind: 'working' }
  | { kind: 'started'; message: string }
  | { kind: 'refused'; message: string }
  | { kind: 'failed'; message: string }
  | { kind: 'skipped'; message: string }

/**
 * Updates the given PCs one after another (never in parallel). `report` is called on every change. A PC that is on hold
 * is skipped (a hold is a decision made for that PC: it needs the single-PC dialog). A refusal (4xx) is shown for that
 * PC and the run goes on; "Confirm it's you" cancelled or an auth error stops the run, and the PCs after it get no
 * state (the caller shows them as not started).
 */
export async function runUpdateAll(
  ids: number[],
  report: (id: number, s: BulkState) => void,
  shouldStop: () => boolean = () => false,
): Promise<{ completed: boolean; stopReason: string | null }> {
  for (const id of ids) {
    if (shouldStop()) return { completed: false, stopReason: 'Stopped.' }
    report(id, { kind: 'working' })
    try {
      const plan = await updateToLatestApi.plan(id)
      if (!plan.outdated) {
        report(id, { kind: 'skipped', message: 'Already up to date' })
        continue
      }
      if (!plan.can_update) {
        report(id, { kind: 'refused', message: plan.blocker ?? 'Cannot be updated now' })
        continue
      }
      if (plan.held) {
        report(id, { kind: 'skipped', message: `On hold: ${plan.held.replace(/^held:\s*/i, '')}. Update it from its row.` })
        continue
      }
      // A bulk run never updates a trading PC while the market is open (the single-PC dialog can, after its warning).
      // Its own updater brings it up to date after the close.
      if (plan.market_hours) {
        report(id, { kind: 'skipped', message: 'Trading PC, market open: it updates after the close' })
        continue
      }
      const r = await updateToLatestApi.run(id, false)
      report(id, { kind: 'started', message: r.message })
    } catch (e) {
      if (isStepUpCancelled(e)) return { completed: false, stopReason: 'Stopped: you closed the "Confirm it\'s you" window.' }
      if (e instanceof ApiError && (e.status === 401 || e.status === 403)) {
        return { completed: false, stopReason: `Stopped: ${e.message}` }
      }
      const message = e instanceof Error ? e.message : 'Could not start the update'
      report(id, e instanceof ApiError && e.status < 500 ? { kind: 'refused', message } : { kind: 'failed', message })
    }
  }
  return { completed: true, stopReason: null }
}
