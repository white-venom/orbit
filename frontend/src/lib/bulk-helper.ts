// Admin → Install / update PC Helper (request 100): which Windows PCs with Orbit a bulk update goes to.
import { compareVersions, type AgentDevice } from '@/lib/agent-updates'

export type PickMode = 'outdated' | 'older_than' | 'picked'

const VERSION = /^\d+\.\d+\.\d+$/

/** The PCs a bulk update covers. outdated: older than the newest release; older_than: older than `version`;
 *  picked: the ids chosen by hand (only those still older than the newest; an up-to-date PC has nothing to do). */
export function bulkTargets(
  devices: AgentDevice[],
  mode: PickMode,
  latest: string | null,
  olderThan: string | null,
  picked: number[],
): AgentDevice[] {
  if (!latest) return []
  const older = (d: AgentDevice, than: string) => !!d.current_version && VERSION.test(d.current_version) && compareVersions(d.current_version, than) < 0
  const list =
    mode === 'outdated'
      ? devices.filter((d) => older(d, latest))
      : mode === 'older_than'
        ? olderThan
          ? devices.filter((d) => older(d, olderThan) && older(d, latest))
          : []
        : devices.filter((d) => picked.includes(d.device_id) && older(d, latest))
  return list.slice().sort((a, b) => a.hostname.localeCompare(b.hostname))
}

/** Different versions the PCs run now, newest first (for "older than"). */
export function runningVersions(devices: AgentDevice[]): string[] {
  const set = new Set(devices.map((d) => d.current_version).filter((v): v is string => !!v && VERSION.test(v)))
  return [...set].sort((a, b) => compareVersions(b, a))
}

/** More PCs than this at once asks for a tick: try a few first (request 118). */
export const MANY_PCS = 10

/** Progress of a bulk update: counts by what each PC is doing now. */
export function progressCounts(devices: Pick<AgentDevice, 'state'>[]): { updated: number; working: number; failed: number; waiting: number } {
  let updated = 0
  let working = 0
  let failed = 0
  let waiting = 0
  for (const d of devices) {
    if (d.state === 'updated') updated++
    else if (d.state === 'updating') working++
    else if (d.state === 'failed' || d.state === 'rejected' || d.state === 'identity_mismatch') failed++
    else waiting++
  }
  return { updated, working, failed, waiting }
}
