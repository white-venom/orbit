import { useNavigate } from 'react-router-dom'
import { useNetworks, useTree } from '@/lib/queries'
import { DASH } from '@/lib/format'
import type { Network } from '@/lib/types'
import { Card } from '@/components/ui/card'
import { DataTable, type Column } from '@/components/ui/data-table'
import { EmptyState, ErrorState, PageHeader } from '@/components/ui/feedback'
import { StatusBadge } from '@/components/ui/status'
import { UpBar } from '@/components/domain'

const sourceLabel: Record<Network['source'], string> = {
  firewall: 'From firewall',
  agent: 'Seen by agents',
  manual: 'Added manually',
}

export function NetworksPage() {
  const q = useNetworks()
  const tree = useTree()
  const navigate = useNavigate()
  const branchName = (id: number | null) => (id ? (tree.data?.find((b) => b.id === id)?.name ?? DASH) : DASH)

  const cols: Column<Network>[] = [
    { key: 'cidr', header: 'Network', mono: true, sort: (n) => n.cidr, cell: (n) => <span className="font-medium text-text">{n.cidr}</span> },
    { key: 'name', header: 'Name', sort: (n) => n.name, cell: (n) => n.name ?? DASH },
    { key: 'branch', header: 'Branch', sort: (n) => branchName(n.branch_id), cell: (n) => branchName(n.branch_id), hideBelow: 'md' },
    { key: 'gw', header: 'Gateway', mono: true, cell: (n) => n.gateway ?? DASH, hideBelow: 'md' },
    { key: 'vlan', header: 'VLAN', align: 'right', sort: (n) => n.vlan, cell: (n) => n.vlan ?? DASH, hideBelow: 'lg' },
    {
      key: 'src',
      header: 'Source',
      sort: (n) => n.source,
      cell: (n) => <StatusBadge status={{ kind: n.source === 'manual' ? 'unknown' : 'info', label: sourceLabel[n.source] }} />,
      hideBelow: 'lg',
    },
    {
      key: 'devices',
      header: 'Devices online',
      sort: (n) => n.devices_total,
      cell: (n) => <UpBar online={n.devices_online} total={n.devices_total} className="w-44" />,
    },
  ]

  return (
    <div className="mx-auto max-w-[1600px]">
      <PageHeader
        title="Networks"
        description="Office ke saare subnets / IP ranges — firewalls aur agents se apne aap milte hain."
      />
      <Card>
        {q.isError && !q.data ? (
          <ErrorState error={q.error} onRetry={() => void q.refetch()} />
        ) : (
          <DataTable
            caption="Networks"
            rows={q.data?.items}
            loading={q.isLoading}
            columns={cols}
            rowKey={(n) => n.id}
            onRowClick={(n) => navigate(`/devices?q=${encodeURIComponent(n.cidr.split('/')[0].split('.').slice(0, 3).join('.') + '.')}`)}
            initialSort={{ key: 'cidr', dir: 'asc' }}
            empty={<EmptyState title="Abhi koi network nahi mila">Firewall connect hone ke baad saare subnets yahan aa jayenge.</EmptyState>}
          />
        )}
      </Card>
    </div>
  )
}
