import { useMemo, useState, type ReactNode } from 'react'
import { Link, useNavigate, useSearchParams } from 'react-router-dom'
import { Copy, Info, Plus, Search, SlidersHorizontal, X } from 'lucide-react'
import { useDevices, useTree } from '@/lib/queries'
import { NO_CATEGORY_LABEL, readCategoryFilter, useCategories } from '@/lib/categories'
import { useAuth } from '@/lib/auth'
import { cn } from '@/lib/utils'
import { formatBps, formatBytesGb, formatDuration, relativeTime, absoluteTime, DASH, ipSortKey } from '@/lib/format'
import { deviceStatus, internetView, isRdpOnly, LAN_ONLY_EXPECTED_HINT, deviceTypeLabel } from '@/lib/status'
import { notReportedHint, notReportedLabel, readNotReported } from '@/lib/security'
import {
  ACTIVATION_FILTERS,
  ACTIVATION_RANK,
  activationStatus,
  agentVersionOptions,
  matchesAgentFilter,
  NO_AGENT_FILTER,
  readAgentFilter,
  ANTIVIRUS_FILTERS,
  ANTIVIRUS_RANK,
  antivirusListStatus,
  antivirusListText,
  AV_RISK_FILTERS,
  readAvRiskFilter,
  specsSortKey,
  brandLabel,
  columnChoice,
  COLUMNS_STORAGE_KEY,
  cpuLabel,
  formatRam,
  formatStorage,
  hasMultipleMonitors,
  MONITOR_FILTERS,
  readActivationFilter,
  readAntivirusFilter,
  readMonitorsFilter,
  type ColumnEntry,
} from '@/lib/device-columns'
import type { DeviceSummary, DeviceType } from '@/lib/types'
import { Card } from '@/components/ui/card'
import { DataTable, type Column } from '@/components/ui/data-table'
import { EmptyState, ErrorState, Freshness, PageHeader, Skeleton } from '@/components/ui/feedback'
import { Input, NativeSelect } from '@/components/ui/form'
import { StatusText } from '@/components/ui/status'
import { Tooltip } from '@/components/ui/tooltip'
import { Popover } from '@/components/ui/popover'
import { Button } from '@/components/ui/button'
import { DeviceTypeIcon, Mono, NoAgentBadge } from '@/components/domain'
import { CategoryPill } from '@/components/category-pill'
import { PcUserLine } from '@/components/pc-name'
import { HierarchyTree } from '@/components/hierarchy-tree'
import { SplitView } from '@/components/layout/resizable'
import { ColumnChooser } from '@/components/column-chooser'
import { OldHelpersButton } from '@/components/old-helpers'
import { DownUp } from '@/components/data-usage'
import { DATA_TODAY_HINT, DATA_SORT_LABEL, downUpLabel, readDataSort, totalBytes } from '@/lib/data-usage'
import { ExportButton } from '@/components/export/export-button'
import { readWakeFilter, WAKE_FILTERS } from '@/lib/wake'
import { readRemoteFilter, REMOTE_FILTERS } from '@/lib/remote-link'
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
  // '' = all categories, '0' = devices without one, else a category id (GET /devices?category_id=).
  const category = readCategoryFilter(params.get('category'))
  const q = params.get('q') ?? ''
  // From the Security page's "not reported" numbers: devices whose agent hasn't sent antivirus / update status.
  const notReported = readNotReported(params.get('not_reported'))
  const antivirus = readAntivirusFilter(params.get('antivirus'))
  const avRisk = readAvRiskFilter(params.get('av_risk'))
  const activation = readActivationFilter(params.get('activation'))
  // "Remote control broken": it should work on the device but doesn't (GET /devices?remote=broken, lib/remote-link.ts).
  const remote = readRemoteFilter(params.get('remote'))
  // "2 or more monitors": applied in the browser to the loaded list (monitors_count comes with every row).
  const monitorsFilter = readMonitorsFilter(params.get('monitors'))
  // "Orbit agent" version (or "none"): applied in the browser too (agent_version comes with every row).
  const agentFilter = readAgentFilter(params.get('agent'))
  // From a Networks page row: devices with any IP in this network (GET /devices?network=).
  const network = params.get('network') ?? ''
  // Can Orbit wake it again after a Sleep (GET /devices?wake=yes|no|unknown; PCs and servers with the agent only).
  const wake = readWakeFilter(params.get('wake'))
  // "Top data users" (Overview link): ?sort=data_today shows the Data today column, biggest first.
  const dataSort = readDataSort(params.get('sort'))
  const filtered = !!(
    branchId ||
    roomId ||
    type ||
    online ||
    internet ||
    category ||
    q ||
    notReported ||
    antivirus ||
    avRisk ||
    activation ||
    remote ||
    monitorsFilter ||
    agentFilter ||
    network ||
    wake
  )

  // Optional columns: remembered per browser; the default is the compact set from the registry.
  const [shownCols, setShownCols] = useState<string[]>(choice.load)
  function chooseColumns(next: string[]) {
    setShownCols(next)
    choice.save(next)
  }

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
  const categories = useCategories()
  const devices = useDevices({
    branch_id: branchId,
    room_id: roomId,
    type,
    online,
    internet,
    category_id: category,
    q,
    not_reported: notReported,
    antivirus,
    av_risk: avRisk,
    activation,
    remote,
    network,
    wake,
    sort: dataSort,
    limit: 500,
  })
  const rows = useMemo(
    () =>
      monitorsFilter || agentFilter
        ? devices.data?.items.filter((d) => (!monitorsFilter || hasMultipleMonitors(d)) && matchesAgentFilter(d, agentFilter))
        : devices.data?.items,
    [devices.data, monitorsFilter, agentFilter],
  )
  const agentOptions = useMemo(() => agentVersionOptions(devices.data?.items ?? []), [devices.data])

  // The filters kept behind "More filters" (same labels, same URL parameters as before).
  type Opt = { value: string; label: string }
  const fromList = (list: readonly Opt[]): Opt[] => list.map((f) => ({ value: f.value, label: f.label }))
  const moreFilters: { key: string; label: string; value: string; options: Opt[] }[] = [
    {
      key: 'category',
      label: 'Category',
      value: String(category ?? ''),
      options: [
        { value: '', label: 'All categories' },
        { value: '0', label: NO_CATEGORY_LABEL },
        ...(categories.data?.items ?? []).map((c) => ({ value: String(c.id), label: c.name })),
      ],
    },
    { key: 'antivirus', label: 'Antivirus', value: String(antivirus ?? ''), options: [{ value: '', label: 'Any antivirus' }, ...fromList(ANTIVIRUS_FILTERS)] },
    { key: 'av_risk', label: 'May block Orbit', value: String(avRisk ?? ''), options: [{ value: '', label: 'Any (antivirus)' }, ...fromList(AV_RISK_FILTERS)] },
    {
      key: 'activation',
      label: 'Windows activation',
      value: String(activation ?? ''),
      options: [{ value: '', label: 'Any Windows activation' }, ...fromList(ACTIVATION_FILTERS)],
    },
    { key: 'remote', label: 'Remote control', value: String(remote ?? ''), options: [{ value: '', label: 'Any remote control' }, ...fromList(REMOTE_FILTERS)] },
    {
      key: 'monitors',
      label: 'Monitors',
      value: String(monitorsFilter ?? ''),
      options: [{ value: '', label: 'Any number of monitors' }, ...fromList(MONITOR_FILTERS)],
    },
    { key: 'wake', label: 'Wake from sleep', value: String(wake ?? ''), options: [{ value: '', label: 'Any wake from sleep' }, ...fromList(WAKE_FILTERS)] },
    {
      key: 'agent',
      label: 'Orbit agent version',
      value: String(agentFilter ?? ''),
      options: [
        { value: '', label: 'Any Orbit agent' },
        ...(agentFilter && agentFilter !== NO_AGENT_FILTER && !agentOptions.includes(agentFilter)
          ? [{ value: agentFilter, label: `Orbit agent ${agentFilter}` }]
          : []),
        ...agentOptions.map((v) => ({ value: v, label: `Orbit agent ${v}` })),
        { value: NO_AGENT_FILTER, label: 'No Orbit agent' },
      ],
    },
  ]
  const moreActive = moreFilters.filter((f) => f.value !== '')

  // Picked columns show at every width (the table scrolls sideways in its card, the hostname stays pinned);
  // the default set hides its less important columns on small screens. Status always hides on phones,
  // where the hostname cell shows it. The type is a small line under the hostname unless its column is picked.
  const custom = !choice.isDefault(shownCols)
  const columns = useMemo<Column<DeviceSummary>[]>(() => {
    const typeColumn = shownCols.includes('type')
    return DEVICE_COLUMNS.filter((c) => c.always || shownCols.includes(c.key) || (dataSort && c.key === 'data')).map((c) => {
      if (c.key === 'hostname' && typeColumn) return { ...c, cell: (d: DeviceSummary) => <HostnameCell d={d} withType={false} /> }
      // A picked set scrolls sideways anyway: every column keeps its natural width there.
      return custom && !c.always ? { ...c, hideBelow: undefined, fill: undefined } : c
    })
  }, [shownCols, custom, dataSort])

  return (
    <div className="mx-auto max-w-[1600px]">
      <PageHeader
        title="Devices"
        description="All PCs, servers and network devices, grouped by branch and room."
        actions={
          <>
            <Freshness asOf={devices.data?.as_of} onRefresh={() => void devices.refetch()} refreshing={devices.isFetching} />
            <ExportButton page="devices" params={Object.fromEntries(params)} />
            {/* Request 119: one PC known several times (scan, Remote Desktop, PC Helper). */}
            <Button icon={<Copy />} onClick={() => navigate('/devices-duplicates')}>
              Duplicates
            </Button>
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
          {/* Filters: the three everyday ones stay in the bar; the rest sit in "More filters" (one click). A filter that is
              switched on shows as a chip below, so it is never hidden. */}
          <div className="flex flex-wrap items-center gap-2 px-3 pb-2 pt-3">
            <div className="relative min-w-[200px] flex-[2_1_14rem]">
              <Search className="pointer-events-none absolute left-2.5 top-1/2 size-4 -translate-y-1/2 text-subtle" aria-hidden />
              <Input
                aria-label="Search devices"
                placeholder="Hostname, IP, serial or user…"
                className="pl-8 max-sm:h-11"
                value={q}
                onChange={(e) => set('q', e.target.value)}
              />
            </div>
            <NativeSelect aria-label="Type" className="min-w-0 flex-[1_1_8rem] max-sm:h-11 sm:w-40 sm:flex-none" value={type} onChange={(e) => set('type', e.target.value)}>
              <option value="">All types</option>
              {TYPES.map((t) => (
                <option key={t} value={t}>
                  {deviceTypeLabel[t]}
                </option>
              ))}
            </NativeSelect>
            <NativeSelect aria-label="Status" className="min-w-0 flex-[1_1_8rem] max-sm:h-11 sm:w-32 sm:flex-none" value={online} onChange={(e) => set('online', e.target.value)}>
              <option value="">Any status</option>
              <option value="online">Online</option>
              <option value="offline">Offline</option>
              <option value="unknown">Unknown</option>
            </NativeSelect>
            <NativeSelect aria-label="Internet" className="min-w-0 flex-[1_1_8rem] max-sm:h-11 sm:w-40 sm:flex-none" value={internet} onChange={(e) => set('internet', e.target.value)}>
              <option value="">Any internet</option>
              <option value="internet_ok">Internet OK</option>
              <option value="lan_only">LAN only</option>
              <option value="lan_only_expected">LAN only (expected)</option>
              <option value="offline">Offline</option>
              <option value="unknown">Unknown</option>
            </NativeSelect>
            <Popover
              title="More filters"
              className="w-72 max-h-[min(32rem,var(--radix-popover-content-available-height))]"
              trigger={
                <Button size="sm" variant="secondary" icon={<SlidersHorizontal />} className="max-sm:h-11">
                  More filters
                  {moreActive.length > 0 ? (
                    <span className="rounded-full bg-primary px-1.5 text-xs font-medium tabular-nums text-on-primary">{moreActive.length}</span>
                  ) : null}
                </Button>
              }
            >
              <div className="flex flex-col gap-3 p-3">
                {moreFilters.map((f) => (
                  <label key={f.key} className="flex flex-col gap-1">
                    <span className="text-xs text-muted">{f.label}</span>
                    <NativeSelect aria-label={f.label} className="max-sm:h-11" value={f.value} onChange={(e) => set(f.key, e.target.value)}>
                      {f.options.map((o) => (
                        <option key={o.value} value={o.value}>
                          {o.label}
                        </option>
                      ))}
                    </NativeSelect>
                  </label>
                ))}
              </div>
            </Popover>
          </div>
          <div className="flex flex-wrap items-center gap-2 border-b border-border px-3 pb-2">
            <span className="text-xs text-subtle">
              {devices.data ? `${monitorsFilter || agentFilter ? (rows?.length ?? 0) : devices.data.total} devices` : null}
            </span>
            {moreActive.map((f) => (
              <Button key={f.key} size="sm" variant="secondary" icon={<X />} onClick={() => set(f.key, null)}>
                <span className="sr-only">Clear filter: </span>
                {f.label}: {f.options.find((o) => o.value === f.value)?.label ?? f.value}
              </Button>
            ))}
            {notReported ? (
              <Button size="sm" variant="secondary" icon={<X />} onClick={() => set('not_reported', null)}>
                <span className="sr-only">Clear filter: </span>
                {notReportedLabel[notReported]}
              </Button>
            ) : null}
            {network ? (
              <Button size="sm" variant="secondary" icon={<X />} onClick={() => set('network', null)}>
                <span className="sr-only">Clear filter: </span>
                Network: <span className="font-mono text-[12.5px]">{network}</span>
              </Button>
            ) : null}
            {dataSort ? (
              <Button size="sm" variant="secondary" icon={<X />} onClick={() => set('sort', null)}>
                <span className="sr-only">Clear sort: </span>
                {DATA_SORT_LABEL}
              </Button>
            ) : null}
            <div className="ml-auto flex flex-wrap items-center gap-2">
              <OldHelpersButton />
              <ColumnChooser
                columns={DEVICE_COLUMNS}
                visible={shownCols}
                isDefault={!custom}
                onChange={(key, on) => chooseColumns(choice.toggle(shownCols, key, on))}
                onShowAll={() => chooseColumns(choice.all)}
                onReset={() => chooseColumns(choice.defaults)}
              />
            </div>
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
          {dataSort ? (
            <p className="flex items-start gap-2 border-b border-border px-3 py-2 text-sm text-muted">
              <Info className="mt-0.5 size-4 shrink-0 text-subtle" aria-hidden />
              <span>
                {DATA_TODAY_HINT} Per-site internet use:{' '}
                <Link to="/usage" className="font-medium text-link hover:underline">
                  Internet usage
                </Link>
              </span>
            </p>
          ) : null}
          {devices.isError && !devices.data ? (
            <ErrorState error={devices.error} onRetry={() => void devices.refetch()} />
          ) : (
            <DataTable
              // A new sort preset from the URL starts the table on it (initialSort is read once).
              key={dataSort || 'default'}
              caption="Devices"
              rows={rows}
              loading={devices.isLoading}
              columns={columns}
              rowKey={(d) => d.id}
              onRowClick={(d) => navigate(`/devices/${d.id}`)}
              initialSort={dataSort ? { key: 'data', dir: 'desc' } : { key: 'hostname', dir: 'asc' }}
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

/** One column of the Devices table: the table column plus what the "Columns" menu needs. */
type DeviceColumn = Column<DeviceSummary> & ColumnEntry

/**
 * Column registry of the Devices table, in table order. The table, the "Columns" menu, the saved choice and
 * sorting (in the browser) all come from it: to add a column, add one entry here.
 * - `always`: can't be hidden (Hostname, Status).
 * - `defaultVisible`: in the compact default set, which fits at 1440 px with the sidebar and the branch tree
 *   open, also with long real names and a classic 15 px scrollbar. Every other column is one tick away in "Columns".
 * - `hideBelow` applies to the default set only; columns a user picks show at every width.
 */
const DEVICE_COLUMNS: DeviceColumn[] = [
  {
    key: 'hostname',
    header: 'Hostname',
    label: 'Hostname',
    always: true,
    sticky: true, // rows stay identifiable when the table scrolls sideways
    sort: (d) => d.hostname,
    cell: (d) => <HostnameCell d={d} withType />,
  },
  {
    key: 'online',
    header: 'Status',
    label: 'Status',
    always: true,
    sort: (d) => (d.state === 'retired' ? 'retired' : d.online),
    cell: (d) => <StatusText status={deviceStatus(d)} />,
    hideBelow: 'sm',
  },
  {
    // Not in the default set: the type is the line under the hostname there (it keeps the table in its card).
    key: 'type',
    header: 'Type',
    label: 'Type',
    sort: (d) => deviceTypeLabel[d.type],
    cell: (d) => <span className="text-muted">{deviceTypeLabel[d.type]}</span>,
    hideBelow: 'md',
  },
  {
    key: 'category',
    header: 'Category',
    label: 'Category',
    // Opt-in in the column chooser: the default set must fit 1440 px (the Category filter is always there).
    defaultVisible: false,
    sort: (d) => d.category?.name ?? '',
    cell: (d) => <CategoryPill category={d.category} />,
    hideBelow: 'lg',
  },
  {
    key: 'where',
    header: 'Branch → Room',
    label: 'Branch → Room',
    defaultVisible: true,
    // In the default set it takes the room the other columns leave (at least 120 px; cut with "…", full text on hover).
    fill: true,
    className: 'min-w-30',
    sort: (d) => `${d.branch_name ?? ''} ${d.room_name ?? ''}`,
    cell: (d) =>
      d.branch_name ? (
        <Clip text={`${d.branch_name}${d.room_name ? ` → ${d.room_name}` : ''}`} className="max-w-[12rem] text-muted">
          {d.branch_name}
          {d.room_name ? <span className="text-subtle"> → </span> : null}
          {d.room_name}
        </Clip>
      ) : (
        <span className="block truncate text-subtle">No room yet</span>
      ),
    hideBelow: 'lg',
  },
  {
    key: 'ip',
    header: 'IP',
    label: 'IP address',
    defaultVisible: true,
    mono: true,
    sort: (d) => ipSortKey(d.primary_ip),
    cell: (d) => d.primary_ip ?? DASH,
  },
  {
    key: 'internet',
    header: 'Internet',
    label: 'Internet',
    defaultVisible: true,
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
    key: 'used',
    header: 'Last used',
    label: 'Last used',
    defaultVisible: true,
    align: 'right',
    sort: (d) => (d.last_input_at ? Date.parse(d.last_input_at) : null),
    cell: (d) => (
      <Tooltip content={d.last_input_at ? absoluteTime(d.last_input_at) : 'No keyboard/mouse data'}>
        <span className="text-muted">{relativeTime(d.last_input_at)}</span>
      </Tooltip>
    ),
    hideBelow: 'md',
  },
  {
    // The Windows sign-in now; "User" is the PC helper's user below (what Orbit Setup and the device page call User).
    key: 'user',
    header: 'Logged in',
    label: 'Logged-in user',
    sort: (d) => d.logged_in_user,
    cell: (d) => (d.logged_in_user ? <Clip text={d.logged_in_user} className="max-w-[12rem]" /> : DASH),
    hideBelow: 'xl',
  },
  // What was typed in Orbit Setup (the PC helper) or on the device page: who normally uses the PC, its friendly name
  // and department (request 75). The search box matches them too (GET /devices?q=).
  {
    // In the default set from 1536 px: with real names it doesn't fit the 1440 px card next to the other default
    // columns. Below that it is one tick away in Columns ("User (from PC helper)"), and a picked column shows at every
    // width. The short header keeps it narrow.
    key: 'assigned_user',
    header: 'User',
    label: 'User (from PC helper)',
    defaultVisible: true,
    sort: (d) => d.assigned_user ?? null,
    cell: (d) => (d.assigned_user ? <Clip text={d.assigned_user} className="max-w-[10rem]" /> : DASH),
    hideBelow: '2xl',
  },
  {
    key: 'alias',
    header: 'Name (PC helper)',
    label: 'Name (from PC helper)',
    sort: (d) => d.alias ?? null,
    cell: (d) => (d.alias ? <Clip text={d.alias} className="max-w-[12rem]" /> : DASH),
    hideBelow: 'xl',
  },
  {
    key: 'department',
    header: 'Department',
    label: 'Department',
    sort: (d) => d.department ?? null,
    cell: (d) => (d.department ? <Clip text={d.department} className="max-w-[10rem]" /> : DASH),
    hideBelow: 'xl',
  },
  {
    key: 'users',
    header: 'Users',
    label: 'Users',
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
        <span className="text-muted">{d.users_count ?? DASH}</span>
      ),
    hideBelow: 'lg',
  },
  {
    key: 'net',
    header: 'Network ↓ / ↑',
    label: 'Network usage',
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
    // All traffic of the network cards today (IST), from the agent's counters (lib/data-usage.ts).
    key: 'data',
    header: 'Data today',
    label: 'Data today',
    align: 'right',
    sortDescFirst: true, // biggest users first
    sort: (d) => totalBytes(d.data_today),
    cell: (d) => (
      <span title={d.data_today ? `${downUpLabel(d.data_today)} today. ${DATA_TODAY_HINT}` : 'No data: needs the Orbit agent'}>
        <DownUp t={d.data_today} />
      </span>
    ),
  },
  {
    key: 'uptime',
    header: 'Uptime',
    label: 'Uptime',
    align: 'right',
    sort: (d) => d.uptime_seconds,
    cell: (d) => formatDuration(d.uptime_seconds),
    hideBelow: 'xl',
  },
  // Inventory columns (orbit.inventory / orbit.security).
  {
    // Request 161: CPU, RAM, main disk and OS in one line; the hover has the details. Shown from 1024 px (24 Oct: hidden on a 1280 px office screen until then).
    key: 'specs',
    header: 'PC specs',
    label: 'PC specs',
    defaultVisible: true,
    sort: (d) => specsSortKey(d),
    cell: (d) =>
      d.specs ? (
        <Clip text={d.specs.details.length ? d.specs.details.join('\n') : d.specs.line} className="max-w-[16rem]">
          {d.specs.line}
        </Clip>
      ) : (
        <Dash />
      ),
    hideBelow: 'lg',
  },
  {
    key: 'brand',
    header: 'Brand',
    label: 'Brand',
    sort: (d) => brandLabel(d.manufacturer),
    cell: (d) =>
      d.manufacturer ? (
        <Clip text={d.manufacturer} className="max-w-[9rem]">
          {brandLabel(d.manufacturer)}
        </Clip>
      ) : (
        <Dash />
      ),
  },
  {
    key: 'model',
    header: 'Model',
    label: 'Model',
    sort: (d) => d.model,
    cell: (d) => (d.model ? <Clip text={d.model} className="max-w-[12rem]" /> : <Dash />),
  },
  {
    key: 'cpu',
    header: 'Processor',
    label: 'Processor',
    sort: (d) => cpuLabel(d.cpu),
    cell: (d) =>
      d.cpu ? (
        <Clip text={d.cpu} className="max-w-[13rem]">
          {cpuLabel(d.cpu)}
        </Clip>
      ) : (
        <Dash />
      ),
  },
  {
    key: 'ram',
    header: 'RAM',
    label: 'RAM',
    align: 'right',
    sort: (d) => d.ram_gb,
    cell: (d) => (d.ram_gb != null ? formatRam(d.ram_gb) : <Dash />),
  },
  {
    key: 'storage',
    header: 'Storage',
    label: 'Storage',
    align: 'right',
    sort: (d) => d.storage_total_gb,
    cell: (d) =>
      d.storage_total_gb != null ? (
        <span title={formatStorage(d.storage_total_gb, d.storage_free_gb)}>
          {formatBytesGb(d.storage_total_gb)}
          {d.storage_free_gb != null ? <span className="text-muted"> · {formatBytesGb(d.storage_free_gb)} free</span> : null}
        </span>
      ) : (
        <Dash />
      ),
  },
  {
    // EDID count of the connected monitors, else the most screens a session reports (trading desks: 2 to 6).
    key: 'monitors',
    header: 'Monitors',
    label: 'Monitors',
    align: 'right',
    sortDescFirst: true, // desks with the most screens first
    sort: (d) => d.monitors_count,
    cell: (d) => (d.monitors_count != null ? d.monitors_count : <Dash />),
  },
  {
    // Request 161: the product name and its status (On / Off / Out of date / May block Orbit). Shown from 1024 px.
    key: 'antivirus',
    header: 'Antivirus',
    label: 'Antivirus',
    defaultVisible: true,
    sort: (d) => (d.antivirus ? ANTIVIRUS_RANK[d.antivirus.state] : null),
    cell: (d) =>
      d.antivirus ? (
        <span className="flex min-w-0 flex-col leading-tight" title={antivirusListText(d.antivirus)}>
          {d.antivirus.name ? <Clip text={d.antivirus.name} className="max-w-[10rem]" /> : null}
          <span className="inline-flex">
            <StatusText status={antivirusListStatus(d.antivirus)} />
          </span>
        </span>
      ) : (
        <Dash />
      ),
    hideBelow: 'lg',
  },
  {
    key: 'activation',
    header: 'Windows activation',
    label: 'Windows activation',
    sort: (d) => (d.windows_activation ? ACTIVATION_RANK[d.windows_activation.status] : null),
    cell: (d) =>
      d.windows_activation ? (
        <span className="inline-flex items-center gap-1.5">
          <StatusText status={activationStatus[d.windows_activation.status]} />
          {d.windows_activation.channel ? <span className="text-subtle">· {d.windows_activation.channel}</span> : null}
        </span>
      ) : d.antivirus ? (
        // A Windows PC with the agent (it has an antivirus state) whose agent predates the activation check.
        <StatusText status={{ kind: 'unknown', label: 'Activation not reported' }} />
      ) : (
        <Dash />
      ),
  },
  {
    // The Orbit agent's version (T1b): which PCs still run an old one. The "Any Orbit agent" filter picks one version.
    key: 'agent',
    header: 'Orbit agent',
    label: 'Orbit agent version',
    mono: true,
    sort: (d) => (d.agent_version ? d.agent_version.split('.').map((n) => n.padStart(6, '0')).join('.') : null),
    cell: (d) => d.agent_version ?? <Dash />,
  },
]

const choice = columnChoice(COLUMNS_STORAGE_KEY, DEVICE_COLUMNS)

/** Hostname with its type icon and, as a small second line, the type in words (unless the Type column is shown). */
function HostnameCell({ d, withType }: { d: DeviceSummary; withType: boolean }) {
  return (
    <span className="flex items-center gap-2">
      <DeviceTypeIcon type={d.type} />
      <span className="flex min-w-0 flex-col leading-tight">
        <span className="flex items-center gap-2">
          <Clip text={d.hostname} className="max-w-[13rem]">
            <Mono className="font-medium text-text">{d.hostname}</Mono>
          </Clip>
          {/* Icon only here (the full badge is on the device page), so the default columns fit at 1440 px. */}
          {isRdpOnly(d) ? <NoAgentBadge compact /> : null}
          {/* Phones hide the Status column: the state shows next to the name instead. */}
          <span className="sm:hidden">
            <StatusText status={deviceStatus(d)} />
          </span>
        </span>
        <PcUserLine user={d.user_name} />
        {withType ? <span className="text-xs text-subtle">{deviceTypeLabel[d.type]}</span> : null}
      </span>
    </span>
  )
}

/** An empty cell: not reported, or not collected for this kind of device. */
function Dash() {
  return <span className="text-subtle">{DASH}</span>
}

/** Cuts long text with "…"; the full text is in the title (hover) and stays in the page for screen readers. */
function Clip({ text, className, children }: { text: string; className?: string; children?: ReactNode }) {
  return (
    <span className={cn('block truncate', className)} title={text}>
      {children ?? text}
    </span>
  )
}
