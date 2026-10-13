// Control -> Windows updates: the pending-update state of every PC (summary tiles and the PC table).
import { linkStateText } from '@/lib/jobs'
import { deviceTypeLabel } from '@/lib/status'
import { filterUpdateDevices, getWindowsUpdates, marketText, updateStateView, type UpdateDevice, type UpdatesPage } from '@/lib/windows-updates'
import { defineSpec, num, section, status, text, time, where, yesNo } from '../fields'

function deviceNote(d: UpdateDevice): string | null {
  if (!d.linked) return 'No remote-control link yet'
  if (d.refusal) return d.refusal
  if (d.online === false) return linkStateText(d, 'runs when it comes back (within 24 hours)')
  if (d.trading) return 'Trading PC'
  return null
}

function shown(d: UpdatesPage, f: Record<string, string>): UpdateDevice[] {
  return filterUpdateDevices(d.items, {
    branchId: f.branch ? Number(f.branch) : null,
    roomId: f.room ? Number(f.room) : null,
    search: f.search ?? '',
    onlyPending: f.pending !== '0',
  })
}

export const spec = defineSpec<UpdatesPage>({
  page: 'windows-updates',
  title: 'Windows updates',
  filters: [
    { key: 'branch', label: 'Branch', type: 'branch' },
    { key: 'room', label: 'Room', type: 'room' },
    { key: 'search', label: 'Find by name', type: 'text', placeholder: 'Device, alias or room' },
    {
      key: 'pending',
      label: 'Show',
      type: 'select',
      default: '1',
      options: [
        { value: '1', label: 'Only PCs with pending updates' },
        { value: '0', label: 'All PCs' },
      ],
    },
  ],
  load: () => getWindowsUpdates(),
  sections: [
    section<UpdatesPage, UpdatesPage>({
      key: 'summary',
      title: 'Summary',
      kind: 'details',
      rows: (d) => [d],
      fields: [
        num('pending', 'Updates pending', (d) => d.totals.pending + d.totals.overdue),
        num('overdue', 'Overdue (10+ or 30 days)', (d) => d.totals.overdue),
        num('up', 'Up to date', (d) => d.totals.up_to_date),
        num('unknown', 'Not reported', (d) => d.totals.unknown),
        num('all', 'PCs and servers', (d) => d.items.length),
        text('market', 'Market now', (d) => marketText(d.market) ?? 'Closed', { optional: true }),
        time('as_of', 'Data as of', (d) => d.as_of, { optional: true }),
      ],
    }),
    section<UpdatesPage, UpdateDevice>({
      key: 'devices',
      title: 'PCs and servers',
      description: "From each PC's last Windows Update scan.",
      rows: (d, f) => shown(d, f),
      fields: [
        text('host', 'Device', (d) => d.hostname, { width: 'wide' }),
        text('alias', 'Alias', (d) => d.alias, { optional: true }),
        text('type', 'Type', (d) => deviceTypeLabel[d.type] ?? d.type, { optional: true }),
        text('where', 'Branch › Room', (d) => where(d.branch_name, d.room_name) ?? 'No room yet', { width: 'wide' }),
        num('pending', 'Pending', (d) => d.pending),
        time('last', 'Last installed', (d) => d.last_installed_at),
        status('state', 'Status', (d) => updateStateView[d.state]),
        yesNo('trading', 'Trading PC', (d) => d.trading, { optional: true }),
        text('note', 'Note', (d) => deviceNote(d), { width: 'wide' }),
      ],
      empty: 'No PCs match these filters.',
    }),
  ],
})

