// PC placement: which PCs are not in their room or are used in the wrong role (the page's list and counts).
import { placementApi, placementView, type PlacementFilter, type PlacementRow, type PlacementSummary } from '@/lib/placement'
import { custom, defineSpec, section, status, text, time } from '../fields'
import { matchesText } from '../model'

interface PlacementData {
  summary: PlacementSummary | null
  items: PlacementRow[]
}

interface CountRow {
  label: string
  count: number
}

const FILTER_OPTIONS: { value: PlacementFilter; label: string }[] = [
  { value: 'attention', label: 'Needs a look' },
  { value: 'ok', label: 'In place' },
  { value: 'possible_move', label: 'Possibly moved' },
  { value: 'moved', label: 'In the wrong room' },
  { value: 'role_misuse', label: 'Used in the wrong role' },
  { value: 'unknown', label: 'Not checked yet' },
  { value: 'snoozed', label: 'Allowed for a while' },
  { value: 'all', label: 'All checked PCs' },
]

export const spec = defineSpec<PlacementData>({
  page: 'placement',
  title: 'PC placement',
  filters: [
    { key: 'filter', label: 'Show', type: 'select', options: FILTER_OPTIONS, default: 'attention' },
    { key: 'q', label: 'Search', type: 'text', placeholder: 'Device or room' },
  ],
  load: async ({ filters }) => {
    const [list, summary] = await Promise.all([
      placementApi.list((filters.filter || 'attention') as PlacementFilter),
      placementApi.summary().catch(() => null),
    ])
    return { summary, items: list.items }
  },
  sections: [
    section<PlacementData, CountRow>({
      key: 'counts',
      title: 'Summary',
      description: 'How many PCs are in each state.',
      rows: (d) => {
        const c = d.summary?.counts
        if (!c) return []
        return [
          { label: 'In place', count: c.ok },
          { label: 'Possibly moved', count: c.possible_move },
          { label: 'Wrong room', count: c.moved },
          { label: 'Wrong role', count: c.role_misuse },
          { label: 'Not checked yet', count: c.unknown },
          { label: 'Allowed for a while', count: c.snoozed },
        ]
      },
      fields: [
        text<CountRow>('label', 'State', (r) => r.label, { width: 'wide' }),
        text<CountRow>('count', 'PCs', (r) => String(r.count), { align: 'right', width: 'narrow' }),
      ],
      empty: 'No summary is available.',
    }),
    section<PlacementData, PlacementRow>({
      key: 'pcs',
      title: 'PCs',
      description: 'One row per PC in the chosen list.',
      rows: (d, f) => {
        const needle = (f.q ?? '').trim()
        return needle ? d.items.filter((r) => matchesText(needle, r.hostname, r.alias, r.user_name, r.assigned_room, r.seen_room)) : d.items
      },
      fields: [
        text<PlacementRow>('device', 'Device', (r) => r.alias || r.hostname, { width: 'wide' }),
        text<PlacementRow>('hostname', 'Hostname', (r) => r.hostname, { optional: true }),
        text<PlacementRow>('user', 'User', (r) => r.user_name, { optional: true }),
        status<PlacementRow>('status', 'State', (r) => placementView(r.status, r.snoozed)),
        text<PlacementRow>('belongs', 'Belongs to', (r) => r.assigned_room, { width: 'wide' }),
        custom<PlacementRow>('seen', 'Seen in', (r) =>
          r.status === 'ok' ? 'Same room' : r.status === 'role_misuse' && r.seen_room_id === r.assigned_room_id ? 'Wrong role' : (r.seen_room ?? 'Unknown room'),
        ),
        text<PlacementRow>('headline', 'What was found', (r) => r.headline, { width: 'wide' }),
        time<PlacementRow>('since', 'Since', (r) => r.since),
        time<PlacementRow>('checked', 'Last checked', (r) => r.last_checked_at, { optional: true }),
      ],
      empty: 'No PCs in this list.',
    }),
  ],
})
