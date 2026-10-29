import { describe, expect, it } from 'vitest'
import {
  compliantText,
  countdown,
  deviceStateView,
  durationLabel,
  hasRestrictionsTab,
  normalizeSite,
  parseSiteText,
  placeText,
  profileError,
  settingStateView,
  settingSummary,
  siteListError,
  siteProblem,
  unlockChoices,
  valueLabel,
  valueTone,
  differingKeys,
  type CatalogSetting,
  type Profile,
  type ProfileSetting,
} from './restrictions'
import { rightPhaseNote } from './staff'

const catalog: CatalogSetting[] = [
  {
    key: 'usb_storage',
    label: 'USB storage',
    help: '',
    rdp_only: false,
    values: [
      { value: 'allowed', label: 'Allowed' },
      { value: 'read_only', label: 'Read only' },
    ],
  },
  { key: 'screen_lock', label: 'Screen lock', help: '', rdp_only: false, values: [{ value: 'off', label: 'No lock' }] },
  { key: 'wifi_office_only', label: 'Wi-Fi', help: '', rdp_only: false, values: [{ value: 'on', label: 'Office Wi-Fi only' }] },
]

describe('the profile compare table (request 174)', () => {
  const st = (mode: ProfileSetting['mode'], value: string): ProfileSetting => ({ mode, value, ssids: [] })
  it('colours a value by how open it is', () => {
    expect(valueTone('usb_storage', st('report', 'allowed'))).toBe('open')
    expect(valueTone('usb_storage', st('report', 'read_only'))).toBe('limited')
    expect(valueTone('usb_storage', st('enforce', 'blocked'))).toBe('blocked')
    expect(valueTone('downloads', st('report', 'block_all'))).toBe('blocked')
    expect(valueTone('downloads', st('report', 'block_programs'))).toBe('limited')
    expect(valueTone('autorun', st('report', 'off'))).toBe('blocked')
    expect(valueTone('wifi_office_only', st('report', 'on'))).toBe('limited')
    expect(valueTone('wifi_office_only', st('report', 'off'))).toBe('open')
    expect(valueTone('screen_lock', st('report', '10'))).toBe('neutral')
    expect(valueTone('screen_lock', st('report', 'off'))).toBe('open')
    expect(valueTone('usb_storage', st('off', 'blocked'))).toBe('neutral') // not set
    expect(valueTone('usb_storage', undefined)).toBe('neutral')
  })
  it('finds the settings that differ between profiles', () => {
    const p = (id: number, usb: ProfileSetting, lock: ProfileSetting) =>
      ({ id, name: `P${id}`, settings: { usb_storage: usb, screen_lock: lock } }) as unknown as Profile
    const a = p(1, st('report', 'allowed'), st('report', '10'))
    const b = p(2, st('report', 'blocked'), st('report', '10'))
    const c = p(3, st('enforce', 'allowed'), st('off', '5'))
    expect([...differingKeys(catalog, [a, b])]).toEqual(['usb_storage'])
    expect([...differingKeys(catalog, [a, c])].sort()).toEqual(['screen_lock', 'usb_storage']) // a mode change counts
    expect(differingKeys(catalog, [a]).size).toBe(0)
  })
})

describe('restrictions helpers', () => {
  it('counts down to the end of an unlock', () => {
    const now = Date.parse('2026-10-04T10:00:00Z')
    expect(countdown('2026-10-04T10:12:00Z', now)).toBe('12 min left')
    expect(countdown('2026-10-04T11:20:00Z', now)).toBe('1 h 20 min left')
    expect(countdown('2026-10-04T12:00:00Z', now)).toBe('2 h left')
    expect(countdown('2026-10-04T09:59:00Z', now)).toBe('Ended')
    expect(countdown('2026-10-04T10:00:30Z', now)).toBe('1 min left') // a part minute counts as one
  })

  it('offers unlock lengths up to the limit', () => {
    expect(unlockChoices(240).map((c) => c.minutes)).toEqual([15, 30, 60, 120, 240])
    expect(unlockChoices(90).map((c) => c.minutes)).toEqual([15, 30, 60, 90])
    expect(durationLabel(90)).toBe('1 hour 30 min')
    expect(durationLabel(240)).toBe('4 hours')
    expect(durationLabel(30)).toBe('30 minutes')
  })

  it('labels values and settings', () => {
    expect(valueLabel(catalog, 'usb_storage', 'read_only')).toBe('Read only')
    expect(valueLabel(catalog, 'screen_lock', '10')).toBe('10 min')
    expect(valueLabel(catalog, 'screen_lock', 'off')).toBe('No lock')
    expect(valueLabel(catalog, 'usb_storage', null)).toBe('—')
    expect(valueLabel(catalog, 'downloads', 'block_all')).toBe('block all') // not in this catalog: readable anyway
    const wifi: ProfileSetting = { mode: 'enforce', value: 'on', ssids: ['OFFICE-HO'] }
    expect(settingSummary(catalog, 'wifi_office_only', wifi)).toBe('Enforce: Office Wi-Fi only (OFFICE-HO)')
    expect(settingSummary(catalog, 'usb_storage', { mode: 'report', value: 'read_only', ssids: [] })).toBe('Report only: Read only')
    expect(settingSummary(catalog, 'usb_storage', { mode: 'off', value: 'read_only', ssids: [] })).toBe('Off')
  })

  it('refuses a profile that would cut every PC off its Wi-Fi', () => {
    const wifi = (ssids: string[]): Record<string, ProfileSetting> => ({ wifi_office_only: { mode: 'enforce', value: 'on', ssids } })
    expect(profileError('Lab', wifi([]))).toMatch(/at least one office network/)
    expect(profileError('Lab', wifi(['HO']))).toBeNull()
    expect(profileError(' x ', wifi(['HO']))).toMatch(/name/)
  })

  it('checks website lists like the server and the agent do', () => {
    expect(normalizeSite('  *.YouTube.com ')).toBe('youtube.com')
    expect(normalizeSite('HTTPS://*.Example.com/Path/A')).toBe('https://example.com/Path/A')
    for (const ok of ['youtube.com', '.exact.example.com', 'https://example.com/a/b', 'portal.broker.in:8443/login', '192.168.10.20', 'orbit']) {
      expect(siteProblem(ok), ok).toBeNull()
    }
    for (const bad of ['', '*', 'a*b.com', 'exa mple.com', 'ftp://x.com', 'x.com:99999', '-bad.com', 'a"b.com']) {
      expect(siteProblem(normalizeSite(bad)), bad).not.toBeNull()
    }
    expect(parseSiteText('YouTube.com\n*.facebook.com, x.in  youtube.com')).toEqual(['youtube.com', 'facebook.com', 'x.in'])
    expect(siteListError('youtube.com\nfacebook.com')).toBeNull()
    expect(siteListError('ok.com\nbad*host')).toMatch(/refused/)
    expect(siteListError('', true)).toMatch(/at least one site/)
    expect(siteListError(Array.from({ length: 901 }, (_, i) => `s${i}.com`).join('\n'))).toMatch(/At most 900/)
  })

  it('summarises and validates the websites setting in a profile', () => {
    const web = (mode: ProfileSetting['mode'], value: string, sites: string[]): ProfileSetting => ({ mode, value, ssids: [], sites })
    const cat: CatalogSetting[] = [
      {
        key: 'websites',
        label: 'Websites',
        help: '',
        rdp_only: false,
        values: [
          { value: 'block', label: 'Block these sites' },
          { value: 'allow', label: 'Allow only these sites' },
        ],
      },
    ]
    expect(settingSummary(cat, 'websites', web('enforce', 'block', ['a.com', 'b.com']))).toBe('Enforce: Block these sites (2 sites)')
    expect(settingSummary(cat, 'websites', web('report', 'allow', ['a.com']))).toBe('Report only: Allow only these sites (1 site)')
    expect(profileError('Lab', { websites: web('enforce', 'allow', []) })).toMatch(/at least one site/)
    expect(profileError('Lab', { websites: web('enforce', 'block', []) })).toBeNull()
    expect(profileError('Lab', { websites: web('report', 'allow', []) })).toBeNull()
    expect(profileError('Lab', { websites: web('enforce', 'block', ['*']) })).toMatch(/Websites:/)
    expect(profileError('Lab', { websites: web('off', 'allow', ['*']) })).toBeNull()
  })

  it('every state has a label and a status kind (never colour alone)', () => {
    for (const v of [...Object.values(settingStateView), ...Object.values(deviceStateView)]) {
      expect(v.label.length).toBeGreaterThan(1)
      expect(['ok', 'warn', 'crit', 'info', 'unknown']).toContain(v.kind)
    }
    expect(deviceStateView.drift.kind).toBe('crit')
    expect(settingStateView.report_only.kind).toBe('info')
  })

  it('formats places and the compliance summary', () => {
    expect(placeText('Head Office', 'IT')).toBe('Head Office → IT')
    expect(placeText(null, null)).toBe('—')
    const t = { compliant: 5, devices: 8 } as Parameters<typeof compliantText>[0]
    expect(compliantText(t)).toBe('5 of 8 PCs compliant')
  })

  it('shows the device Restrictions tab only for Windows agent devices and restriction rights', () => {
    const pc = { state: 'approved', discovered_by: 'agent', type: 'pc', os: { name: 'Windows 11 Pro' } } as const
    const all = () => true
    expect(hasRestrictionsTab(pc, all)).toBe(true)
    expect(hasRestrictionsTab(pc, (p) => p === 'restrictions.unlock')).toBe(true)
    expect(hasRestrictionsTab(pc, () => false)).toBe(false)
    expect(hasRestrictionsTab({ ...pc, state: 'pending' }, all)).toBe(false)
    expect(hasRestrictionsTab({ ...pc, discovered_by: 'rdp' }, all)).toBe(false)
    expect(hasRestrictionsTab({ ...pc, type: 'switch' }, all)).toBe(false)
    expect(hasRestrictionsTab({ ...pc, os: { name: 'Ubuntu 24.04.1 LTS', family: 'linux' } }, all)).toBe(false)
  })

  it('shows phase 3 rights without an "Available from phase" note', () => {
    expect(rightPhaseNote(3)).toBeUndefined()
    expect(rightPhaseNote(4)).toBe('Available from phase 4')
  })
})
