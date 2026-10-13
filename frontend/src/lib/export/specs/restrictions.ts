// Control -> Restrictions: profiles, assignments, compliance per PC, unlocks, USB requests, exceptions and blocked
// activity. Every section needs one of the restriction rights (the same as the page, lib/control.ts RESTRICTION_PERMS).
import { RESTRICTION_PERMS } from '@/lib/control'
import { absoluteTime } from '@/lib/format'
import { outcomeText, requestsApi, requestStateView, type UsbRequest } from '@/lib/restriction-requests'
import {
  compliantText,
  DEVICE_STATE_FILTERS,
  deviceStateView,
  durationLabel,
  placeText,
  restrictionsApi,
  SETTING_STATE_FILTERS,
  settingLabel,
  settingStateView,
  settingSummary,
  SOURCE_LABEL,
  valueLabel,
  type Assignments,
  type Blocked,
  type CatalogSetting,
  type Compliance,
  type ComplianceItem,
  type Profile,
  type RestrictionException,
  type RestrictionsSummary,
  type Unlock,
} from '@/lib/restrictions'
import { custom, defineSpec, list, mono, num, section, status, text, time, yesNo } from '../fields'
import type { ExportFilterOption } from '../types'

const PERM = RESTRICTION_PERMS

interface Data {
  summary: RestrictionsSummary
  profiles: Profile[] | null
  assignments: Assignments | null
  compliance: Compliance
  unlocksActive: Unlock[] | null
  unlocksHistory: Unlock[] | null
  requestsPending: UsbRequest[] | null
  requestsHistory: UsbRequest[] | null
  blocked: Blocked[] | null
  exceptions: RestrictionException[] | null
}

interface ProfileSettingRow {
  profile: string
  setting: string
  rule: string
  sites: string | null
}

interface PlaceRow {
  kind: string
  branch: string
  room: string | null
  devices: number | null
  setHere: string
  uses: string | null
  source: string
}

interface ComplianceRow {
  item: ComplianceItem
  settings: string
}

const timeOnly = (ts: string) => absoluteTime(ts).split(', ').pop() ?? ts
const sourceText = (s: string) => SOURCE_LABEL[s] ?? s

function complianceSettings(i: ComplianceItem, catalog: CatalogSetting[], setting: string): string {
  if (setting) {
    const s = i.settings[setting]
    if (!s) return 'Not reported'
    const state = settingStateView[s.state]?.label ?? s.state
    return `${state}: ${valueLabel(catalog, setting, s.actual)} (needs ${valueLabel(catalog, setting, s.required)})`
  }
  if (i.state === 'not_reported') return `Agent ${i.agent_version ?? '?'}: needs 0.3.0`
  const bad = Object.entries(i.settings).filter(([, s]) => s.state !== 'ok' && s.state !== 'report_only' && s.state !== 'off')
  if (bad.length === 0) return i.unlocks ? `${i.unlocks} unlocked` : 'All as required'
  return bad.map(([k, s]) => `${settingLabel(catalog, k)}: ${settingStateView[s.state]?.label ?? s.state}`).join('; ')
}

const stateOptions: ExportFilterOption[] = [
  ...DEVICE_STATE_FILTERS.map((k) => ({ value: k, label: deviceStateView[k].label })),
  ...SETTING_STATE_FILTERS.filter((k) => !(DEVICE_STATE_FILTERS as string[]).includes(k)).map((k) => ({
    value: k,
    label: `${settingStateView[k].label} (with a setting)`,
  })),
]

const id = (v: string | undefined) => (v && Number.isInteger(Number(v)) && Number(v) > 0 ? Number(v) : undefined)

export const spec = defineSpec<Data>({
  page: 'restrictions',
  title: 'Restrictions',
  filters: [
    { key: 'state', label: 'State', type: 'select', allLabel: 'Any state', options: stateOptions },
    {
      key: 'setting',
      label: 'Setting',
      type: 'select',
      allLabel: 'All settings',
      options: [],
      loadOptions: async () => (await restrictionsApi.profiles()).catalog.map((c) => ({ value: c.key, label: c.label })),
    },
    { key: 'branch', label: 'Branch', type: 'branch' },
    { key: 'room', label: 'Room', type: 'room' },
    {
      key: 'profile',
      label: 'Profile',
      type: 'select',
      allLabel: 'All profiles',
      options: [],
      loadOptions: async () => (await restrictionsApi.profiles()).items.map((p) => ({ value: String(p.id), label: p.name })),
    },
    {
      key: 'days',
      label: 'Blocked activity',
      type: 'select',
      default: '30',
      options: [
        { value: '7', label: 'Last 7 days' },
        { value: '30', label: 'Last 30 days' },
        { value: '90', label: 'Last 90 days' },
      ],
    },
  ],
  load: async ({ filters }) => {
    const [summary, compliance] = await Promise.all([
      restrictionsApi.summary(),
      restrictionsApi.compliance({
        state: filters.state || undefined,
        setting: filters.setting || undefined,
        branch_id: id(filters.branch),
        room_id: id(filters.room),
        profile_id: id(filters.profile),
      }),
    ])
    const [profiles, assignments, unlocksActive, unlocksHistory, requestsPending, requestsHistory, blocked, exceptions] = await Promise.all([
      restrictionsApi.profiles().then((r) => r.items).catch(() => null),
      restrictionsApi.assignments().catch(() => null),
      restrictionsApi.unlocks('active').then((r) => r.items).catch(() => null),
      restrictionsApi.unlocks('history').then((r) => r.items).catch(() => null),
      requestsApi.list('pending').then((r) => r.items).catch(() => null),
      requestsApi.list('history').then((r) => r.items).catch(() => null),
      restrictionsApi.blocked({ days: Number(filters.days) || 30 }).then((r) => r.items).catch(() => null),
      restrictionsApi.exceptions().catch(() => null),
    ])
    return { summary, profiles, assignments, compliance, unlocksActive, unlocksHistory, requestsPending, requestsHistory, blocked, exceptions }
  },
  sections: [
    section<Data, Data>({
      key: 'overview',
      title: 'Overview',
      kind: 'details',
      perm: PERM,
      rows: (d) => [d],
      fields: [
        text('compliant', 'Compliance', (d) => compliantText(d.compliance.totals) || null),
        custom('paused', 'Emergency pause', (d) =>
          d.summary.paused.on ? { status: 'warn', text: `On${d.summary.paused.by ? `, by ${d.summary.paused.by}` : ''}` } : { status: 'ok', text: 'Off' },
        ),
        text('window', 'Change window (India time)', (d) => {
          const w = d.summary.window
          return `${w.start}-${w.end}${w.weekends ? ' and weekends' : ''}${d.summary.in_window ? ' (open now)' : ' (closed now)'}`
        }),
        text('unlock_max', 'Longest unlock', (d) => durationLabel(d.summary.unlock_max_minutes)),
      ],
    }),
    section<Data, ComplianceRow>({
      key: 'compliance',
      title: 'Compliance',
      description: 'Required against actual per PC. Follows the State, Setting, Branch, Room and Profile filters.',
      perm: PERM,
      rows: (d, f) => d.compliance.items.map((item) => ({ item, settings: complianceSettings(item, d.summary.catalog, f.setting ?? '') })),
      fields: [
        text('host', 'Device', (r) => r.item.hostname, { width: 'wide' }),
        text('alias', 'Alias', (r) => r.item.alias, { optional: true }),
        text('where', 'Branch › Room', (r) => placeText(r.item.branch_name, r.item.room_name), { width: 'wide' }),
        text('profile', 'Profile', (r) => r.item.profile),
        text('source', 'Profile from', (r) => sourceText(r.item.profile_source), { optional: true }),
        status('state', 'State', (r) => deviceStateView[r.item.state]),
        text('settings', 'Settings', (r) => r.settings, { width: 'wide' }),
        num('unlocks', 'Unlocks', (r) => r.item.unlocks, { optional: true }),
        yesNo('trading', 'Trading PC', (r) => r.item.trading, { optional: true }),
        mono('agent', 'Agent', (r) => r.item.agent_version, { optional: true }),
        time('checked', 'Last checked', (r) => r.item.checked_at),
      ],
      empty: 'No PCs match these filters.',
    }),
    section<Data, Profile>({
      key: 'profiles',
      title: 'Profiles',
      perm: PERM,
      when: (d) => d.profiles !== null,
      rows: (d) => d.profiles ?? [],
      fields: [
        text('name', 'Profile', (p) => p.name, { width: 'wide' }),
        text('description', 'Description', (p) => p.description || null, { width: 'wide' }),
        num('devices', 'PCs', (p) => p.devices),
        text('used_by', 'Used by', (p) => list(p.used_by, ' | ') ?? 'Nobody yet', { width: 'wide' }),
        num('version', 'Version', (p) => p.version, { optional: true }),
        time('updated', 'Changed', (p) => p.updated_at, { optional: true }),
        text('updated_by', 'Changed by', (p) => p.updated_by, { optional: true }),
      ],
      empty: 'No profiles.',
    }),
    section<Data, ProfileSettingRow>({
      key: 'profile_settings',
      title: 'Profile settings',
      description: 'The rule of every setting in every profile.',
      perm: PERM,
      optional: true,
      when: (d) => d.profiles !== null,
      rows: (d) =>
        (d.profiles ?? []).flatMap((p) =>
          d.summary.catalog.map((c) => ({
            profile: p.name,
            setting: c.label,
            rule: settingSummary(d.summary.catalog, c.key, p.settings[c.key]),
            sites: c.key === 'websites' ? list(p.settings[c.key]?.sites) : null,
          })),
        ),
      fields: [
        text('profile', 'Profile', (r) => r.profile, { width: 'wide' }),
        text('setting', 'Setting', (r) => r.setting, { width: 'wide' }),
        text('rule', 'Rule', (r) => r.rule, { width: 'wide' }),
        text('sites', 'Websites', (r) => r.sites, { optional: true, width: 'wide' }),
      ],
    }),
    section<Data, PlaceRow>({
      key: 'assignments',
      title: 'Assignments',
      description: 'Which profile applies where: everyone, branches and rooms.',
      perm: PERM,
      when: (d) => d.assignments !== null,
      rows: (d) => {
        const a = d.assignments
        if (!a) return []
        const name = (pid: number | null) => a.profiles.find((p) => p.id === pid)?.name ?? 'Inherited'
        const rows: PlaceRow[] = [
          { kind: 'Everyone', branch: 'Default for every PC', room: null, devices: null, setHere: a.default.profile_name ?? 'None', uses: a.default.profile_name, source: sourceText(a.default.source) },
          { kind: 'Everyone', branch: 'RDP servers and shared PCs', room: null, devices: null, setHere: name(a.rdp_hosts.profile_id), uses: a.rdp_hosts.profile_name, source: sourceText(a.rdp_hosts.source) },
        ]
        for (const b of a.branches) {
          rows.push({ kind: 'Branch', branch: b.name, room: null, devices: null, setHere: name(b.profile_id), uses: b.effective.profile_name, source: sourceText(b.effective.source) })
          for (const r of b.rooms)
            rows.push({ kind: 'Room', branch: b.name, room: r.name, devices: r.devices, setHere: name(r.profile_id), uses: r.effective.profile_name, source: sourceText(r.effective.source) })
        }
        return rows
      },
      fields: [
        text('kind', 'Level', (r) => r.kind, { width: 'narrow' }),
        text('branch', 'Branch', (r) => r.branch, { width: 'wide' }),
        text('room', 'Room', (r) => r.room),
        num('devices', 'PCs', (r) => r.devices),
        text('set', 'Set here', (r) => r.setHere),
        text('uses', 'Uses', (r) => r.uses ?? 'No profile', { width: 'wide' }),
        text('source', 'From', (r) => r.source, { optional: true }),
      ],
    }),
    section<Data, Assignments['devices'][number]>({
      key: 'device_profiles',
      title: 'PCs with their own profile',
      perm: PERM,
      when: (d) => d.assignments !== null,
      rows: (d) => d.assignments?.devices ?? [],
      fields: [
        text('host', 'Device', (r) => r.hostname, { width: 'wide' }),
        text('where', 'Branch › Room', (r) => placeText(r.branch_name, r.room_name), { width: 'wide' }),
        text('profile', 'Profile', (r) => r.profile_name),
      ],
      empty: 'None: every PC takes its room, branch or the default profile.',
    }),
    section<Data, Unlock>({
      key: 'unlocks_active',
      title: 'Unlocked now',
      perm: PERM,
      when: (d) => d.unlocksActive !== null,
      rows: (d) => d.unlocksActive ?? [],
      fields: unlockFields(true),
      empty: 'Nothing is unlocked.',
    }),
    section<Data, Unlock>({
      key: 'unlocks_history',
      title: 'Unlock history',
      description: 'Who unlocked what, when, why and for how long.',
      perm: PERM,
      when: (d) => d.unlocksHistory !== null,
      rows: (d) => d.unlocksHistory ?? [],
      fields: unlockFields(false),
      empty: 'No earlier unlocks.',
    }),
    section<Data, UsbRequest>({
      key: 'requests_pending',
      title: 'USB requests waiting for IT',
      perm: PERM,
      when: (d) => d.requestsPending !== null,
      rows: (d) => d.requestsPending ?? [],
      fields: requestFields(false),
      empty: 'No requests waiting.',
    }),
    section<Data, UsbRequest>({
      key: 'requests_history',
      title: 'USB requests answered and expired',
      perm: PERM,
      when: (d) => d.requestsHistory !== null,
      rows: (d) => d.requestsHistory ?? [],
      fields: requestFields(true),
      empty: 'No earlier requests.',
    }),
    section<Data, RestrictionException>({
      key: 'exceptions',
      title: 'Exceptions',
      description: 'Per-PC settings that differ from the profile until a set time.',
      perm: PERM,
      optional: true,
      when: (d) => d.exceptions !== null,
      rows: (d) => d.exceptions ?? [],
      fields: [
        text('host', 'Device', (e) => e.hostname, { width: 'wide' }),
        text('where', 'Branch › Room', (e) => placeText(e.branch_name, e.room_name), { optional: true, width: 'wide' }),
        text('setting', 'Setting', (e) => e.setting_label, { width: 'wide' }),
        text('rule', 'Rule', (e) => `${e.mode}: ${e.value_label}`),
        text('note', 'Note', (e) => e.note || null, { width: 'wide', multiline: true }),
        text('by', 'Set by', (e) => e.created_by),
        time('until', 'Until', (e) => e.until),
        custom('state', 'State', (e) => (e.active ? { status: 'info', text: 'Active' } : { status: 'unknown', text: 'Ended' }), { width: 'narrow' }),
      ],
      empty: 'No exceptions.',
    }),
    section<Data, Blocked>({
      key: 'blocked',
      title: 'Blocked activity',
      description: 'USB drives and programs the PCs blocked; in report mode what they would have blocked.',
      perm: PERM,
      when: (d) => d.blocked !== null,
      rows: (d) => d.blocked ?? [],
      fields: [
        time('at', 'When', (b) => b.at),
        text('host', 'Device', (b) => b.hostname, { width: 'wide' }),
        text('where', 'Branch › Room', (b) => placeText(b.branch_name, b.room_name), { optional: true, width: 'wide' }),
        text('what', 'What', (b) => b.what, { width: 'wide' }),
        text('setting', 'Setting', (b) => b.setting_label),
        custom('result', 'Result', (b) => (b.would ? { status: 'info', text: 'Would be blocked' } : { status: 'warn', text: 'Blocked' }), { width: 'narrow' }),
      ],
      empty: 'Nothing was blocked in this period.',
    }),
  ],
})

function unlockFields(active: boolean) {
  return [
    text<Unlock>('host', 'Device', (u) => u.hostname, { width: 'wide' }),
    text<Unlock>('where', 'Branch › Room', (u) => placeText(u.branch_name, u.room_name), { optional: true, width: 'wide' }),
    text<Unlock>('setting', 'Setting', (u) => u.setting_label),
    text<Unlock>('reason', 'Why', (u) => u.reason, { width: 'wide', multiline: true }),
    text<Unlock>('by', 'Unlocked by', (u) => u.created_by),
    time<Unlock>('from', 'From', (u) => u.starts_at),
    time<Unlock>('until', 'Until', (u) => u.until),
    ...(active
      ? []
      : [
          time<Unlock>('ended', 'Ended early', (u) => u.ended_at),
          text<Unlock>('ended_by', 'Ended by', (u) => u.ended_by, { optional: true }),
        ]),
  ]
}

function requestFields(answered: boolean) {
  return [
    time<UsbRequest>('asked', 'Asked', (r) => r.created_at),
    text<UsbRequest>('host', 'Device', (r) => r.hostname, { width: 'wide' }),
    text<UsbRequest>('where', 'Branch › Room', (r) => placeText(r.branch_name, r.room_name), { optional: true, width: 'wide' }),
    text<UsbRequest>('user', 'Asked by (name typed on the PC)', (r) => r.username),
    text<UsbRequest>('reason', 'Why', (r) => r.reason, { width: 'wide', multiline: true }),
    text<UsbRequest>('for', 'For', (r) => durationLabel(r.minutes), { width: 'narrow' }),
    ...(answered
      ? [
          status<UsbRequest>('result', 'Result', (r) => requestStateView[r.state]),
          text<UsbRequest>('outcome', 'Outcome', (r) => outcomeText(r, timeOnly), { width: 'wide' }),
        ]
      : [time<UsbRequest>('expires', 'Expires', (r) => r.expires_at)]),
  ]
}