// Pick devices for a control action ("Run on…", "Install on…", power): by branch, room, device type and name.
// Lists only approved agent devices the user may manage (GET /control/devices?right=…; agentless rows are left out).
// Agent devices without a remote-control link yet are shown but can't be picked (nothing can run there).
// `os` keeps only the devices of one operating system (scripts: bash = Linux, PowerShell / cmd = Windows).
import { useMemo, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Search } from 'lucide-react'
import { controlDevices, devicesForOs, filterDevices, linkStateText, type ControlDevice, type ControlRight } from '@/lib/jobs'
import { deviceTypeLabel } from '@/lib/status'
import type { DeviceType } from '@/lib/types'
import { PcName } from '@/components/pc-name'
import { Button } from '@/components/ui/button'
import { Checkbox, Field, Input, NativeSelect } from '@/components/ui/form'
import { ErrorState, Skeleton } from '@/components/ui/feedback'

const MAX_ROWS = 300 // rows drawn at once; "select all shown" still takes every match

// Which link is off: "Remote-control link offline (the PC is on)" or "PC offline" (lib/jobs.ts).
const stateText = (d: ControlDevice): string => linkStateText(d)

function place(d: ControlDevice): string {
  if (!d.branch_name) return 'No room'
  return d.room_name ? `${d.branch_name} → ${d.room_name}` : d.branch_name
}

export function DevicePicker({
  right,
  value,
  onChange,
  label = 'Devices',
  os,
}: {
  right: ControlRight
  value: number[]
  onChange: (ids: number[]) => void
  label?: string
  os?: 'windows' | 'linux'
}) {
  const q = useQuery({ queryKey: ['control-devices', right], queryFn: () => controlDevices(right), staleTime: 30_000 })
  const [branchId, setBranchId] = useState<number | null>(null)
  const [roomId, setRoomId] = useState<number | null>(null)
  const [type, setType] = useState<DeviceType | ''>('')
  const [search, setSearch] = useState('')
  const devices = useMemo(() => devicesForOs(q.data?.items ?? [], os), [q.data, os])

  const branches = useMemo(() => {
    const m = new Map<number, string>()
    for (const d of devices) if (d.branch_id !== null && d.branch_name) m.set(d.branch_id, d.branch_name)
    return [...m.entries()].sort((a, b) => a[1].localeCompare(b[1]))
  }, [devices])
  const rooms = useMemo(() => {
    const m = new Map<number, string>()
    for (const d of devices)
      if (d.room_id !== null && d.room_name && (branchId === null || d.branch_id === branchId))
        m.set(d.room_id, branchId === null ? `${d.branch_name} → ${d.room_name}` : d.room_name)
    return [...m.entries()].sort((a, b) => a[1].localeCompare(b[1]))
  }, [devices, branchId])
  const types = useMemo(() => [...new Set(devices.map((d) => d.type))].sort(), [devices])

  const shown = useMemo(() => filterDevices(devices, { branchId, roomId, type, search }), [devices, branchId, roomId, type, search])
  const selectable = shown.filter((d) => d.linked)
  const chosen = new Set(value)
  const offlineChosen = devices.filter((d) => chosen.has(d.id) && d.linked && !d.online).length

  const toggle = (id: number, on: boolean) => onChange(on ? [...new Set([...value, id])] : value.filter((x) => x !== id))
  const selectShown = () => onChange([...new Set([...value, ...selectable.map((d) => d.id)])])

  if (q.isError) return <ErrorState error={q.error} onRetry={() => void q.refetch()} />

  return (
    <div className="flex flex-col gap-3">
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
        <Field label="Branch">
          {(p) => (
            <NativeSelect
              {...p}
              value={branchId ?? ''}
              onChange={(e) => {
                setBranchId(e.target.value ? Number(e.target.value) : null)
                setRoomId(null)
              }}
            >
              <option value="">All branches</option>
              {branches.map(([id, name]) => (
                <option key={id} value={id}>
                  {name}
                </option>
              ))}
            </NativeSelect>
          )}
        </Field>
        <Field label="Room">
          {(p) => (
            <NativeSelect {...p} value={roomId ?? ''} onChange={(e) => setRoomId(e.target.value ? Number(e.target.value) : null)}>
              <option value="">All rooms</option>
              {rooms.map(([id, name]) => (
                <option key={id} value={id}>
                  {name}
                </option>
              ))}
            </NativeSelect>
          )}
        </Field>
        <Field label="Device type">
          {(p) => (
            <NativeSelect {...p} value={type} onChange={(e) => setType(e.target.value as DeviceType | '')}>
              <option value="">All types</option>
              {types.map((t) => (
                <option key={t} value={t}>
                  {deviceTypeLabel[t]}
                </option>
              ))}
            </NativeSelect>
          )}
        </Field>
        <Field label="Find by name">
          {(p) => (
            <div className="relative">
              <Search className="pointer-events-none absolute left-2.5 top-1/2 size-4 -translate-y-1/2 text-subtle" aria-hidden />
              <Input {...p} className="pl-8" placeholder="Device, user or room name" value={search} onChange={(e) => setSearch(e.target.value)} />
            </div>
          )}
        </Field>
      </div>

      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-sm text-muted">
          {q.isLoading ? 'Loading devices…' : `${shown.length} of ${devices.length} ${devices.length === 1 ? 'device' : 'devices'} shown`}
        </p>
        <div className="flex gap-2">
          <Button size="sm" onClick={selectShown} disabled={selectable.length === 0}>
            Select all shown
          </Button>
          <Button size="sm" variant="ghost" onClick={() => onChange([])} disabled={value.length === 0}>
            Clear
          </Button>
        </div>
      </div>

      <div className="max-h-64 overflow-y-auto rounded-md border border-border p-2" role="group" aria-label={label}>
        {q.isLoading ? (
          <div className="flex flex-col gap-2">
            {Array.from({ length: 5 }).map((_, i) => (
              <Skeleton key={i} className="h-5 w-3/4" />
            ))}
          </div>
        ) : shown.length === 0 ? (
          <p className="px-1 py-2 text-sm text-muted">
            {devices.length > 0
              ? 'No device matches these filters.'
              : os === 'linux'
                ? 'No Linux devices you can control.'
                : 'No devices you can control.'}
          </p>
        ) : (
          <div className="flex flex-col gap-2">
            {shown.slice(0, MAX_ROWS).map((d) => (
              <Checkbox
                key={d.id}
                checked={chosen.has(d.id)}
                disabled={!d.linked}
                onCheckedChange={(v) => toggle(d.id, v)}
                label={
                  <PcName name={d.hostname} user={d.user_name}>
                    <span className="font-mono text-[12.5px]">{d.hostname}</span>
                  </PcName>
                }
                description={`${place(d)} · ${deviceTypeLabel[d.type]}${d.os_family === 'linux' ? ' · Linux' : ''} · ${stateText(d)}`}
              />
            ))}
            {shown.length > MAX_ROWS ? (
              <p className="px-1 text-xs text-subtle">
                Showing the first {MAX_ROWS} of {shown.length}. Narrow the list to see the others; "Select all shown" takes all{' '}
                {selectable.length}.
              </p>
            ) : null}
          </div>
        )}
      </div>

      <p className="text-sm font-medium text-text" aria-live="polite">
        {value.length === 0 ? 'No devices selected' : `${value.length} ${value.length === 1 ? 'device' : 'devices'} selected`}
        {offlineChosen > 0 ? (
          <span className="font-normal text-muted"> · {offlineChosen} offline now: they run when they come back, if that is before the job expires</span>
        ) : null}
      </p>
    </div>
  )
}
