// Which PC Helper (agent) version first sends the data behind a device-page section, so an empty section can say
// "needs PC Helper X.Y or newer" instead of "Not reported yet". Only versions confirmed in docs/zabbix-items.md,
// agent/README.md or the UI's own "needs agent" texts are listed.
import { compareVersions } from './agent-updates'

export type HelperFeature = 'windows_activation' | 'disk_health' | 'pc_hardware' | 'security_status' | 'activity' | 'events' | 'restrictions' | 'usb_events'

export const HELPER_FEATURES: Record<HelperFeature, { label: string; since: string }> = {
  windows_activation: { label: 'Windows activation', since: '0.2.1' },
  disk_health: { label: 'Disk health', since: '0.2.3' },
  pc_hardware: { label: 'Monitors, keyboard and mouse, printers and connection type', since: '0.2.4' },
  security_status: { label: 'Disk encryption, local admins, screen lock and Windows Firewall', since: '0.2.4' },
  activity: { label: 'Work hours and app usage', since: '0.2.4' },
  events: { label: 'Crashes and blue screens', since: '0.2.4' },
  restrictions: { label: 'Restrictions', since: '0.3.0' },
  usb_events: { label: 'USB events', since: '0.3.1' },
}

const SEMVER = /^\d+\.\d+\.\d+$/

/** The feature's first version when this PC Helper is older than it. An unknown version never says "too old". */
export function helperTooOld(feature: HelperFeature, version: string | null | undefined): string | null {
  const v = (version ?? '').trim()
  const since = HELPER_FEATURES[feature].since
  return SEMVER.test(v) && compareVersions(v, since) < 0 ? since : null
}

/** The first feature in the list this version cannot send; the newest requirement wins so one update fixes all. */
export function firstUnmetFeature(features: HelperFeature[], version: string | null | undefined): HelperFeature | null {
  const unmet = features.filter((f) => helperTooOld(f, version))
  if (unmet.length === 0) return null
  return unmet.reduce((a, b) => (compareVersions(HELPER_FEATURES[a].since, HELPER_FEATURES[b].since) >= 0 ? a : b))
}

/** Whether to offer the Update button: a super admin, and the newest Windows release is newer than what the PC runs. */
export function canOfferHelperUpdate(isSuperAdmin: boolean, current: string, latest: string | null | undefined): boolean {
  return isSuperAdmin && !!latest && compareVersions(current, latest) < 0
}

/** "Needs PC Helper 0.2.4 or newer — this PC runs 0.2.2" ("X.Y" shown as the full version). */
export function helperNeededText(feature: HelperFeature, version: string): string {
  return `Needs PC Helper ${HELPER_FEATURES[feature].since} or newer — this PC runs ${version}`
}
