import { useMemo, useState, type ReactNode } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import {
  ArrowRightLeft,
  Building2,
  Download,
  ExternalLink,
  MapPin,
  Network,
  Pencil,
  Plus,
  Search,
  Shapes,
  Trash2,
  Upload,
  Wand2,
  X,
} from 'lucide-react'
import { api } from '@/lib/api'
import { useAuth } from '@/lib/auth'
import { useDevices, useTree } from '@/lib/queries'
import { absoluteTime, relativeTime, DASH, ipSortKey } from '@/lib/format'
import { deviceStatus } from '@/lib/status'
import { canEditBranches, findRoom, ownsBranch, plural } from '@/lib/locations'
import type { Branch, DeviceSummary, Room } from '@/lib/types'
import { Card, CardHeader } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/form'
import { EmptyState, ErrorState, Freshness, PageHeader, Skeleton } from '@/components/ui/feedback'
import { DataTable, type Column } from '@/components/ui/data-table'
import { StatusBadge, StatusText } from '@/components/ui/status'
import { Tooltip } from '@/components/ui/tooltip'
import { DeviceTypeIcon, Mono } from '@/components/domain'
import { PcUserLine } from '@/components/pc-name'
import { HierarchyTree, type TreeSelection } from '@/components/hierarchy-tree'
import { BranchServersSection } from '@/components/serves-branch'
import { SplitView } from '@/components/layout/resizable'
import { RoomIpRangesDialog } from '@/components/room-ip-ranges'
import { ExportButton } from '@/components/export/export-button'
import { roomKindLabel, roomKindPhrase } from '@/lib/placement'
import {
  BranchDialog,
  ChangeTypeDialog,
  DeleteBranchDialog,
  DeleteRoomDialog,
  ImportDialog,
  MoveDevicesDialog,
  PlaceByNameDialog,
  RenameDeviceDialog,
  RoomDialog,
} from './locations-dialogs'

type Open =
  | { kind: 'branch'; branch: Branch | null }
  | { kind: 'room'; room: Room | null; branchId: number }
  | { kind: 'delete-branch'; branch: Branch }
  | { kind: 'delete-room'; branch: Branch; room: Room }
  | { kind: 'move' }
  | { kind: 'type' }
  | { kind: 'rename'; device: DeviceSummary }
  | { kind: 'place' }
  | { kind: 'import' }
  | { kind: 'ranges'; room: Room; where: string; canEdit: boolean }
  | null

/** Card header whose actions wrap under the title on narrow screens. */
function DetailHeader({ title, description, actions }: { title: ReactNode; description?: ReactNode; actions?: ReactNode }) {
  return (
    <div className="flex min-h-11 flex-wrap items-center justify-between gap-x-3 gap-y-2 border-b border-border px-4 py-2">
      <div className="min-w-0">
        <h2 className="text-md font-medium">{title}</h2>
        {description ? <p className="text-xs text-subtle">{description}</p> : null}
      </div>
      {actions ? <div className="flex flex-wrap items-center gap-2">{actions}</div> : null}
    </div>
  )
}

function downloadLayout() {
  const a = document.createElement('a')
  a.href = api.exportLayoutUrl
  a.download = ''
  document.body.appendChild(a)
  a.click()
  a.remove()
}

export function LocationsPage() {
  const { user, can } = useAuth()
  const scope = user?.scope
  const allScope = canEditBranches(scope)
  // PC placement: a room's IP ranges (editing them needs placement.manage and the whole branch, like editing the room).
  const openRanges = (b: Branch, r: Room) =>
    setOpen({ kind: 'ranges', room: r, where: `${b.name} → ${r.name}`, canEdit: can('placement.manage') && ownsBranch(scope, b.id) })
  const [params, setParams] = useSearchParams()
  const branchId = params.get('branch_id') ? Number(params.get('branch_id')) : null
  const roomId = params.get('room_id') ? Number(params.get('room_id')) : null
  const unassigned = params.get('unassigned') === '1'
  const [selected, setSelected] = useState<Set<number>>(new Set())
  const [q, setQ] = useState('')
  const [open, setOpen] = useState<Open>(null)
  const qc = useQueryClient()

  const tree = useTree()
  const branches = useMemo(() => tree.data ?? [], [tree.data])
  const devices = useDevices({ branch_id: branchId, room_id: roomId, unassigned: unassigned || undefined, limit: 500 })
  const unassignedQ = useQuery({
    queryKey: ['devices', { unassigned: true, limit: 1 }],
    queryFn: () => api.devices({ unassigned: true, limit: 1 }),
    enabled: allScope,
    refetchInterval: 30_000,
  })

  const branch = branches.find((b) => b.id === branchId) ?? null
  const room = branch?.rooms.find((r) => r.id === roomId) ?? null
  const where = unassigned ? 'Unassigned' : room && branch ? `${branch.name} → ${room.name}` : branch ? branch.name : 'All branches'

  function select(v: TreeSelection) {
    const next = new URLSearchParams()
    if (v.branchId) next.set('branch_id', String(v.branchId))
    if (v.roomId) next.set('room_id', String(v.roomId))
    if (v.unassigned) next.set('unassigned', '1')
    setParams(next, { replace: true })
    setSelected(new Set())
  }

  const rows = useMemo(() => {
    const items = devices.data?.items
    if (!items) return undefined
    const needle = q.trim().toLowerCase()
    if (!needle) return items
    return items.filter(
      (d) =>
        d.hostname.toLowerCase().includes(needle) ||
        (d.primary_ip ?? '').includes(needle) ||
        (d.logged_in_user ?? '').toLowerCase().includes(needle) ||
        (d.user_name ?? '').toLowerCase().includes(needle),
    )
  }, [devices.data, q])

  const selectedDevices = useMemo(() => (devices.data?.items ?? []).filter((d) => selected.has(d.id)), [devices.data, selected])
  const visibleIds = rows?.map((d) => d.id) ?? []
  const allSelected = visibleIds.length > 0 && visibleIds.every((id) => selected.has(id))

  function toggle(id: number) {
    setSelected((s) => {
      const n = new Set(s)
      if (n.has(id)) n.delete(id)
      else n.add(id)
      return n
    })
  }

  function refresh() {
    void qc.invalidateQueries({ queryKey: ['tree'] })
    void qc.invalidateQueries({ queryKey: ['devices'] })
    void qc.invalidateQueries({ queryKey: ['device'] })
    void qc.invalidateQueries({ queryKey: ['overview'] })
  }

  const cols: Column<DeviceSummary>[] = [
    {
      key: 'sel',
      header: (
        <input
          type="checkbox"
          aria-label="Select all devices shown"
          className="size-4 accent-[var(--primary)]"
          checked={allSelected}
          onChange={() => setSelected(allSelected ? new Set() : new Set(visibleIds))}
        />
      ),
      cell: (d) => (
        <input
          type="checkbox"
          aria-label={`Select ${d.hostname}`}
          className="size-4 accent-[var(--primary)]"
          checked={selected.has(d.id)}
          onChange={() => toggle(d.id)}
          onClick={(e) => e.stopPropagation()}
        />
      ),
    },
    {
      key: 'host',
      header: 'Hostname',
      sort: (d) => d.hostname,
      // The logged-in user is a small line under the name ("WIN-OBU4J742GQC\Pankaj" is long: cut with "…", full name
      // on hover), so the row actions stay in the card at 1440 px with the tree open.
      cell: (d) => (
        <span className="flex items-center gap-2">
          <DeviceTypeIcon type={d.type} />
          <span className="flex min-w-0 flex-col leading-tight">
            <span className="block max-w-40 truncate font-mono text-[12.5px] font-medium text-text sm:max-w-40" title={d.hostname}>
              {d.hostname}
            </span>
            <PcUserLine user={d.user_name ?? d.logged_in_user} className="sm:max-w-40" />
          </span>
        </span>
      ),
    },
    {
      key: 'online',
      header: 'Status',
      sort: (d) => (d.state === 'retired' ? 'retired' : d.online),
      cell: (d) => <StatusText status={deviceStatus(d)} />,
    },
    {
      key: 'where',
      header: 'Branch → Room',
      sort: (d) => `${d.branch_name ?? ''} ${d.room_name ?? ''}`,
      cell: (d) =>
        d.room_name ? (
          <span className="block max-w-40 truncate text-muted" title={`${d.branch_name ?? ''} → ${d.room_name}`}>
            {d.branch_name}
            <span className="text-subtle"> → </span>
            {d.room_name}
          </span>
        ) : (
          <span className="text-subtle">No room yet</span>
        ),
      hideBelow: 'lg',
    },
    { key: 'ip', header: 'IP', mono: true, sort: (d) => ipSortKey(d.primary_ip), cell: (d) => d.primary_ip ?? DASH, hideBelow: 'md' },
    {
      key: 'seen',
      header: 'Last seen',
      align: 'right',
      sort: (d) => (d.last_seen_at ? Date.parse(d.last_seen_at) : null),
      cell: (d) => (
        <Tooltip content={d.last_seen_at ? absoluteTime(d.last_seen_at) : 'Not seen yet'}>
          <span className="text-muted">{relativeTime(d.last_seen_at)}</span>
        </Tooltip>
      ),
      hideBelow: 'md',
    },
    {
      key: 'actions',
      header: <span className="sr-only">Actions</span>,
      align: 'right',
      cell: (d) => (
        <span className="inline-flex gap-1">
          <Tooltip content="Rename">
            <Button
              size="icon-sm"
              variant="ghost"
              aria-label={`Rename ${d.hostname}`}
              onClick={(e) => {
                e.stopPropagation()
                setOpen({ kind: 'rename', device: d })
              }}
            >
              <Pencil />
            </Button>
          </Tooltip>
          <Tooltip content="Open device">
            <Link
              to={`/devices/${d.id}`}
              aria-label={`Open ${d.hostname}`}
              onClick={(e) => e.stopPropagation()}
              className="inline-flex size-7 items-center justify-center rounded-md text-muted transition-colors duration-[120ms] hover:bg-surface-2 hover:text-text [&_svg]:size-4"
            >
              <ExternalLink />
            </Link>
          </Tooltip>
        </span>
      ),
    },
  ]

  const roomCount = branches.reduce((s, b) => s + b.rooms.length, 0)
  const deviceCount = branches.reduce((s, b) => s + b.total, 0)

  return (
    <div className="mx-auto max-w-[1600px]">
      <PageHeader
        title="Locations"
        description="Add and rename branches and rooms, and choose which device is in which room."
        actions={
          <>
            <Button icon={<Upload />} onClick={() => setOpen({ kind: 'import' })}>
              Import CSV
            </Button>
            <Button icon={<Download />} onClick={downloadLayout}>
              Download CSV
            </Button>
            <ExportButton page="locations" params={{ branch_id: branchId, room_id: roomId, unassigned: unassigned ? '1' : '', q }} />
            {allScope ? (
              <Button variant="primary" icon={<Plus />} onClick={() => setOpen({ kind: 'branch', branch: null })}>
                Add branch
              </Button>
            ) : null}
          </>
        }
      />

      <SplitView
        storageKey="locations-tree"
        panelTitle="Branches and rooms"
        defaultWidth={280}
        panel={
          tree.data ? (
            branches.length === 0 && !allScope ? (
              <p className="p-2 text-sm text-muted">No branches in your access.</p>
            ) : (
              <HierarchyTree
                branches={branches}
                value={{ branchId, roomId, unassigned }}
                onChange={select}
                showCodes
                unassignedCount={allScope ? (unassignedQ.data?.total ?? 0) : null}
              />
            )
          ) : tree.isError ? (
            <ErrorState error={tree.error} onRetry={() => void tree.refetch()} />
          ) : (
            <div className="flex flex-col gap-2 p-2">
              {Array.from({ length: 8 }).map((_, i) => (
                <Skeleton key={i} />
              ))}
            </div>
          )
        }
      >
        <div className="flex min-w-0 flex-col gap-4">
          {/* Details of the selected branch / room */}
          {branch && room ? (
            <Card>
              <DetailHeader
                title={
                  <span className="flex flex-wrap items-center gap-2">
                    <MapPin className="size-4 text-subtle" aria-hidden />
                    {branch.name} → {room.name}
                    <span className="font-mono text-xs font-normal text-muted">
                      {branch.code}-{room.code}
                    </span>
                  </span>
                }
                description={`${roomKindPhrase(room.kind)} ·${plural(room.total, 'device')} · PC names in this room start with ${branch.code}-${room.code}-`}
                actions={
                  <>
                    {/* PC placement: the room's IP ranges. */}
                    {can('placement.view') ? (
                      <Button size="sm" icon={<Network />} onClick={() => openRanges(branch, room)}>
                        {plural(room.ip_ranges ?? 0, 'IP range')}
                      </Button>
                    ) : null}
                    {ownsBranch(scope, branch.id) ? (
                      <>
                        <Button size="sm" icon={<Pencil />} onClick={() => setOpen({ kind: 'room', room, branchId: branch.id })}>
                          Edit room
                        </Button>
                        <Button size="sm" variant="danger" icon={<Trash2 />} onClick={() => setOpen({ kind: 'delete-room', branch, room })}>
                          Delete room
                        </Button>
                      </>
                    ) : null}
                  </>
                }
              />
            </Card>
          ) : branch ? (
            <>
            <Card>
              <DetailHeader
                title={
                  <span className="flex flex-wrap items-center gap-2">
                    <Building2 className="size-4 text-subtle" aria-hidden />
                    {branch.name}
                    <span className="font-mono text-xs font-normal text-muted">{branch.code}</span>
                    {branch.is_head_office ? <StatusBadge status={{ kind: 'info', label: 'Head office' }} /> : null}
                  </span>
                }
                description={`${plural(branch.rooms.length, 'room')} · ${plural(branch.total, 'device')}`}
                actions={
                  <>
                    {ownsBranch(scope, branch.id) ? (
                      <Button size="sm" icon={<Plus />} onClick={() => setOpen({ kind: 'room', room: null, branchId: branch.id })}>
                        Add room
                      </Button>
                    ) : null}
                    {allScope ? (
                      <>
                        <Button size="sm" icon={<Pencil />} onClick={() => setOpen({ kind: 'branch', branch })}>
                          Edit branch
                        </Button>
                        <Button size="sm" variant="danger" icon={<Trash2 />} onClick={() => setOpen({ kind: 'delete-branch', branch })}>
                          Delete branch
                        </Button>
                      </>
                    ) : null}
                  </>
                }
              />
              {branch.rooms.length === 0 ? (
                <EmptyState title="No rooms yet">Add a room, then move devices into it.</EmptyState>
              ) : (
                <ul className="divide-y divide-border" aria-label={`Rooms in ${branch.name}`}>
                  {branch.rooms.map((r) => (
                    <li key={r.id} className="flex min-h-10 flex-wrap items-center gap-x-3 gap-y-1 px-4 py-1.5 text-sm">
                      <button
                        type="button"
                        className="font-medium text-link hover:underline"
                        onClick={() => select({ branchId: branch.id, roomId: r.id })}
                      >
                        {r.name}
                      </button>
                      <span className="font-mono text-xs text-muted">{r.code}</span>
                      <span className="text-muted tabular-nums">{plural(r.total, 'device')}</span>
                      {r.kind && r.kind !== 'office' ? (
                        <StatusBadge status={{ kind: 'info', label: roomKindLabel(r.kind) }} />
                      ) : null}
                      {can('placement.view') ? (
                        <button
                          type="button"
                          className="rounded-sm bg-surface-2 px-1.5 text-xs text-muted hover:text-text"
                          aria-label={`IP ranges of ${r.name}: ${r.ip_ranges ?? 0}`}
                          onClick={() => openRanges(branch, r)}
                        >
                          {plural(r.ip_ranges ?? 0, 'IP range')}
                        </button>
                      ) : null}
                      {ownsBranch(scope, branch.id) ? (
                        <span className="ml-auto inline-flex gap-1">
                          <Tooltip content="Edit room">
                            <Button
                              size="icon-sm"
                              variant="ghost"
                              aria-label={`Edit room ${r.name}`}
                              onClick={() => setOpen({ kind: 'room', room: r, branchId: branch.id })}
                            >
                              <Pencil />
                            </Button>
                          </Tooltip>
                          <Tooltip content="Delete room">
                            <Button
                              size="icon-sm"
                              variant="ghost"
                              aria-label={`Delete room ${r.name}`}
                              onClick={() => setOpen({ kind: 'delete-room', branch, room: r })}
                            >
                              <Trash2 />
                            </Button>
                          </Tooltip>
                        </span>
                      ) : null}
                    </li>
                  ))}
                </ul>
              )}
            </Card>
            <BranchServersSection branch={branch} />
            </>
          ) : unassigned ? (
            <Card>
              <CardHeader
                title="Unassigned devices"
                description="Approved devices that are not in any room. Select them and use Move to room."
              />
            </Card>
          ) : (
            <div className="grid grid-cols-1 gap-4 xl:grid-cols-2">
              <Card>
                <CardHeader
                  title="All branches"
                  description={`${plural(branches.length, 'branch', 'branches')} · ${plural(roomCount, 'room')} · ${plural(deviceCount, 'device')}`}
                />
                {tree.data && branches.length === 0 ? (
                  <EmptyState
                    icon={<Building2 />}
                    title="No branches yet"
                    action={
                      allScope ? (
                        <Button variant="primary" icon={<Plus />} onClick={() => setOpen({ kind: 'branch', branch: null })}>
                          Add the first branch
                        </Button>
                      ) : undefined
                    }
                  >
                    Start with the head office, then add its rooms. Devices are then placed in rooms by name, by hand or from a
                    CSV file.
                  </EmptyState>
                ) : (
                  <p className="p-4 text-sm text-muted">
                    Pick a branch or room on the left to rename it, add rooms, or move its devices.
                  </p>
                )}
              </Card>
              <Card>
                <DetailHeader
                  title="Naming rule"
                  actions={
                    <Button size="sm" icon={<Wand2 />} onClick={() => setOpen({ kind: 'place' })}>
                      Place devices by name
                    </Button>
                  }
                />
                <div className="flex flex-col gap-2 p-4 text-sm text-muted">
                  <p>
                    A PC named <Mono className="text-text">BR1-R2-PC05</Mono> belongs in branch code{' '}
                    <Mono className="text-text">BR1</Mono>, room code <Mono className="text-text">R2</Mono>.
                  </p>
                  <p>“Place devices by name” shows what would move before anything changes.</p>
                </div>
              </Card>
            </div>
          )}

          {/* Devices in the selection */}
          <Card className="min-w-0">
            <CardHeader
              title={`Devices in ${where}`}
              description={devices.data ? plural(devices.data.total, 'device') : undefined}
              actions={<Freshness asOf={devices.data?.as_of} onRefresh={() => void devices.refetch()} refreshing={devices.isFetching} />}
            />
            <div className="flex flex-wrap items-center gap-2 border-b border-border p-3">
              <div className="relative min-w-[180px] flex-1">
                <Search className="pointer-events-none absolute left-2.5 top-1/2 size-4 -translate-y-1/2 text-subtle" aria-hidden />
                <Input
                  aria-label="Filter devices"
                  placeholder="Hostname, IP or user…"
                  className="pl-8"
                  value={q}
                  onChange={(e) => setQ(e.target.value)}
                />
              </div>
              {selected.size > 0 ? (
                <div className="flex flex-wrap items-center gap-2" role="group" aria-label="Actions for selected devices">
                  <span className="text-sm text-muted">{selected.size} selected</span>
                  <Button size="sm" variant="primary" icon={<ArrowRightLeft />} onClick={() => setOpen({ kind: 'move' })}>
                    Move to room…
                  </Button>
                  <Button size="sm" icon={<Shapes />} onClick={() => setOpen({ kind: 'type' })}>
                    Change type…
                  </Button>
                  <Button size="sm" variant="ghost" icon={<X />} onClick={() => setSelected(new Set())}>
                    Clear
                  </Button>
                </div>
              ) : (
                <span className="text-xs text-subtle">Tick devices to move them or change their type.</span>
              )}
            </div>
            {devices.isError && !devices.data ? (
              <ErrorState error={devices.error} onRetry={() => void devices.refetch()} />
            ) : (
              <DataTable
                caption={`Devices in ${where}`}
                rows={rows}
                loading={devices.isLoading}
                columns={cols}
                rowKey={(d) => d.id}
                onRowClick={(d) => toggle(d.id)}
                initialSort={{ key: 'host', dir: 'asc' }}
                empty={
                  <EmptyState title={q ? 'No devices match the filter' : 'No devices here'}>
                    {q ? 'Try another name or IP.' : unassigned ? 'Every approved device has a room.' : 'Move devices here from another room.'}
                  </EmptyState>
                }
              />
            )}
          </Card>
        </div>
      </SplitView>

      {open?.kind === 'branch' ? (
        <BranchDialog
          branch={open.branch}
          onClose={() => setOpen(null)}
          onSaved={(b) => {
            refresh()
            select({ branchId: b.id, roomId: null })
          }}
        />
      ) : null}
      {open?.kind === 'room' ? (
        <RoomDialog
          room={open.room}
          branchId={open.branchId}
          branches={branches.filter((b) => ownsBranch(scope, b.id))}
          onClose={() => setOpen(null)}
          onSaved={(r) => {
            refresh()
            select({ branchId: r.branch_id, roomId: r.id })
          }}
        />
      ) : null}
      {open?.kind === 'delete-branch' ? (
        <DeleteBranchDialog
          branch={branches.find((b) => b.id === open.branch.id) ?? open.branch}
          branches={branches}
          onClose={() => setOpen(null)}
          onChanged={refresh}
          onDeleted={() => {
            refresh()
            select({ branchId: null, roomId: null })
          }}
        />
      ) : null}
      {open?.kind === 'delete-room' ? (
        <DeleteRoomDialog
          branch={open.branch}
          room={findRoom(branches, open.room.id)?.room ?? open.room}
          branches={branches}
          onClose={() => setOpen(null)}
          onChanged={refresh}
          onDeleted={() => {
            refresh()
            select({ branchId: open.branch.id, roomId: null })
          }}
        />
      ) : null}
      {open?.kind === 'move' ? (
        <MoveDevicesDialog
          devices={selectedDevices}
          branches={branches}
          onClose={() => setOpen(null)}
          onDone={(skipped) => {
            setSelected(new Set(skipped))
            refresh()
          }}
        />
      ) : null}
      {open?.kind === 'type' ? (
        <ChangeTypeDialog
          devices={selectedDevices}
          onClose={() => setOpen(null)}
          onDone={(skipped) => {
            setSelected(new Set(skipped))
            refresh()
          }}
        />
      ) : null}
      {open?.kind === 'rename' ? <RenameDeviceDialog device={open.device} onClose={() => setOpen(null)} onDone={refresh} /> : null}
      {open?.kind === 'place' ? <PlaceByNameDialog onClose={() => setOpen(null)} onDone={refresh} /> : null}
      {open?.kind === 'import' ? <ImportDialog onClose={() => setOpen(null)} onDone={refresh} /> : null}
      {open?.kind === 'ranges' ? (
        <RoomIpRangesDialog room={open.room} where={open.where} canEdit={open.canEdit} onClose={() => setOpen(null)} />
      ) : null}
    </div>
  )
}
