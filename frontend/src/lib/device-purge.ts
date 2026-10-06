// "Delete for good": only a super admin, only a retired device, and the hostname must be typed exactly.

export interface PurgeResult {
  hostname: string
  /** Rows deleted (or cleared) per table. */
  deleted: Record<string, number>
  /** Reminder that the Zabbix host is not touched. */
  zabbix_note: string
}

export function canPurge(d: { state: string }, isSuperAdmin: boolean): boolean {
  return isSuperAdmin && d.state === 'retired'
}

/** The hostname has to match exactly (no trimming of case), like the server checks it. */
export function purgeConfirmed(typed: string, hostname: string): boolean {
  return typed.trim() === hostname
}

/** "12 rows removed" for the success message. The device row itself is not counted. */
export function purgedRowCount(r: Pick<PurgeResult, 'deleted'>): number {
  return Object.entries(r.deleted)
    .filter(([k]) => k !== 'devices' && !k.endsWith('(cleared)') && !k.endsWith('(cleaned)'))
    .reduce((sum, [, n]) => sum + n, 0)
}
