import { useMemo, useState } from 'react'
import { Link, useNavigate, useSearchParams } from 'react-router-dom'
import { Info, Plus, Search, X } from 'lucide-react'
import { useDevices, useTree } from '@/lib/queries'
import { useAuth } from '@/lib/auth'
import { formatBps, formatDuration, relativeTime, absoluteTime } from '@/lib/format'
import { internetView, isRdpOnly, LAN_ONLY_EXPECTED_HINT, onlineStatus, deviceTypeLabel } from '@/lib/status'
import { notReportedHint, notReportedLabel, readNotReported } from '@/lib/security'
import type { DeviceSummary, DeviceType } from '@/lib/types'
import { Card } from '@/components/ui/card'
import { DataTable, type Column } from '@/components/ui/data-table'
import { EmptyState, ErrorState, Freshness, PageHeader, Skeleton } from '@/components/ui/feedback'
import { Input, NativeSelect } from '@/components/ui/form'
import { StatusText } from '@/components/ui/status'
import { Tooltip } from '@/components/ui/tooltip'
import { Button } from '@/components/ui/button'
import { DeviceTypeIcon, Mono, NoAgentBadge } from '@/components/domain'
import { HierarchyTree } from '@/components/hierarchy-tree'
import { SplitView } from '@/components/layout/resizable'
import { AddDeviceDialog } from './add-device-dialog'

const TYPES: DeviceType[] = ['pc', 'shared_pc', 'server', 'rdp_server', 'rdp_client', 'switch', 'printer', 'firewall', 'other', 'unknown']

export function DevicesPage() {
  const [params, setParams] = useSearchParams()
  const navigate = useNavigate()
  const { can } = useAuth()
  const [addOpen, setAddOpen] = useState(false)

  const branchId = params.get('branch_id') ? Number(params.get('branch_id')) : null
  const roomId = params.get('room_id') ? Number(params.get('room_id')) : null
  const type = params.get('type') ?? ''
  const online = params.get('online') ?? ''
  const internet = params.get('internet') ?? ''
  const q = params.get('q') ?? ''
  // From the Security page's "not reported" numbers: devices whose agent hasn't sent antivirus / update status.
  const notReported = readNotReported(params.get('not_reported'))
  const filtered = !!(branchId || roomId || type || online || internet || q || notReported)

  // Start from the live URL, not `params` from the last render: two quick changes (clear the search,
  // then pick a type) would otherwise bring back the old value, because the router re-renders later.
  const latest = () => new URLSearchParams(window.location.search)

  function set(key: string, value: string | number | null) {
    const next = latest()
    if (value === null || value === '') next.delete(key)
    else next.set(key, String(value))
    setParams(next, { replace: true })
  }

  const tree = useTree()
  const devices = useDevices({ branch_id: branchId, room_id: roomId, type, online, internet, q, not_reported: notReported, limit: 500 })

  const columns = useMemo<Column<DeviceSummary>[]>(
    () => [
      {
        key: 'hostname',
        header: 'Hostname',
        sort: (d) => d.hostname,
        cell: (d) => (
          <span className="flex items-center gap-2">
            <DeviceTypeIcon type={d.type} />
            <Mono className="font-medium text-text">{d.hostname}</Mono>
            {isRdpOnly(d) ? <NoAgentBadge /> : null}
          </span>
        ),
      },
      { key: 'online', header: 'Status', sort: (d) => d.online, cell: (d) => <StatusText status={onlineStatus[d.online]} /> },
      {
        key: 'internet',
        header: 'Internet',
        sort: (d) => internetView(d).label,
        cell: (d) =>
          d.internet === 'lan_only' && d.internet_expected === false ? (
            <Tooltip content={LAN_ONLY_EXPECTED_HINT}>
              <span className="inline-flex">
                <StatusText status={internetView(d)} />
              </span>
            </Tooltip>
          ) : (
            <StatusText status={internetView(d)} />
          ),
        hideBelow: 'md',
      },
      {
        key: 'where',
        header: 'Branch → Room',
        sort: (d) => `${d.branch_name ?? ''} ${d.room_name ?? ''}`,
        cell: (d) =>
          d.branch_name ? (
            <span className="text-muted">
              {d.branch_name}
              {d.room_name ? <span className="text-subtle"> → </span> : null}
              {d.room_name}
            </span>
          ) : (
            <span className="text-subtle">No room yet</span>
          ),
        hideBelow: 'lg',
      },
      { key: 'ip', header: 'IP', mono: true, sort: (d) => ipSortKey(d.primary_ip), cell: (d) => d.primary_ip ?? '—' },
      { key: 'user', header: 'User', sort: (d) => d.logged_in_user, cell: (d) => d.logged_in_user ?? '—', hideBelow: 'xl' },
      {
        key: 'users',
        header: 'Users',
        align: 'right',
        sort: (d) => d.users_count,
        // The number opens the device's Users tab, where every logged-in user is listed.
        cell: (d) =>
          d.users_count != null && d.users_count > 0 ? (
            <Link
              to={`/devices/${d.id}?tab=users`}
              onClick={(e) => e.stopPropagation()}
              onKeyDown={(e) => e.stopPropagation()}
              aria-label={`${d.users_count} logged-in ${d.users_count === 1 ? 'user' : 'users'} on ${d.hostname}`}
              className="text-link hover:underline"
            >
              {d.users_count}
            </Link>
          ) : (
            <span className="text-muted">{d.users_count ?? '—'}</span>
          ),
        hideBelow: 'lg',
      },
      {
        key: 'net',
        header: 'Network ↓ / ↑',
        align: 'right',
        sort: (d) => (d.rx_bps ?? 0) + (d.tx_bps ?? 0),
        cell: (d) => (
          <span className="text-muted">
            {formatBps(d.rx_bps)} <span className="text-subtle">/</span> {formatBps(d.tx_bps)}
          </span>
        ),
        hideBelow: 'lg',
      },
      {
        key: 'uptime',
        header: 'Uptime',
        align: 'right',
        sort: (d) => d.uptime_seconds,
        cell: (d) => formatDuration(d.uptime_seconds),
        hideBelow: 'xl',
      },
      {
        key: 'used',
        header: 'Last used',
        align: 'right',
        sort: (d) => (d.last_input_at ? Date.parse(d.last_input_at) : null),
        cell: (d) => (
          <Tooltip content={d.last_input_at ? absoluteTime(d.last_input_at) : 'No keyboard/mouse data'}>
            <span className="text-muted">{relativeTime(d.last_input_at)}</span>
          </Tooltip>
        ),
        hideBelow: 'md',
      },
    ],
    [],
  )

  return (
    <div className="mx-auto max-w-[1600px]">
      <PageHeader
        title="Devices"
        description="All PCs, servers and network devices, grouped by branch and room."
        actions={
          <>
            <Freshness asOf={devices.data?.as_of} onRefresh={() => void devices.refetch()} refreshing={devices.isFetching} />
            {can('devices.manage') ? (
              <Button variant="primary" icon={<Plus />} onClick={() => setAddOpen(true)}>
                Add device
              </Button>
            ) : null}
          </>
        }
      />
      <SplitView
        storageKey="devices-tree"
        panelTitle="Branches and rooms"
        panel={
          tree.data ? (
            <HierarchyTree
              branches={tree.data}
              value={{ branchId, roomId }}
              onChange={(v) => {
                const next = latest()
                if (v.branchId) next.set('branch_id', String(v.branchId))
                else next.delete('branch_id')
                if (v.roomId) next.set('room_id', String(v.roomId))
                else next.delete('room_id')
                setParams(next, { replace: true })
              }}
            />
          ) : (
            <div className="flex flex-col gap-2 p-2">
              {Array.from({ length: 8 }).map((_, i) => (
                <Skeleton key={i} />
              ))}
            </div>
          )
        }
      >
        <Card className="min-w-0">
          <div className="flex flex-wrap items-center gap-2 border-b border-border p-3">
            <div className="relative min-w-[200px] flex-1">
              <Search className="pointer-events-none absolute left-2.5 top-1/2 size-4 -translate-y-1/2 text-subtle" aria-hidden />
              <Input
                aria-label="Search devices"
                placeholder="Hostname, IP, serial or user…"
                className="pl-8"
                value={q}
                onChange={(e) => set('q', e.target.value)}
              />
            </div>
            <NativeSelect aria-label="Type" className="w-44" value={type} onChange={(e) => set('type', e.target.value)}>
              <option value="">All types</option>
              {TYPES.map((t) => (
                <option key={t} value={t}>
                  {deviceTypeLabel[t]}
                </option>
              ))}
            </NativeSelect>
            <NativeSelect aria-label="Status" className="w-36" value={online} onChange={(e) => set('online', e.target.value)}>
              <option value="">Any status</option>
              <option value="online">Online</option>
              <option value="offline">Offline</option>
              <option value="unknown">Unknown</option>
            </NativeSelect>
            <NativeSelect aria-label="Internet" className="w-48" value={internet} onChange={(e) => set('internet', e.target.value)}>
              <option value="">Any internet</option>
              <option value="internet_ok">Internet OK</option>
              <option value="lan_only">LAN only</option>
              <option value="lan_only_expected">LAN only (expected)</option>
              <option value="offline">Offline</option>
              <option value="unknown">Unknown</option>
            </NativeSelect>
            {notReported ? (
              <Button size="sm" variant="secondary" icon={<X />} onClick={() => set('not_reported', null)}>
                <span className="sr-only">Clear filter: </span>
                {notReportedLabel[notReported]}
              </Button>
            ) : null}
            <span className="ml-auto text-xs text-subtle">{devices.data ? `${devices.data.total} devices` : null}</span>
          </div>
          {notReported ? (
            <p className="flex items-start gap-2 border-b border-border px-3 py-2 text-sm text-muted">
              <Info className="mt-0.5 size-4 shrink-0 text-subtle" aria-hidden />
              <span>
                {notReportedHint[notReported]}{' '}
                <Link to="/security" className="font-medium text-link hover:underline">
                  Back to Security
                </Link>
              </span>
            </p>
          ) : null}
          {devices.isError && !devices.data ? (
            <ErrorState error={devices.error} onRetry={() => void devices.refetch()} />
          ) : (
            <DataTable
              caption="Devices"
              rows={devices.data?.items}
              loading={devices.isLoading}
              columns={columns}
              rowKey={(d) => d.id}
              onRowClick={(d) => navigate(`/devices/${d.id}`)}
              initialSort={{ key: 'hostname', dir: 'asc' }}
              empty={
                filtered ? (
                  <EmptyState title="No devices found">
                    Try changing the filters.{' '}
                    <button type="button" className="font-medium text-link hover:underline" onClick={() => setParams(new URLSearchParams(), { replace: true })}>
                      Clear all filters
                    </button>
                  </EmptyState>
                ) : (
                  <EmptyState title="No devices yet">
                    Install the Orbit agent on a PC or server: it appears under{' '}
                    <Link to="/pending" className="font-medium text-link hover:underline">
                      Pending
                    </Link>{' '}
                    within 1–2 minutes. Switches and printers can be added with Add device.
                  </EmptyState>
                )
              }
            />
          )}
        </Card>
      </SplitView>
      <AddDeviceDialog open={addOpen} onOpenChange={setAddOpen} branches={tree.data ?? []} />
    </div>
  )
}

function ipSortKey(ip: string | null): string | null {
  if (!ip) return null
  const parts = ip.split('.')
  if (parts.length !== 4) return ip
  return parts.map((p) => p.padStart(3, '0')).join('.')
}
