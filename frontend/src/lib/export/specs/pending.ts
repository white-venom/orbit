// Pending devices: PCs and servers waiting for approval, devices found by the network scan (no agent), and the scan
// finds an admin chose to ignore.
import { api } from '@/lib/api'
import { matchesPending, requestedRoomText } from '@/lib/pending'
import { deviceNames } from '@/lib/setup'
import { deviceTypeLabel, isRdpOnly } from '@/lib/status'
import { KIND_LABEL, unknownDisplayName } from '@/lib/unknown-devices'
import type { DeviceSummary, IgnoredDevice } from '@/lib/types'
import { defineSpec, mono, section, text, time } from '../fields'
import { matchesText } from '../model'

interface PendingData {
  items: DeviceSummary[]
  ignored: IgnoredDevice[] | null
}

export const spec = defineSpec<PendingData>({
  page: 'pending',
  title: 'Pending devices',
  filters: [
    { key: 'q', label: 'Search', type: 'text', placeholder: 'Name, IP, user, room asked for' },
    {
      key: 'multi',
      label: 'Show',
      type: 'select',
      options: [{ value: '1', label: 'Only PCs seen from several branches' }],
      allLabel: 'All pending PCs',
    },
  ],
  load: async () => {
    const [pending, ignored] = await Promise.all([api.pending(), api.ignoredDevices().catch(() => null)])
    return { items: pending.items, ignored: ignored?.items ?? null }
  },
  sections: [
    section<PendingData, DeviceSummary>({
      key: 'devices',
      title: 'PCs and servers waiting for approval',
      description: 'Devices with the Orbit agent (or seen through RDP) that an admin has not approved yet.',
      rows: (d, f) =>
        d.items.filter((x) => x.type !== 'unknown' && (!f.multi || x.rdp_multi_branch) && matchesPending(x, f.q ?? '')),
      fields: [
        text<DeviceSummary>('name', 'Name', (x) => deviceNames(x).primary, { width: 'wide' }),
        text<DeviceSummary>('hostname', 'Windows name', (x) => x.hostname, { optional: true }),
        text<DeviceSummary>('type', 'Type', (x) => deviceTypeLabel[x.type_guess ?? x.type], { width: 'narrow' }),
        text<DeviceSummary>('agent', 'Orbit agent', (x) => (isRdpOnly(x) ? 'No (seen via RDP)' : 'Yes'), { width: 'narrow' }),
        text<DeviceSummary>('category', 'Category', (x) => x.category?.name, { optional: true }),
        mono<DeviceSummary>('ip', 'IP address', (x) => x.primary_ip),
        text<DeviceSummary>('room', 'Room it asked for', (x) => requestedRoomText(x) ?? x.placement_note, { width: 'wide' }),
        text<DeviceSummary>('user', 'User (PC helper)', (x) => x.assigned_user),
        text<DeviceSummary>('department', 'Department', (x) => x.department, { optional: true }),
        text<DeviceSummary>('asset', 'Asset tag', (x) => x.asset_tag, { optional: true }),
        text<DeviceSummary>('os', 'Windows', (x) => x.os_name, { optional: true, width: 'wide' }),
        text<DeviceSummary>('logged', 'Logged-in user', (x) => x.logged_in_user, { optional: true }),
        mono<DeviceSummary>('serial', 'Serial', (x) => x.serial, { optional: true }),
        text<DeviceSummary>('consent', 'Consent', (x) => (x.consent ? `Given by ${x.consent.by ?? 'the PC user'}` : null), { optional: true }),
        time<DeviceSummary>('requested', 'Requested', (x) => x.requested_at),
        time<DeviceSummary>('seen', 'Last seen', (x) => x.last_seen_at),
      ],
      empty: 'No PCs or servers are waiting for approval.',
    }),
    section<PendingData, DeviceSummary>({
      key: 'unknown',
      title: 'Unknown devices',
      description: 'Found by the network scan; no agent.',
      rows: (d, f) => d.items.filter((x) => x.type === 'unknown' && !f.multi && matchesPending(x, f.q ?? '')),
      fields: [
        mono<DeviceSummary>('ip', 'IP address', (x) => x.primary_ip),
        text<DeviceSummary>('name', 'Name (if known)', (x) => (x.hostname && x.hostname !== x.primary_ip ? x.hostname : null), {
          width: 'wide',
        }),
        text<DeviceSummary>('kind', 'Looks like', (x) => (x.guessed_kind ? (KIND_LABEL[x.guessed_kind] ?? 'Unknown') : null)),
        text<DeviceSummary>('shown', 'Shown as', (x) => unknownDisplayName(x), { optional: true }),
        text<DeviceSummary>('branch', 'Branch', (x) => x.branch_name),
        time<DeviceSummary>('found', 'First found', (x) => x.requested_at),
        time<DeviceSummary>('seen', 'Last seen', (x) => x.last_seen_at),
      ],
      empty: 'The network scan found no unknown devices.',
    }),
    section<PendingData, IgnoredDevice>({
      key: 'ignored',
      title: 'Ignored devices',
      description: 'Scan finds an admin hid from Pending (the scan keeps them hidden).',
      optional: true,
      when: (d) => d.ignored !== null,
      rows: (d, f) => (d.ignored ?? []).filter((x) => !f.multi && matchesText(f.q ?? '', x.hostname, x.primary_ip, x.ignored_by)),
      fields: [
        mono<IgnoredDevice>('ip', 'IP address', (x) => x.primary_ip),
        text<IgnoredDevice>('name', 'Name', (x) => (x.hostname && x.hostname !== x.primary_ip ? x.hostname : null), { width: 'wide' }),
        text<IgnoredDevice>('kind', 'Looks like', (x) => (x.guessed_kind ? (KIND_LABEL[x.guessed_kind] ?? 'Unknown') : null)),
        time<IgnoredDevice>('ignored', 'Ignored', (x) => x.ignored_at),
        text<IgnoredDevice>('by', 'By', (x) => x.ignored_by),
        time<IgnoredDevice>('seen', 'Last seen', (x) => x.last_seen_at, { optional: true }),
      ],
      empty: 'No ignored devices.',
    }),
  ],
})
