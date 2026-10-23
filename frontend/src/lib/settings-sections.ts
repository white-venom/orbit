// Settings page: a list of headings, each opening its section. Which sections are open lives in the URL
// (/settings?open=uninstall or ?open=password,2fa) so links from other pages can open the right one; without it the
// last choice of this browser is used. The one-line state shown beside each heading is worked out here too.

export type SettingsSectionId = 'account' | 'theme' | 'password' | '2fa' | 'signin' | 'remote' | 'retention' | 'door' | 'uninstall'

export interface SectionDef {
  id: SettingsSectionId
  title: string
  /** Words (setting names) the search box also matches. */
  keywords: string[]
  superAdminOnly?: boolean
}

export const SECTIONS: SectionDef[] = [
  { id: 'account', title: 'Account', keywords: ['name', 'username', 'designation', 'role'] },
  { id: 'theme', title: 'Theme', keywords: ['light', 'dark', 'colour', 'color'] },
  { id: 'password', title: 'Change password', keywords: ['current password', 'new password'] },
  { id: '2fa', title: '2-step verification', keywords: ['totp', 'authenticator', 'code', 'two factor', '2fa'] },
  { id: 'signin', title: 'Sign-in', keywords: ['remember me', 'remember box', 'confirm it is you', 'step up', 'session'], superAdminOnly: true },
  { id: 'remote', title: 'Remote control', keywords: ['meshcentral', 'consent', 'allow prompt', 'session minutes', 'link minutes', 'files'], superAdminOnly: true },
  { id: 'retention', title: 'Data kept', keywords: ['retention', 'days', 'history', 'clean-up', 'logons', 'audit'], superAdminOnly: true },
  { id: 'door', title: 'Outside door', keywords: ['other networks', 'port forward', 'firewall'], superAdminOnly: true },
  { id: 'uninstall', title: 'PC Helper uninstall', keywords: ['remove pc helper', 'approval', 'one-time code', 'agent'], superAdminOnly: true },
]

const IDS = new Set<string>(SECTIONS.map((s) => s.id))
const STORE_KEY = 'orbit.settings.open'

/** The sections this person gets: super-admin ones only for super admins; 2-step verification also for anyone who has it on. */
export function visibleSections(superAdmin: boolean, totpEnabled: boolean): SectionDef[] {
  return SECTIONS.filter((s) => (s.superAdminOnly ? superAdmin : s.id === '2fa' ? superAdmin || totpEnabled : true))
}

/** "?open=a,b" -> ['a','b'] (known ids only, no repeats); null when the URL has no open= at all. */
export function parseOpen(value: string | null): SettingsSectionId[] | null {
  if (value === null) return null
  const out: SettingsSectionId[] = []
  for (const part of value.split(',')) {
    const id = part.trim()
    if (IDS.has(id) && !out.includes(id as SettingsSectionId)) out.push(id as SettingsSectionId)
  }
  return out
}

export function formatOpen(ids: SettingsSectionId[]): string {
  return ids.join(',')
}

function store(): Storage | null {
  try {
    return globalThis.localStorage ?? null
  } catch {
    return null
  }
}

export function readStoredOpen(): SettingsSectionId[] {
  try {
    return parseOpen(store()?.getItem(STORE_KEY) ?? null) ?? []
  } catch {
    return []
  }
}

export function writeStoredOpen(ids: SettingsSectionId[]): void {
  try {
    store()?.setItem(STORE_KEY, formatOpen(ids))
  } catch {
    /* not remembered; fine */
  }
}

/** The open sections: the URL wins (even an empty open= means all closed), else the browser's last choice. Hidden ones are dropped. */
export function resolveOpen(urlValue: string | null, stored: SettingsSectionId[], visible: SectionDef[]): SettingsSectionId[] {
  const ok = new Set(visible.map((s) => s.id))
  return (parseOpen(urlValue) ?? stored).filter((id) => ok.has(id))
}

/** Sections whose title, setting names or state text contain every word typed. An empty search matches all. */
export function matchSections(query: string, sections: SectionDef[], summaries: Partial<Record<SettingsSectionId, string>> = {}): SectionDef[] {
  const words = query.toLowerCase().split(/\s+/).filter(Boolean)
  if (!words.length) return sections
  return sections.filter((s) => {
    const hay = `${s.title} ${s.keywords.join(' ')} ${summaries[s.id] ?? ''}`.toLowerCase()
    return words.every((w) => hay.includes(w))
  })
}

// ---- the one-line state beside each heading ----

export const uninstallSummary = (open: boolean | undefined): string =>
  open === undefined ? 'Loading…' : `Uninstall without approval: ${open ? 'On' : 'Off'}`

export const doorSummary = (enabled: boolean | undefined): string => (enabled === undefined ? 'Loading…' : `Outside door: ${enabled ? 'On' : 'Off'}`)

export const totpSummary = (enabled: boolean): string => (enabled ? 'On' : 'Off')

export const themeSummary = (theme: string): string => (theme === 'dark' ? 'Dark' : 'Light')

export const accountSummary = (fullName: string, role: string): string => `${fullName}, ${role === 'super_admin' ? 'Super admin' : 'Staff'}`

export const passwordSummary = (): string => 'Change your own password'

export function signInSummary(allowRemember: boolean | undefined): string {
  return allowRemember === undefined ? 'Loading…' : `Remember me: ${allowRemember ? 'Offered' : 'Off'}`
}

export function remoteSummary(s: { session_minutes: number } | undefined): string {
  return s ? `Remote links last ${s.session_minutes} min` : 'Loading…'
}

export function retentionSummary(s: { kinds: { days: number }[] } | undefined): string {
  if (!s || !s.kinds.length) return 'Loading…'
  const days = s.kinds.map((k) => k.days)
  const lo = Math.min(...days)
  const hi = Math.max(...days)
  return lo === hi ? `History kept ${lo} days` : `History kept ${lo} to ${hi} days`
}
