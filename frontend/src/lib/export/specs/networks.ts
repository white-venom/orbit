// Networks: the subnets and IP ranges, with their purpose, and the devices online per purpose.
import { api } from '@/lib/api'
import { ipSortKey } from '@/lib/format'
import { PURPOSES, purposeLabel, purposeNudge, purposeStatus } from '@/lib/networks'
import type { Branch, Network, PurposeUsage } from '@/lib/types'
import { defineSpec, mono, num, section, status, text } from '../fields'

interface NetworksData {
  networks: Network[]
  purposes: PurposeUsage[]
  branches: Branch[]
}

type NetRow = Network & { branch: string }

const sourceLabel: Record<Network['source'], string> = {
  firewall: 'From firewall',
  agent: 'Seen by agents',
  manual: 'Added manually',
}

export const spec = defineSpec<NetworksData>({
  page: 'networks',
  title: 'Networks',
  filters: [
    {
      key: 'purpose',
      label: 'Purpose',
      type: 'select',
      allLabel: 'All purposes',
      options: PURPOSES.map((p) => ({ value: p, label: purposeLabel[p] })),
    },
  ],
  load: async () => {
    const [n, branches] = await Promise.all([api.networks(), api.tree().catch(() => [] as Branch[])])
    return { networks: n.items, purposes: n.purposes ?? [], branches }
  },
  sections: [
    section<NetworksData, NetRow>({
      key: 'networks',
      title: 'Networks',
      rows: (d, f) =>
        d.networks
          .filter((n) => !f.purpose || n.purpose === f.purpose)
          .map((n) => ({ ...n, branch: n.branch_id ? (d.branches.find((b) => b.id === n.branch_id)?.name ?? '') : 'No branch' }))
          .sort((a, b) => (ipSortKey(a.cidr) ?? '').localeCompare(ipSortKey(b.cidr) ?? '')),
      fields: [
        mono('cidr', 'Network', (n) => n.cidr),
        text('name', 'Name', (n) => n.name, { width: 'wide' }),
        status('purpose', 'Purpose', (n) => purposeStatus(n.purpose)),
        text('branch', 'Branch', (n) => n.branch || null),
        mono('gateway', 'Gateway', (n) => n.gateway),
        num('vlan', 'VLAN', (n) => n.vlan, { optional: true }),
        text('source', 'Source', (n) => sourceLabel[n.source], { optional: true }),
        num('online', 'Devices online', (n) => n.devices_online),
        num('total', 'Devices total', (n) => n.devices_total),
        text('nudge', 'Note', (n) => purposeNudge(n), { optional: true, width: 'wide' }),
      ],
      empty: 'No networks match this filter.',
    }),
    section<NetworksData, PurposeUsage>({
      key: 'purposes',
      title: 'Where networks are used',
      description: 'Networks and devices per purpose.',
      rows: (d) => d.purposes,
      fields: [
        status('purpose', 'Purpose', (u) => purposeStatus(u.purpose)),
        num('networks', 'Networks', (u) => u.networks),
        num('devices', 'Devices', (u) => u.devices),
        num('online', 'Devices online', (u) => u.devices_online),
      ],
      empty: 'No purposes in use yet.',
    }),
  ],
})
