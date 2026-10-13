// Install codes: the codes with their use, expiry and state, and the "ask for a code" switch.
// The code values are never exported (Orbit keeps them encrypted; the page shows them only after "Confirm it's you").
import { codeStateStatus, codeWhere, requireCodeSummary, setupApi, usesText, type InstallCode, type SetupSettings } from '@/lib/setup'
import { custom, defineSpec, num, section, status, text, time } from '../fields'

interface CodesData {
  items: InstallCode[]
  total: number
  settings: SetupSettings | null
}

export const spec = defineSpec<CodesData>({
  page: 'install-codes',
  title: 'Install codes',
  load: async ({ rights }) => {
    // The switch is a super admin's setting (the API refuses everyone else): not asked for otherwise.
    const [codes, settings] = await Promise.all([setupApi.codes(), rights.isSuperAdmin ? setupApi.settings().catch(() => null) : Promise.resolve(null)])
    return { items: codes.items, total: codes.total, settings }
  },
  sections: [
    section<CodesData, SetupSettings>({
      key: 'setting',
      title: 'Install code switch',
      kind: 'details',
      superOnly: true,
      when: (d) => d.settings !== null,
      rows: (d) => (d.settings ? [d.settings] : []),
      fields: [custom('require', 'Orbit Setup asks for a code', (s) => requireCodeSummary(s.require_code))],
    }),
    section<CodesData, InstallCode>({
      key: 'codes',
      title: 'Codes',
      rows: (d) => d.items,
      fields: [
        text('label', 'Name', (c) => c.label, { width: 'wide' }),
        text('where', 'Branch › Room', (c) => codeWhere(c), { width: 'wide' }),
        status('state', 'State', (c) => codeStateStatus[c.state]),
        text('uses', 'Used', (c) => usesText(c)),
        num('pcs', 'PCs joined', (c) => c.pcs ?? 0),
        time('expires', 'Ends', (c) => c.expires_at),
        text('by', 'Made by', (c) => c.created_by),
        time('created', 'Made on', (c) => c.created_at, { optional: true }),
        time('last_used', 'Last used', (c) => c.last_used_at, { optional: true }),
      ],
      empty: 'No install codes yet.',
    }),
  ],
})
