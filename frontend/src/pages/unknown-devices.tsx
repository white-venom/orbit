// Pending → Unknown devices (seen on the network by the PCs' agents or the scan, no agent): approve one as a printer, switch or other
// device with a room and a name, ignore it, and bring ignored ones back.
import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { AlertTriangle, EyeOff, RotateCcw } from 'lucide-react'
import { api } from '@/lib/api'
import { categoryText, NO_CATEGORY_LABEL, selectToCategoryId, useCategories } from '@/lib/categories'
import { useAuth } from '@/lib/auth'
import { absoluteTime, relativeTime, DASH, ipSortKey } from '@/lib/format'
import { deviceTypeLabel } from '@/lib/status'
import type { Branch, DeviceSummary, DeviceType, IgnoredDevice } from '@/lib/types'
import { Card, CardHeader } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { DataTable, type Column } from '@/components/ui/data-table'
import { Dialog } from '@/components/ui/dialog'
import { Field, Input, NativeSelect } from '@/components/ui/form'
import { StatusBadge } from '@/components/ui/status'
import { Tooltip } from '@/components/ui/tooltip'
import { useToast } from '@/components/ui/toast'
import { KIND_LABEL, typeForKind, UNKNOWN_APPROVE_TYPES, unknownDisplayName as displayName } from '@/lib/unknown-devices'

function refresh(qc: ReturnType<typeof useQueryClient>) {
  for (const key of ['pending', 'ignored-devices', 'devices', 'tree', 'overview']) void qc.invalidateQueries({ queryKey: [key] })
}

export function ApproveUnknownDialog({ device, branches, onClose }: { device: DeviceSummary; branches: Branch[]; onClose: () => void }) {
  const qc = useQueryClient()
  const toast = useToast()
  const [type, setType] = useState<DeviceType>(() => typeForKind(device.guessed_kind))
  const [roomId, setRoomId] = useState('')
  const [categoryPick, setCategoryPick] = useState('')
  const categories = useCategories()
  const named = device.hostname && device.hostname !== device.primary_ip
  const [name, setName] = useState(named ? device.hostname : '')
  const [touched, setTouched] = useState(false)
  const [serverError, setServerError] = useState<string | null>(null)
  const noRooms = branches.every((b) => b.rooms.length === 0)
  const roomError = touched && !roomId ? 'Choose a room' : null
  const label = displayName(device)

  const m = useMutation({
    mutationFn: () =>
      api.approve(device.id, {
        room_id: Number(roomId),
        type,
        ...(categoryPick ? { category_id: selectToCategoryId(categoryPick) } : {}),
        ...(name.trim() && name.trim() !== device.hostname ? { hostname: name.trim() } : {}),
      }),
    onSuccess: (d) => {
      toast.success(`${d.hostname} approved as ${deviceTypeLabel[d.type].toLowerCase()}`)
      refresh(qc)
      onClose()
    },
    onError: (e) => setServerError(e instanceof Error ? e.message : 'Could not approve the device'),
  })

  function submit() {
    setTouched(true)
    setServerError(null)
    if (roomId) m.mutate()
  }

  return (
    <Dialog
      open
      onOpenChange={(v) => !v && onClose()}
      title={`Approve ${label}`}
      description={`Seen on the network by Orbit's agents or the network scan${device.guessed_kind ? `; it looks like: ${KIND_LABEL[device.guessed_kind] ?? 'Unknown'}` : ''}. It has no Orbit agent, so Orbit only checks that it answers.`}
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="primary" onClick={submit} loading={m.isPending}>
            Approve
          </Button>
        </>
      }
    >
      <form
        className="flex flex-col gap-4"
        onSubmit={(e) => {
          e.preventDefault()
          submit()
        }}
      >
        <Field label="Type">
          {(p) => (
            <NativeSelect {...p} value={type} onChange={(e) => setType(e.target.value as DeviceType)} autoFocus>
              {UNKNOWN_APPROVE_TYPES.map((t) => (
                <option key={t} value={t}>
                  {deviceTypeLabel[t]}
                </option>
              ))}
            </NativeSelect>
          )}
        </Field>
        <Field label="Room" error={roomError} help={noRooms ? 'Add a room in Admin → Locations first.' : undefined}>
          {(p) => (
            <NativeSelect {...p} value={roomId} onChange={(e) => setRoomId(e.target.value)}>
              <option value="">Choose a room…</option>
              {branches.map((b) =>
                b.rooms.length === 0 ? null : (
                  <optgroup key={b.id} label={b.name}>
                    {b.rooms.map((r) => (
                      <option key={r.id} value={r.id}>
                        {b.name} → {r.name}
                      </option>
                    ))}
                  </optgroup>
                ),
              )}
            </NativeSelect>
          )}
        </Field>
        <Field label="Category" help="Optional. A protected category blocks restart and shutdown in market hours.">
          {(p) => (
            <NativeSelect {...p} value={categoryPick} onChange={(e) => setCategoryPick(e.target.value)}>
              <option value="">{NO_CATEGORY_LABEL}</option>
              {(categories.data?.items ?? []).map((c) => (
                <option key={c.id} value={c.id}>
                  {categoryText(c)}
                </option>
              ))}
            </NativeSelect>
          )}
        </Field>
        <Field label="Name" help={`Shown in Orbit, e.g. HO-R1-PRN02. Leave empty to keep ${device.hostname}.`}>
          {(p) => <Input {...p} className="font-mono" value={name} maxLength={128} onChange={(e) => setName(e.target.value)} />}
        </Field>
        {serverError ? (
          <p role="alert" className="flex items-start gap-2 rounded-md bg-crit-soft px-3 py-2 text-sm text-crit">
            <AlertTriangle className="mt-0.5 size-4 shrink-0" aria-hidden />
            {serverError}
          </p>
        ) : null}
        <button type="submit" hidden />
      </form>
    </Dialog>
  )
}

/** "Ignore" on one unknown device: hidden from Pending; the scan keeps it hidden until it is restored. */
export function IgnoreButton({ device }: { device: DeviceSummary }) {
  const qc = useQueryClient()
  const toast = useToast()
  const label = displayName(device)
  const m = useMutation({
    mutationFn: () => api.ignoreDevice(device.id),
    onSuccess: () => {
      toast.success(`${label} ignored. The scan will not list it again; restore it from Ignored devices.`)
      refresh(qc)
    },
    onError: (e) => toast.error(e instanceof Error ? e.message : 'Could not ignore the device'),
  })
  return (
    <Button size="sm" variant="ghost" icon={<EyeOff />} loading={m.isPending} aria-label={`Ignore ${label}`} onClick={() => m.mutate()}>
      Ignore
    </Button>
  )
}

/** The ignored unknown devices, with Restore. Shown only when there are some. */
export function IgnoredDevicesCard() {
  const { can } = useAuth()
  const canManage = can('devices.manage')
  const qc = useQueryClient()
  const toast = useToast()
  const q = useQuery({ queryKey: ['ignored-devices'], queryFn: api.ignoredDevices, staleTime: 15_000 })
  const restore = useMutation({
    mutationFn: (d: IgnoredDevice) => api.restoreDevice(d.id),
    onSuccess: (_, d) => {
      toast.success(`${displayName(d)} is back in Unknown devices`)
      refresh(qc)
    },
    onError: (e) => toast.error(e instanceof Error ? e.message : 'Could not restore the device'),
  })
  const items = q.data?.items ?? []
  if (items.length === 0) return null

  const cols: Column<IgnoredDevice>[] = [
    { key: 'ip', header: 'IP', mono: true, sort: (d) => ipSortKey(d.primary_ip), cell: (d) => d.primary_ip ?? DASH },
    { key: 'host', header: 'Name (if known)', mono: true, cell: (d) => (d.hostname !== d.primary_ip ? d.hostname : DASH), hideBelow: 'md' },
    { key: 'kind', header: 'Looks like', cell: (d) => (d.guessed_kind ? (KIND_LABEL[d.guessed_kind] ?? 'Unknown') : DASH), hideBelow: 'md' },
    {
      key: 'at',
      header: 'Ignored',
      sort: (d) => (d.ignored_at ? Date.parse(d.ignored_at) : null),
      cell: (d) => (
        <Tooltip content={absoluteTime(d.ignored_at)}>
          <span className="text-muted">
            {relativeTime(d.ignored_at)}
            {d.ignored_by ? ` by ${d.ignored_by}` : ''}
          </span>
        </Tooltip>
      ),
    },
    {
      key: 'seen',
      header: 'Last seen',
      align: 'right',
      sort: (d) => (d.last_seen_at ? Date.parse(d.last_seen_at) : null),
      cell: (d) => <span className="text-muted">{relativeTime(d.last_seen_at)}</span>,
      hideBelow: 'lg',
    },
    ...(canManage
      ? [
          {
            key: 'restore',
            header: <span className="sr-only">Actions</span>,
            align: 'right' as const,
            cell: (d: IgnoredDevice) => (
              <Button
                size="sm"
                variant="ghost"
                icon={<RotateCcw />}
                aria-label={`Restore ${displayName(d)}`}
                loading={restore.isPending && restore.variables?.id === d.id}
                onClick={() => restore.mutate(d)}
              >
                Restore
              </Button>
            ),
          },
        ]
      : []),
  ]
  return (
    <Card>
      <CardHeader
        title={
          <span className="flex items-center gap-2">
            Ignored devices <StatusBadge status={{ kind: 'unknown', label: `${items.length}` }} />
          </span>
        }
        description="Hidden from Pending. Orbit still sees them on the network but does not list them again."
      />
      <DataTable caption="Ignored devices" rows={items} columns={cols} rowKey={(d) => d.id} initialSort={{ key: 'at', dir: 'desc' }} />
    </Card>
  )
}
