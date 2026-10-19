import { useState } from 'react'
import { useNavigate, useSearchParams } from 'react-router-dom'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { AlertTriangle, Pencil, Plus, Trash2 } from 'lucide-react'
import { useNetworks, useTree } from '@/lib/queries'
import { api } from '@/lib/api'
import { useAuth } from '@/lib/auth'
import { DASH, formatNumber, ipSortKey } from '@/lib/format'
import { plural } from '@/lib/locations'
import { PURPOSES, purposeHint, purposeLabel, purposeNudge, purposeStatus } from '@/lib/networks'
import type { Network, NetworkPurpose, PurposeUsage } from '@/lib/types'
import { Card, CardHeader } from '@/components/ui/card'
import { DataTable, type Column } from '@/components/ui/data-table'
import { EmptyState, ErrorState, Freshness, PageHeader } from '@/components/ui/feedback'
import { NativeSelect } from '@/components/ui/form'
import { StatusBadge } from '@/components/ui/status'
import { Tooltip } from '@/components/ui/tooltip'
import { useToast } from '@/components/ui/toast'
import { Button } from '@/components/ui/button'
import { UpBar } from '@/components/domain'
import { ExportButton } from '@/components/export/export-button'
import { NetworkDialog, RemoveNetworkDialog } from './network-dialog'

const sourceLabel: Record<Network['source'], string> = {
  firewall: 'From firewall',
  agent: 'Seen by agents',
  manual: 'Added manually',
}

/** "Where networks are used": one small tile per purpose in use (networks and distinct devices). */
function PurposeUsageCard({ usage, onPick, active }: { usage: PurposeUsage[]; onPick: (p: NetworkPurpose) => void; active: string }) {
  if (usage.length === 0) return null
  return (
    <Card className="mb-6">
      <CardHeader
        title="Where networks are used"
        description="Devices only on trading networks are not expected to reach the internet, so their “LAN only” is normal."
      />
      {/* Tiles sit in a wrapping row: no empty grid cells after the last tile. */}
      <ul className="flex flex-wrap gap-3 p-4" aria-label="Devices per network purpose">
        {usage.map((u) => (
          <li key={u.purpose} className="min-w-[152px] max-sm:flex-1">
            <button
              type="button"
              onClick={() => onPick(u.purpose)}
              aria-pressed={active === u.purpose}
              title={purposeHint[u.purpose]}
              className="flex w-full flex-col items-start gap-1 rounded-md border border-transparent bg-surface-2/60 px-4 py-3 text-left hover:bg-surface-2 aria-pressed:border-border-strong aria-pressed:bg-surface-2"
            >
              <StatusBadge status={purposeStatus(u.purpose)} />
              <span className="text-sm">
                <span className="font-semibold tabular-nums">{formatNumber(u.devices)}</span>{' '}
                <span className="text-muted">{u.devices === 1 ? 'device' : 'devices'}</span>
              </span>
              <span className="text-xs text-subtle">
                {plural(u.networks, 'network')} · {formatNumber(u.devices_online)} online
              </span>
            </button>
          </li>
        ))}
      </ul>
    </Card>
  )
}

export function NetworksPage() {
  const q = useNetworks()
  const tree = useTree()
  const navigate = useNavigate()
  const { can } = useAuth()
  const canManage = can('devices.manage')
  const qc = useQueryClient()
  const toast = useToast()
  const [params, setParams] = useSearchParams()
  const [editing, setEditing] = useState<Network | 'new' | null>(null)
  const [removing, setRemoving] = useState<Network | null>(null)
  const purpose = params.get('purpose') ?? ''
  const branchName = (id: number | null) => (id ? (tree.data?.find((b) => b.id === id)?.name ?? DASH) : 'No branch')

  const setPurposeFilter = (p: string) => {
    const next = new URLSearchParams(window.location.search)
    if (p) next.set('purpose', p)
    else next.delete('purpose')
    setParams(next, { replace: true })
  }

  const save = useMutation({
    mutationFn: ({ id, purpose }: { id: number; purpose: NetworkPurpose; cidr: string }) => api.updateNetwork(id, { purpose }),
    onSuccess: (n, v) => {
      toast.success(`${v.cidr} is now: ${purposeLabel[n.purpose]}`)
      void qc.invalidateQueries({ queryKey: ['networks'] })
      void qc.invalidateQueries({ queryKey: ['devices'] })
      void qc.invalidateQueries({ queryKey: ['overview'] })
    },
    onError: (e) => toast.error(e instanceof Error ? e.message : 'Could not change the purpose'),
  })

  const cols: Column<Network>[] = [
    {
      key: 'cidr',
      header: 'Network',
      mono: true,
      sort: (n) => ipSortKey(n.cidr),
      cell: (n) => (
        <span className="flex flex-col">
          <span className="font-medium text-text">{n.cidr}</span>
          {/* Phones: the Name column is hidden, the name goes under the address. */}
          {n.name ? <span className="max-w-40 truncate font-sans text-xs text-subtle sm:hidden">{n.name}</span> : null}
        </span>
      ),
    },
    { key: 'name', header: 'Name', sort: (n) => n.name, cell: (n) => n.name ?? DASH, hideBelow: 'sm' },
    {
      key: 'purpose',
      header: 'Purpose',
      sort: (n) => purposeLabel[n.purpose],
      cell: (n) => {
        const nudge = purposeNudge(n)
        return (
          <span className="flex flex-col items-start gap-1">
            {canManage ? (
              <NativeSelect
                aria-label={`Purpose of ${n.cidr}`}
                className="h-7 w-40 text-sm"
                value={n.purpose}
                disabled={save.isPending && save.variables?.id === n.id}
                onClick={(e) => e.stopPropagation()}
                onKeyDown={(e) => e.stopPropagation()}
                onChange={(e) => save.mutate({ id: n.id, purpose: e.target.value as NetworkPurpose, cidr: n.cidr })}
              >
                {PURPOSES.map((p) => (
                  <option key={p} value={p}>
                    {purposeLabel[p]}
                  </option>
                ))}
              </NativeSelect>
            ) : (
              <Tooltip content={purposeHint[n.purpose]}>
                <span className="inline-flex">
                  <StatusBadge status={purposeStatus(n.purpose)} />
                </span>
              </Tooltip>
            )}
            {nudge ? (
              // As wide as the select above it, wrapping: it never widens the column past a phone's edge.
              <span className="flex w-40 items-start gap-1 whitespace-normal text-xs text-warn">
                <AlertTriangle className="mt-px size-3.5 shrink-0" aria-hidden />
                {nudge}
              </span>
            ) : null}
          </span>
        )
      },
    },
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
      cell: (n) => <UpBar online={n.devices_online} total={n.devices_total} className="w-32" />,
    },
    ...(canManage
      ? [
          {
            key: 'actions',
            header: <span className="sr-only">Actions</span>,
            align: 'right' as const,
            cell: (n: Network) => (
              // Buttons sit inside a clickable row: keep their clicks and keys from opening the device list.
              // Icon buttons (named, with a tooltip, like Locations) so the table fits its card at 1440 px.
              <span className="inline-flex gap-1" onClick={(e) => e.stopPropagation()} onKeyDown={(e) => e.stopPropagation()}>
                <Tooltip content="Edit">
                  <Button size="icon-sm" variant="ghost" aria-label={`Edit ${n.cidr}`} onClick={() => setEditing(n)}>
                    <Pencil />
                  </Button>
                </Tooltip>
                <Tooltip content="Remove">
                  <Button size="icon-sm" variant="ghost" aria-label={`Remove ${n.cidr}`} onClick={() => setRemoving(n)}>
                    <Trash2 />
                  </Button>
                </Tooltip>
              </span>
            ),
          },
        ]
      : []),
  ]

  const rows = q.data?.items.filter((n) => !purpose || n.purpose === purpose)

  return (
    <div className="mx-auto max-w-[1600px]">
      <PageHeader
        title="Networks"
        description="All office subnets and IP ranges, discovered automatically from firewalls and agents. Set each network's purpose so Orbit knows where internet is expected. Click a row to see its devices."
        actions={
          <>
            {/* The list has no server time: when it was last loaded, like "Updated" on the other pages. */}
            <Freshness
              asOf={q.data ? new Date(q.dataUpdatedAt).toISOString() : undefined}
              onRefresh={() => void q.refetch()}
              refreshing={q.isFetching}
            />
            <ExportButton page="networks" params={{ purpose }} />
            {canManage ? (
              <Button variant="primary" icon={<Plus />} onClick={() => setEditing('new')}>
                Add network
              </Button>
            ) : null}
          </>
        }
      />
      {q.data?.purposes ? (
        <PurposeUsageCard usage={q.data.purposes} active={purpose} onPick={(p) => setPurposeFilter(purpose === p ? '' : p)} />
      ) : null}
      <Card>
        <div className="flex flex-wrap items-center gap-2 border-b border-border p-3">
          <NativeSelect aria-label="Purpose" className="w-48" value={purpose} onChange={(e) => setPurposeFilter(e.target.value)}>
            <option value="">All purposes</option>
            {PURPOSES.map((p) => (
              <option key={p} value={p}>
                {purposeLabel[p]}
              </option>
            ))}
          </NativeSelect>
          <span className="ml-auto text-xs text-subtle">{rows ? plural(rows.length, 'network') : null}</span>
        </div>
        {q.isError && !q.data ? (
          <ErrorState error={q.error} onRetry={() => void q.refetch()} />
        ) : (
          <DataTable
            caption="Networks"
            rows={rows}
            loading={q.isLoading}
            columns={cols}
            rowKey={(n) => n.id}
            // Same rule as the "Devices online" count: any of a device's IPs in the network, not only its main one.
            onRowClick={(n) => navigate(`/devices?network=${encodeURIComponent(n.cidr)}`)}
            initialSort={{ key: 'cidr', dir: 'asc' }}
            empty={
              purpose ? (
                <EmptyState title={`No ${purposeLabel[purpose as NetworkPurpose] ?? ''} networks`}>
                  <button type="button" className="font-medium text-link hover:underline" onClick={() => setPurposeFilter('')}>
                    Show all networks
                  </button>
                </EmptyState>
              ) : (
                <EmptyState title="No networks found yet">
                  Subnets appear here by themselves once PCs with the Orbit agent report their IP addresses, or once a firewall
                  is connected.{canManage ? ' You can also add one with Add network.' : ''}
                </EmptyState>
              )
            }
          />
        )}
      </Card>
      {editing ? (
        <NetworkDialog
          key={editing === 'new' ? 'new' : editing.id}
          network={editing === 'new' ? null : editing}
          branches={tree.data ?? []}
          onClose={() => setEditing(null)}
        />
      ) : null}
      {removing ? <RemoveNetworkDialog key={removing.id} network={removing} onClose={() => setRemoving(null)} /> : null}
    </div>
  )
}
