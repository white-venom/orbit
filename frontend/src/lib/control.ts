// Phase 2 control: shared constants (each feature keeps its own API calls and types in its own lib file:
// lib/jobs.ts, lib/remote.ts, lib/power.ts, lib/scripts.ts, lib/software.ts, lib/screenshots.ts).
import type { Permission } from './types'

/** Rights that open the Jobs page (every control action becomes a job there). */
export const JOB_PERMS: Permission[] = [
  'power.control',
  'scripts.run',
  'software.install',
  'remote.screenshot',
  'messages.send',
  'updates.install',
  'restrictions.assign', // "Apply now" restriction jobs
]

/** Rights that open Control → Restrictions (Phase 3). */
export const RESTRICTION_PERMS: Permission[] = ['restrictions.view', 'restrictions.assign', 'restrictions.unlock']
