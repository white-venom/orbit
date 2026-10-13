// Locations: the branches, their rooms (with device counts), and the devices in the picked branch / room.
import { api } from '@/lib/api'
import { roomKindLabel } from '@/lib/placement'
import { deviceStatus } from '@/lib/status'
import type { Branch, DeviceSummary, Room } from '@/lib/types'
import { defineSpec, mono, num, section, status, text, time, where, yesNo } from '../fields'
import { cutNote, fetchAllPages, matchesText } from '../model'

interface LocationsData {
  tree: Branch[]
  devices: { items: DeviceSummary[]; total: number }
}

type RoomRow = Room & { branchName: string }

export const spec = defineSpec<LocationsData>({
  page: 'locations',
  title: 'Locations',
  filters: [
    { key: 'branch_id', label: 'Branch', type: 'branch' },
    { key: 'room_id', label: 'Room', type: 'room' },
    {
      key: 'unassigned',
      label: 'Devices without a room',
      type: 'select',
      options: [{ value: '1', label: 'Only unassigned devices' }],
      allLabel: 'All devices',
    },
    { key: 'q', label: 'Search devices', type: 'text', placeholder: 'Hostname, IP or user' },
  ],
  load: async ({ filters, signal, progress }) => {
    const unassigned = filters.unassigned === '1'
    const [tree, devices] = await Promise.all([
      api.tree(),
      fetchAllPages(
        (offset, limit) =>
          api.devices({ branch_id: filters.branch_id, room_id: filters.room_id, unassigned: unassigned || undefined, limit, offset }),
        { signal, pageSize: 500, onProgress: (n, total) => progress(`Loading devices: ${n} of ${total}`) },
      ),
    ])
    return { tree, devices }
  },
  sections: [
    section<LocationsData, Branch>({
      key: 'branches',
      title: 'Branches',
      rows: (d, f) => d.tree.filter((b) => !f.branch_id || String(b.id) === f.branch_id),
      fields: [
        text('name', 'Branch', (b) => b.name, { width: 'wide' }),
        mono('code', 'Code', (b) => b.code),
        yesNo('head', 'Head office', (b) => b.is_head_office),
        num('rooms', 'Rooms', (b) => b.rooms.length),
        num('total', 'Devices', (b) => b.total),
        num('online', 'Online', (b) => b.online),
        num('offline', 'Offline', (b) => b.offline ?? null, { optional: true }),
      ],
      empty: 'No branches yet.',
    }),
    section<LocationsData, RoomRow>({
      key: 'rooms',
      title: 'Rooms',
      rows: (d, f) =>
        d.tree
          .filter((b) => !f.branch_id || String(b.id) === f.branch_id)
          .flatMap((b) => b.rooms.map((r) => ({ ...r, branchName: b.name })))
          .filter((r) => !f.room_id || String(r.id) === f.room_id),
      fields: [
        text('branch', 'Branch', (r) => r.branchName),
        text('name', 'Room', (r) => r.name, { width: 'wide' }),
        mono('code', 'Code', (r) => r.code),
        text('kind', 'Kind', (r) => roomKindLabel(r.kind), { optional: true }),
        num('total', 'Devices', (r) => r.total),
        num('online', 'Online', (r) => r.online),
        num('offline', 'Offline', (r) => r.offline ?? null, { optional: true }),
      ],
      empty: 'No rooms yet.',
    }),
    section<LocationsData, DeviceSummary>({
      key: 'devices',
      title: 'Devices',
      description: 'The devices of the picked branch or room (all devices when none is picked).',
      optional: true,
      perm: 'devices.view',
      rows: (d, f) =>
        d.devices.items
          .filter((x) => !f.q || matchesText(f.q, x.hostname, x.primary_ip, x.logged_in_user))
          .sort((a, b) => a.hostname.localeCompare(b.hostname, undefined, { numeric: true })),
      note: (d) => cutNote(d.devices.items.length, d.devices.total, 'devices'),
      fields: [
        text('hostname', 'Hostname', (x) => x.hostname, { width: 'wide' }),
        text('user', 'Logged in', (x) => x.logged_in_user, { optional: true }),
        status('status', 'Status', (x) => deviceStatus(x)),
        text('where', 'Branch › Room', (x) => where(x.branch_name, x.room_name) ?? 'No room yet', { width: 'wide' }),
        mono('ip', 'IP address', (x) => x.primary_ip),
        time('seen', 'Last seen', (x) => x.last_seen_at, { optional: true }),
      ],
      empty: 'No devices here.',
    }),
  ],
})
