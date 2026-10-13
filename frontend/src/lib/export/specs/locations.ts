// Locations: the branches, their rooms (with device counts), the servers serving each branch, the rooms' IP ranges,
// and the devices in the picked branch / room.
import { api } from '@/lib/api'
import { placementApi, rangeText, roomKindLabel, type RoomIpRange } from '@/lib/placement'
import { deviceStatus } from '@/lib/status'
import type { Branch, DeviceSummary, Room } from '@/lib/types'
import { defineSpec, mono, num, section, status, text, time, where, yesNo } from '../fields'
import { cutNote, fetchAllPages, matchesText } from '../model'

interface LocationsData {
  tree: Branch[]
  devices: { items: DeviceSummary[]; total: number }
  /** RDP servers and servers (for "Servers for this branch"). */
  servers: DeviceSummary[]
  /** IP ranges per room (needs placement.view; only rooms that have some). */
  ranges: (RoomIpRange & { where: string })[] | null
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
  load: async ({ filters, signal, progress, rights }) => {
    const unassigned = filters.unassigned === '1'
    const [tree, devices, rdp, plain] = await Promise.all([
      api.tree(),
      fetchAllPages(
        (offset, limit) =>
          api.devices({ branch_id: filters.branch_id, room_id: filters.room_id, unassigned: unassigned || undefined, limit, offset }),
        { signal, pageSize: 500, onProgress: (n, total) => progress(`Loading devices: ${n} of ${total}`) },
      ),
      api.devices({ type: 'rdp_server', limit: 500 }).catch(() => null),
      api.devices({ type: 'server', limit: 500 }).catch(() => null),
    ])
    // Room IP ranges: one call per room that has some, in the picked branch / room (as the page shows them).
    let ranges: LocationsData['ranges'] = null
    if (rights.can('placement.view')) {
      const rooms = tree
        .filter((b) => !filters.branch_id || String(b.id) === filters.branch_id)
        .flatMap((b) => b.rooms.map((r) => ({ r, where: `${b.name} › ${r.name}` })))
        .filter(({ r }) => (!filters.room_id || String(r.id) === filters.room_id) && (r.ip_ranges ?? 0) > 0)
      const lists = await Promise.all(
        rooms.map(({ r, where: w }) =>
          placementApi
            .ranges(r.id)
            .then((x) => x.items.map((i) => ({ ...i, where: w })))
            .catch(() => []),
        ),
      )
      ranges = lists.flat()
    }
    return { tree, devices, servers: [...(rdp?.items ?? []), ...(plain?.items ?? [])], ranges }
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
      key: 'servers',
      title: 'Servers for each branch',
      description: 'The RDP servers and servers that serve a branch (its PCs work on them).',
      perm: 'devices.view',
      rows: (d, f) =>
        d.servers
          .filter((s) => s.serves_branch_id && (!f.branch_id || String(s.serves_branch_id) === f.branch_id))
          .sort((a, b) => `${a.serves_branch_name} ${a.hostname}`.localeCompare(`${b.serves_branch_name} ${b.hostname}`, undefined, { numeric: true })),
      fields: [
        text('branch', 'Serves', (s) => s.serves_branch_name),
        text('server', 'Server', (s) => s.hostname, { width: 'wide' }),
        status('status', 'Status', (s) => deviceStatus(s)),
        text('room', 'Default room for new clients', (s) => s.serves_room_name, { optional: true }),
        text('where', 'Server is in', (s) => where(s.branch_name, s.room_name), { optional: true }),
      ],
      empty: 'No server serves a branch yet.',
    }),
    section<LocationsData, RoomIpRange & { where: string }>({
      key: 'ip_ranges',
      title: 'Room IP ranges',
      description: 'The addresses that place a PC in its room.',
      optional: true,
      perm: 'placement.view',
      when: (d) => d.ranges !== null,
      rows: (d) => d.ranges ?? [],
      fields: [
        text('room', 'Branch › Room', (r) => r.where, { width: 'wide' }),
        mono('range', 'Range', (r) => rangeText(r)),
        text('label', 'Label', (r) => r.label || null),
        num('size', 'Addresses', (r) => r.size),
        text('by', 'Added by', (r) => r.created_by, { optional: true }),
      ],
      empty: 'No IP ranges set.',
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
      note: (d) => cutNote(d.devices.items.length, d.devices.total, 'devices', 'first', 'Pick a branch or room to export the rest.'),
      total: (d, f) => (f.q ? undefined : d.devices.total),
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
