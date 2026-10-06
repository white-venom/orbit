// Dialogs of the Locations page: branch/room add, edit and delete, bulk move and type change,
// rename, place by name, and CSV import.
import { useMemo, useState, type ReactNode } from 'react'
import { useMutation, useQuery } from '@tanstack/react-query'
import { AlertTriangle, ArrowRight, FileUp } from 'lucide-react'
import { api, ApiError } from '@/lib/api'
import { deviceTypeLabel } from '@/lib/status'
import {
  bulkResultText,
  CODE_RE,
  importCounts,
  importStatus,
  namingMatch,
  PLACE_REASON,
  plural,
  roomLabel,
} from '@/lib/locations'
import type { Branch, DeviceSummary, DeviceType, ImportLayoutResult, ImportRow, PlaceByNameResult, PlaceMove, Room } from '@/lib/types'
import { Dialog } from '@/components/ui/dialog'
import { Button } from '@/components/ui/button'
import { Checkbox, Field, Input, NativeSelect } from '@/components/ui/form'
import { DataTable, type Column } from '@/components/ui/data-table'
import { EmptyState, Skeleton } from '@/components/ui/feedback'
import { StatusBadge } from '@/components/ui/status'
import { useToast } from '@/components/ui/toast'
import { Mono } from '@/components/domain'
import { OverflowList } from '@/components/overflow-list'
import { ROOM_KINDS, type RoomKind } from '@/lib/placement'

const errText = (e: unknown, fallback: string) => (e instanceof Error ? e.message : fallback)

function ServerError({ message }: { message: string | null }) {
  if (!message) return null
  return (
    <p role="alert" className="flex items-start gap-2 rounded-md bg-crit-soft px-3 py-2 text-sm text-crit">
      <AlertTriangle className="mt-0.5 size-4 shrink-0" aria-hidden />
      {message}
    </p>
  )
}

function Note({ children }: { children: ReactNode }) {
  return <p className="rounded-md bg-surface-2 px-3 py-2 text-sm text-muted">{children}</p>
}

/** Room picker grouped by branch. `exclude` hides rooms (e.g. the room being emptied). */
function RoomSelect({
  branches,
  value,
  onChange,
  exclude = [],
  id,
  ...aria
}: {
  branches: Branch[]
  value: string
  onChange: (v: string) => void
  exclude?: number[]
  id?: string
  'aria-invalid'?: boolean
  'aria-describedby'?: string
  'aria-label'?: string
}) {
  const none = branches.every((b) => b.rooms.every((r) => exclude.includes(r.id)))
  return (
    <>
      <NativeSelect id={id} {...aria} value={value} onChange={(e) => onChange(e.target.value)}>
        <option value="">{none ? 'No other room yet' : 'Choose a room…'}</option>
        {branches.map((b) => {
          const rooms = b.rooms.filter((r) => !exclude.includes(r.id))
          if (rooms.length === 0) return null
          return (
            <optgroup key={b.id} label={b.name}>
              {rooms.map((r) => (
                <option key={r.id} value={r.id}>
                  {b.name} → {r.name} ({r.code})
                </option>
              ))}
            </optgroup>
          )
        })}
      </NativeSelect>
      {none ? <p className="text-xs text-subtle">Close this and use Add branch or Add room on the Locations page first.</p> : null}
    </>
  )
}

// ---- Branch add / edit ---------------------------------------------------------------------------------

export function BranchDialog({ branch, onClose, onSaved }: { branch: Branch | null; onClose: () => void; onSaved: (b: Branch) => void }) {
  const toast = useToast()
  const [name, setName] = useState(branch?.name ?? '')
  const [code, setCode] = useState(branch?.code ?? '')
  const [ho, setHo] = useState(branch?.is_head_office ?? false)
  const [touched, setTouched] = useState(false)
  const [serverError, setServerError] = useState<string | null>(null)
  const [codeTaken, setCodeTaken] = useState(false)

  const errors = {
    name: touched && !name.trim() ? 'Name is required' : null,
    code: codeTaken
      ? 'Another branch already uses this code'
      : touched && !CODE_RE.test(code.trim())
        ? 'Letters and numbers only, up to 20 (e.g. BR4)'
        : null,
  }
  const m = useMutation({
    mutationFn: () => {
      const body = { name: name.trim(), code: code.trim().toUpperCase(), is_head_office: ho }
      return branch ? api.updateBranch(branch.id, body) : api.createBranch(body)
    },
    onSuccess: (b) => {
      toast.success(branch ? `${b.name} saved` : `Branch ${b.name} added`)
      onSaved(b)
      onClose()
    },
    onError: (e) => {
      if (e instanceof ApiError && e.code === 'code_exists') setCodeTaken(true)
      else setServerError(errText(e, 'Could not save the branch'))
    },
  })
  function submit() {
    setTouched(true)
    setServerError(null)
    if (name.trim() && CODE_RE.test(code.trim())) m.mutate()
  }
  return (
    <Dialog
      open
      onOpenChange={(v) => !v && onClose()}
      title={branch ? `Edit ${branch.name}` : 'Add branch'}
      description={branch ? undefined : 'A branch office or the head office. Add its rooms next.'}
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="primary" loading={m.isPending} onClick={submit}>
            {branch ? 'Save changes' : 'Add branch'}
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
        <Field label="Branch name" error={errors.name}>
          {(p) => <Input {...p} value={name} onChange={(e) => setName(e.target.value)} placeholder="Branch 4" autoFocus />}
        </Field>
        <Field label="Short code" error={errors.code} help="Used at the start of PC names, e.g. BR4-R1-PC01">
          {(p) => (
            <Input
              {...p}
              className="font-mono uppercase"
              value={code}
              maxLength={20}
              onChange={(e) => {
                setCode(e.target.value)
                setCodeTaken(false)
              }}
              placeholder="BR4"
            />
          )}
        </Field>
        <Checkbox checked={ho} onCheckedChange={setHo} label="Head office" description="Shown first in lists" />
        {branch && code.trim().toUpperCase() !== branch.code ? (
          <Note>PC names do not change. Devices named with the old code stay where they are.</Note>
        ) : null}
        <ServerError message={serverError} />
        <button type="submit" hidden />
      </form>
    </Dialog>
  )
}

// ---- Room add / edit / move ------------------------------------------------------------------------------

export function RoomDialog({
  room,
  branchId,
  branches,
  onClose,
  onSaved,
}: {
  room: Room | null
  branchId: number
  branches: Branch[]
  onClose: () => void
  onSaved: (r: Room) => void
}) {
  const toast = useToast()
  const [name, setName] = useState(room?.name ?? '')
  const [code, setCode] = useState(room?.code ?? '')
  const [target, setTarget] = useState(String(room?.branch_id ?? branchId))
  const [kind, setKind] = useState<RoomKind>(room?.kind ?? 'office') // PC placement: what the room is for
  const [touched, setTouched] = useState(false)
  const [serverError, setServerError] = useState<string | null>(null)
  const [codeTaken, setCodeTaken] = useState(false)
  const targetBranch = branches.find((b) => b.id === Number(target))
  const moving = room !== null && Number(target) !== room.branch_id

  const errors = {
    name: touched && !name.trim() ? 'Name is required' : null,
    code: codeTaken
      ? `${targetBranch?.name ?? 'That branch'} already has a room with this code`
      : touched && !CODE_RE.test(code.trim())
        ? 'Letters and numbers only, up to 20 (e.g. R3)'
        : null,
  }
  const m = useMutation({
    mutationFn: () => {
      const body = { name: name.trim(), code: code.trim().toUpperCase(), kind }
      if (room) return api.updateRoom(room.id, moving ? { ...body, branch_id: Number(target) } : body)
      return api.createRoom({ ...body, branch_id: Number(target) })
    },
    onSuccess: (r) => {
      toast.success(room ? (moving ? `${r.name} moved to ${targetBranch?.name}` : `${r.name} saved`) : `Room ${r.name} added`)
      onSaved(r)
      onClose()
    },
    onError: (e) => {
      if (e instanceof ApiError && e.code === 'code_exists') setCodeTaken(true)
      else setServerError(errText(e, 'Could not save the room'))
    },
  })
  function submit() {
    setTouched(true)
    setServerError(null)
    if (name.trim() && CODE_RE.test(code.trim()) && target) m.mutate()
  }
  return (
    <Dialog
      open
      onOpenChange={(v) => !v && onClose()}
      title={room ? `Edit room ${room.name}` : `Add room to ${targetBranch?.name ?? 'branch'}`}
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="primary" loading={m.isPending} onClick={submit}>
            {room ? (moving ? 'Save and move room' : 'Save changes') : 'Add room'}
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
        <Field label="Branch" help={room ? 'Pick another branch to move this room and its devices there' : undefined}>
          {(p) => (
            <NativeSelect
              {...p}
              value={target}
              onChange={(e) => {
                setTarget(e.target.value)
                setCodeTaken(false)
              }}
            >
              {branches.map((b) => (
                <option key={b.id} value={b.id}>
                  {b.name} ({b.code})
                </option>
              ))}
            </NativeSelect>
          )}
        </Field>
        <Field label="Room name" error={errors.name}>
          {(p) => <Input {...p} value={name} onChange={(e) => setName(e.target.value)} placeholder="Sales" autoFocus />}
        </Field>
        <Field label="Room code" error={errors.code} help={`PC names use it: ${targetBranch?.code ?? 'BR1'}-${code.trim().toUpperCase() || 'R3'}-PC01`}>
          {(p) => (
            <Input
              {...p}
              className="font-mono uppercase"
              value={code}
              maxLength={20}
              onChange={(e) => {
                setCode(e.target.value)
                setCodeTaken(false)
              }}
              placeholder="R3"
            />
          )}
        </Field>
        <Field label="Kind" help={ROOM_KINDS.find((k) => k.value === kind)?.help}>
          {(p) => (
            <NativeSelect {...p} value={kind} onChange={(e) => setKind(e.target.value as RoomKind)}>
              {ROOM_KINDS.map((k) => (
                <option key={k.value} value={k.value}>
                  {k.label}
                </option>
              ))}
            </NativeSelect>
          )}
        </Field>
        {moving && room ? (
          <Note>
            {room.name} and its {plural(room.total, 'device')} will move to {targetBranch?.name}.
          </Note>
        ) : null}
        <ServerError message={serverError} />
        <button type="submit" hidden />
      </form>
    </Dialog>
  )
}

// ---- Delete branch / room (with "move everything first") ------------------------------------------------

function MoveAllFirst({
  label,
  query,
  branches,
  exclude,
  onMoved,
}: {
  label: string
  query: { branch_id?: number; room_id?: number }
  branches: Branch[]
  exclude: number[]
  onMoved: () => void
}) {
  const toast = useToast()
  const [target, setTarget] = useState('')
  const devices = useQuery({ queryKey: ['devices', { ...query, limit: 500 }], queryFn: () => api.devices({ ...query, limit: 500 }) })
  const ids = devices.data?.items.map((d) => d.id) ?? []
  const m = useMutation({
    mutationFn: () => api.bulkUpdateDevices({ ids, room_id: Number(target) }),
    onSuccess: (r) => {
      const names = new Map((devices.data?.items ?? []).map((d) => [d.id, d.hostname]))
      const text = bulkResultText('moved', r.updated, r.skipped, names)
      if (r.skipped.length) toast.error(text)
      else toast.success(`${text} to ${roomLabel(branches, Number(target))}`)
      onMoved()
    },
    onError: (e) => toast.error(errText(e, 'Could not move the devices')),
  })
  return (
    <div className="flex flex-col gap-2 rounded-md border border-border p-3">
      <p className="text-sm font-medium">Move everything to…</p>
      <RoomSelect branches={branches} value={target} onChange={setTarget} exclude={exclude} aria-label={`Move all devices in ${label} to`} />
      {target ? (
        <p className="text-sm text-muted">
          Move {plural(ids.length, 'device')} to {roomLabel(branches, Number(target))}?
        </p>
      ) : null}
      <div>
        <Button size="sm" variant="primary" disabled={!target || ids.length === 0} loading={m.isPending || devices.isLoading} onClick={() => m.mutate()}>
          Move {plural(ids.length, 'device')}
        </Button>
      </div>
    </div>
  )
}

export function DeleteBranchDialog({
  branch,
  branches,
  onClose,
  onChanged,
  onDeleted,
}: {
  branch: Branch
  branches: Branch[]
  onClose: () => void
  onChanged: () => void
  onDeleted: () => void
}) {
  const toast = useToast()
  const [serverError, setServerError] = useState<string | null>(null)
  const m = useMutation({
    mutationFn: () => api.deleteBranch(branch.id, true),
    onSuccess: () => {
      toast.success(`Branch ${branch.name} deleted`)
      onDeleted()
      onClose()
    },
    onError: (e) => setServerError(errText(e, 'Could not delete the branch')),
  })
  const busy = branch.total > 0
  return (
    <Dialog
      open
      onOpenChange={(v) => !v && onClose()}
      title={`Delete branch ${branch.name}?`}
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="danger-solid" disabled={busy} loading={m.isPending} onClick={() => m.mutate()}>
            Delete branch
          </Button>
        </>
      }
    >
      <div className="flex flex-col gap-3 text-base text-muted">
        {busy ? (
          <>
            <p>
              {branch.name} still has {plural(branch.total, 'device')}. Move them before deleting the branch:
            </p>
            <ul className="list-disc pl-5 text-sm">
              {branch.rooms
                .filter((r) => r.total > 0)
                .map((r) => (
                  <li key={r.id}>
                    {r.name} ({r.code}): {plural(r.total, 'device')}
                  </li>
                ))}
            </ul>
            <MoveAllFirst
              label={branch.name}
              query={{ branch_id: branch.id }}
              branches={branches.filter((b) => b.id !== branch.id)}
              exclude={[]}
              onMoved={onChanged}
            />
          </>
        ) : branch.rooms.length > 0 ? (
          <p>
            {branch.name} and its {plural(branch.rooms.length, 'empty room')} ({branch.rooms.map((r) => r.name).join(', ')}) will be deleted. Lines,
            firewalls and networks of this branch stay, without a branch.
          </p>
        ) : (
          <p>{branch.name} has no rooms or devices. Lines, firewalls and networks of this branch stay, without a branch.</p>
        )}
        <ServerError message={serverError} />
      </div>
    </Dialog>
  )
}

export function DeleteRoomDialog({
  branch,
  room,
  branches,
  onClose,
  onChanged,
  onDeleted,
}: {
  branch: Branch
  room: Room
  branches: Branch[]
  onClose: () => void
  onChanged: () => void
  onDeleted: () => void
}) {
  const toast = useToast()
  const [serverError, setServerError] = useState<string | null>(null)
  const m = useMutation({
    mutationFn: () => api.deleteRoom(room.id),
    onSuccess: () => {
      toast.success(`Room ${room.name} deleted`)
      onDeleted()
      onClose()
    },
    onError: (e) => setServerError(errText(e, 'Could not delete the room')),
  })
  const busy = room.total > 0
  return (
    <Dialog
      open
      onOpenChange={(v) => !v && onClose()}
      title={`Delete room ${branch.name} → ${room.name}?`}
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="danger-solid" disabled={busy} loading={m.isPending} onClick={() => m.mutate()}>
            Delete room
          </Button>
        </>
      }
    >
      <div className="flex flex-col gap-3 text-base text-muted">
        {busy ? (
          <>
            <p>
              {room.name} still has {plural(room.total, 'device')}. Move them before deleting the room.
            </p>
            <MoveAllFirst label={room.name} query={{ room_id: room.id }} branches={branches} exclude={[room.id]} onMoved={onChanged} />
          </>
        ) : (
          <p>The room is empty. Networks linked to it stay, without a room.</p>
        )}
        <ServerError message={serverError} />
      </div>
    </Dialog>
  )
}

// ---- Bulk move and type change -----------------------------------------------------------------------------

export function MoveDevicesDialog({
  devices,
  branches,
  onClose,
  onDone,
}: {
  devices: DeviceSummary[]
  branches: Branch[]
  onClose: () => void
  /** Called with the ids that were skipped, so the page can keep them selected. */
  onDone: (skippedIds: number[]) => void
}) {
  const toast = useToast()
  const [target, setTarget] = useState('')
  const [serverError, setServerError] = useState<string | null>(null)
  const label = target ? roomLabel(branches, Number(target)) : ''
  const m = useMutation({
    mutationFn: () => api.bulkUpdateDevices({ ids: devices.map((d) => d.id), room_id: Number(target) }),
    onSuccess: (r) => {
      const text = bulkResultText('moved', r.updated, r.skipped, new Map(devices.map((d) => [d.id, d.hostname])))
      if (r.skipped.length) toast.error(`${text}. The skipped devices stay selected.`)
      else toast.success(`${text} to ${label}`)
      onDone(r.skipped.map((s) => s.id))
      onClose()
    },
    onError: (e) => setServerError(errText(e, 'Could not move the devices')),
  })
  return (
    <Dialog
      open
      onOpenChange={(v) => !v && onClose()}
      title={`Move ${plural(devices.length, 'device')}`}
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="primary" disabled={!target} loading={m.isPending} onClick={() => m.mutate()}>
            Move {plural(devices.length, 'device')}
          </Button>
        </>
      }
    >
      <div className="flex flex-col gap-4">
        <Field label="Move to room">{(p) => <RoomSelect {...p} branches={branches} value={target} onChange={setTarget} />}</Field>
        <DeviceNames devices={devices} />
        {target ? (
          <p className="text-base font-medium text-text">
            Move {plural(devices.length, 'device')} to {label}?
          </p>
        ) : null}
        <ServerError message={serverError} />
      </div>
    </Dialog>
  )
}

/** The selected devices: the first few by name, "+N" opens the full list with each one's current room. */
function DeviceNames({ devices }: { devices: DeviceSummary[] }) {
  return (
    <div className="text-sm text-muted">
      <OverflowList
        items={devices.map((d) => ({
          key: String(d.id),
          label: d.hostname,
          detail: d.room_name ? `Now in ${d.branch_name} → ${d.room_name}` : 'No room yet',
        }))}
        shown={8}
        mono
        noun={['selected device', 'selected devices']}
      />
    </div>
  )
}

const BULK_TYPES: DeviceType[] = ['pc', 'shared_pc', 'server', 'rdp_server', 'rdp_client', 'switch', 'printer', 'other']

export function ChangeTypeDialog({
  devices,
  onClose,
  onDone,
  initialType = '',
}: {
  devices: DeviceSummary[]
  onClose: () => void
  /** Called with the ids that were skipped, so the page can keep them selected. */
  onDone: (skippedIds: number[]) => void
  /** Pre-selected type (e.g. "shared_pc" from the device page's "Looks like a Shared PC" hint). */
  initialType?: DeviceType | ''
}) {
  const toast = useToast()
  const [type, setType] = useState<DeviceType | ''>(initialType)
  const [serverError, setServerError] = useState<string | null>(null)
  const m = useMutation({
    mutationFn: () => api.bulkUpdateDevices({ ids: devices.map((d) => d.id), type: type as DeviceType }),
    onSuccess: (r) => {
      const text = bulkResultText('changed', r.updated, r.skipped, new Map(devices.map((d) => [d.id, d.hostname])))
      if (r.skipped.length) toast.error(`${text}. The skipped devices stay selected.`)
      else toast.success(`${text} to ${deviceTypeLabel[type as DeviceType]}`)
      onDone(r.skipped.map((s) => s.id))
      onClose()
    },
    onError: (e) => setServerError(errText(e, 'Could not change the type')),
  })
  return (
    <Dialog
      open
      onOpenChange={(v) => !v && onClose()}
      title={`Change type of ${plural(devices.length, 'device')}`}
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="primary" disabled={!type} loading={m.isPending} onClick={() => m.mutate()}>
            Change type
          </Button>
        </>
      }
    >
      <div className="flex flex-col gap-4">
        <Field label="New type">
          {(p) => (
            <NativeSelect {...p} value={type} onChange={(e) => setType(e.target.value as DeviceType)}>
              <option value="">Choose a type…</option>
              {BULK_TYPES.map((t) => (
                <option key={t} value={t}>
                  {deviceTypeLabel[t]}
                </option>
              ))}
            </NativeSelect>
          )}
        </Field>
        <DeviceNames devices={devices} />
        {type ? (
          <p className="text-base font-medium text-text">
            Change {plural(devices.length, 'device')} to {deviceTypeLabel[type]}?
          </p>
        ) : null}
        <ServerError message={serverError} />
      </div>
    </Dialog>
  )
}

// ---- Rename one device ------------------------------------------------------------------------------------

export function RenameDeviceDialog({
  device,
  onClose,
  onDone,
  title,
}: {
  device: DeviceSummary
  onClose: () => void
  onDone: () => void
  /** Default "Rename <name>" (Locations); the device page uses "Edit <name>". */
  title?: string
}) {
  const toast = useToast()
  const detail = useQuery({ queryKey: ['device', device.id], queryFn: () => api.device(device.id) })
  const [hostname, setHostname] = useState(device.hostname)
  const [notes, setNotes] = useState<string | null>(null) // null = not edited yet, use the saved notes
  const [touched, setTouched] = useState(false)
  const [serverError, setServerError] = useState<string | null>(null)
  const savedNotes = detail.data?.notes ?? ''
  const notesValue = notes ?? savedNotes
  const match = namingMatch(hostname)
  const nameError = touched && !hostname.trim() ? 'Name is required' : null

  const m = useMutation({
    mutationFn: () => {
      const body: { hostname?: string; notes?: string | null } = {}
      if (hostname.trim() !== device.hostname) body.hostname = hostname.trim()
      if (notes !== null && notes.trim() !== savedNotes) body.notes = notes.trim() || null
      return api.updateDevice(device.id, body)
    },
    onSuccess: (d) => {
      toast.success(`${d.hostname} saved`)
      onDone()
      onClose()
    },
    onError: (e) => setServerError(errText(e, 'Could not save the device')),
  })
  function submit() {
    setTouched(true)
    setServerError(null)
    if (hostname.trim()) m.mutate()
  }
  return (
    <Dialog
      open
      onOpenChange={(v) => !v && onClose()}
      title={title ?? `Rename ${device.hostname}`}
      description="Changes the name shown in Orbit. The PC's own Windows name stays the same."
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="primary" loading={m.isPending} disabled={detail.isLoading} onClick={submit}>
            Save changes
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
        <Field
          label="Name"
          error={nameError}
          help={match ? `Naming rule: branch ${match.branch}, room ${match.room}` : "Doesn't follow the naming rule (BR1-R2-PC05)"}
        >
          {(p) => <Input {...p} className="font-mono" value={hostname} maxLength={128} onChange={(e) => setHostname(e.target.value)} autoFocus />}
        </Field>
        <Field label="Notes" help="Optional: model, desk, who uses it">
          {(p) =>
            detail.isLoading ? (
              <Skeleton className="h-8" />
            ) : (
              <Input {...p} value={notesValue} maxLength={2000} onChange={(e) => setNotes(e.target.value)} />
            )
          }
        </Field>
        <ServerError message={serverError} />
        <button type="submit" hidden />
      </form>
    </Dialog>
  )
}

// ---- Place by name -----------------------------------------------------------------------------------------

export function PlaceByNameDialog({ onClose, onDone }: { onClose: () => void; onDone: () => void }) {
  const toast = useToast()
  const preview = useQuery({
    queryKey: ['place-by-name-preview'],
    queryFn: () => api.placeByName({ dry_run: true }),
    gcTime: 0,
    staleTime: 0,
    refetchOnWindowFocus: false,
  })
  const apply = useMutation({
    mutationFn: (moves: PlaceMove[]) => api.placeByName({ dry_run: false, ids: moves.map((mv) => mv.id) }),
    onSuccess: (r: PlaceByNameResult) => {
      toast.success(`${plural(r.moves.length, 'device')} moved by name`)
      onDone()
      onClose()
    },
    onError: (e) => toast.error(errText(e, 'Could not move the devices')),
  })
  const data = preview.data
  const moveCols: Column<PlaceMove>[] = [
    { key: 'host', header: 'Device', sort: (m) => m.hostname, cell: (m) => <Mono className="font-medium text-text">{m.hostname}</Mono> },
    { key: 'from', header: 'Now in', cell: (m) => <span className="text-muted">{m.from_label ?? 'No room'}</span>, hideBelow: 'sm' },
    {
      key: 'to',
      header: 'Moves to',
      sort: (m) => m.to_label,
      cell: (m) => (
        <span className="inline-flex items-center gap-1.5">
          <ArrowRight className="size-3.5 text-subtle" aria-hidden />
          {m.to_label}
        </span>
      ),
    },
  ]
  type Unmatched = PlaceByNameResult['unmatched'][number]
  const unmatchedCols: Column<Unmatched>[] = [
    { key: 'host', header: 'Device', sort: (u) => u.hostname, cell: (u) => <Mono>{u.hostname || `#${u.id}`}</Mono> },
    { key: 'why', header: 'Why it stays', cell: (u) => <span className="text-muted">{PLACE_REASON[u.reason] ?? u.reason}</span> },
  ]
  return (
    <Dialog
      open
      onOpenChange={(v) => !v && onClose()}
      size="detail"
      title="Place devices by name"
      description="Devices named like BR1-R2-PC05 go to branch code BR1, room code R2. Nothing changes until you confirm."
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button
            variant="primary"
            disabled={!data || data.moves.length === 0}
            loading={apply.isPending}
            onClick={() => data && apply.mutate(data.moves)}
          >
            {data ? `Move ${plural(data.moves.length, 'device')}` : 'Move devices'}
          </Button>
        </>
      }
    >
      {preview.isLoading ? (
        <div className="flex flex-col gap-2">
          <Skeleton />
          <Skeleton />
          <Skeleton />
        </div>
      ) : preview.isError ? (
        <ServerError message={errText(preview.error, 'Could not load the preview')} />
      ) : data ? (
        <div className="flex flex-col gap-4">
          <div className="flex flex-wrap gap-2" aria-label="Summary">
            <StatusBadge status={{ kind: 'info', label: `${plural(data.moves.length, 'device')} will move` }} />
            <StatusBadge status={{ kind: data.unmatched.length ? 'warn' : 'unknown', label: `${data.unmatched.length} don't match` }} />
            <StatusBadge status={{ kind: 'ok', label: `${data.already_placed} already in the right room` }} />
          </div>
          <section className="flex flex-col gap-2">
            <h3 className="text-sm font-medium">Will move</h3>
            <div className="rounded-md border border-border">
              <DataTable
                caption="Devices that will move"
                rows={data.moves}
                columns={moveCols}
                rowKey={(m) => m.id}
                pageSize={10}
                empty={<EmptyState title="Nothing to move">Every device with a matching name is already in its room.</EmptyState>}
              />
            </div>
          </section>
          {data.unmatched.length > 0 ? (
            <section className="flex flex-col gap-2">
              <h3 className="text-sm font-medium">Don't match (stay where they are)</h3>
              <div className="rounded-md border border-border">
                <DataTable caption="Devices that don't match" rows={data.unmatched} columns={unmatchedCols} rowKey={(u) => u.id} pageSize={10} />
              </div>
            </section>
          ) : null}
        </div>
      ) : null}
    </Dialog>
  )
}

// ---- CSV import ----------------------------------------------------------------------------------------------

const MAX_CSV_CHARS = 1_000_000

function changeText(r: ImportRow): ReactNode {
  if (r.action === 'error') return <span className="text-crit">{r.error}</span>
  const parts: string[] = []
  if (r.action === 'move') parts.push(`from ${r.from ?? 'No room'} to ${r.to}`)
  if (r.type_change) parts.push(`type ${deviceTypeLabel[r.type_change.from]} → ${deviceTypeLabel[r.type_change.to]}`)
  if (r.notes_change) parts.push('notes')
  return <span className="text-muted">{parts.length ? parts.join(' · ') : `Stays in ${r.to}`}</span>
}

export function ImportDialog({ onClose, onDone }: { onClose: () => void; onDone: () => void }) {
  const toast = useToast()
  const [text, setText] = useState('')
  const [fileName, setFileName] = useState<string | null>(null)
  const [inputError, setInputError] = useState<string | null>(null)
  const [result, setResult] = useState<ImportLayoutResult | null>(null)
  const [onlyChanges, setOnlyChanges] = useState(true)

  const previewM = useMutation({
    mutationFn: () => api.importLayout({ csv: text, dry_run: true }),
    onSuccess: (r) => setResult(r),
    onError: (e) => setInputError(errText(e, 'Could not read the file')),
  })
  const applyM = useMutation({
    mutationFn: () => api.importLayout({ csv: text, dry_run: false }),
    onSuccess: (r) => {
      const c = importCounts(r.rows)
      toast.success(`Layout imported: ${c.move} moved, ${c.update} updated${c.error ? `, ${c.error} rows skipped` : ''}`)
      onDone()
      onClose()
    },
    onError: (e) => toast.error(errText(e, 'Could not apply the file')),
  })

  async function onFile(file: File | undefined) {
    setInputError(null)
    if (!file) return
    if (file.size > MAX_CSV_CHARS) {
      setInputError('The file is too big (over 1 MB). Split it up.')
      return
    }
    setFileName(file.name)
    setText(await file.text())
  }

  function runPreview() {
    setInputError(null)
    if (!text.trim()) {
      setInputError('Choose a CSV file or paste the rows first')
      return
    }
    if (text.length > MAX_CSV_CHARS) {
      setInputError('The text is too long (over 1 MB). Split it up.')
      return
    }
    previewM.mutate()
  }

  const counts = useMemo(() => (result ? importCounts(result.rows) : null), [result])
  const changes = counts ? counts.move + counts.update : 0
  const shownRows = result ? (onlyChanges ? result.rows.filter((r) => r.action !== 'no_change') : result.rows) : []
  const cols: Column<ImportRow>[] = [
    { key: 'line', header: 'Line', align: 'right', sort: (r) => r.line, cell: (r) => <span className="tabular-nums text-muted">{r.line}</span> },
    { key: 'host', header: 'Hostname', sort: (r) => r.hostname, cell: (r) => <Mono className="text-text">{r.hostname || '—'}</Mono> },
    { key: 'action', header: 'Result', sort: (r) => r.action, cell: (r) => <StatusBadge status={importStatus[r.action]} /> },
    { key: 'change', header: 'Change', cell: changeText, className: 'whitespace-normal min-w-[200px]' },
  ]

  return (
    <Dialog
      open
      onOpenChange={(v) => !v && onClose()}
      size="detail"
      title={result ? 'Check the import' : 'Import layout from CSV'}
      description={
        result
          ? 'Nothing has changed yet. Rows with errors are skipped.'
          : 'Download the current layout, edit it in Excel, then import it here.'
      }
      footer={
        result ? (
          <>
            <Button onClick={() => setResult(null)}>Back</Button>
            <Button variant="primary" disabled={changes === 0} loading={applyM.isPending} onClick={() => applyM.mutate()}>
              Apply {plural(changes, 'change')}
            </Button>
          </>
        ) : (
          <>
            <Button onClick={onClose}>Cancel</Button>
            <Button variant="primary" loading={previewM.isPending} onClick={runPreview}>
              Preview
            </Button>
          </>
        )
      }
    >
      {result && counts ? (
        <div className="flex flex-col gap-3">
          <div className="flex flex-wrap gap-2" aria-label="Summary">
            <StatusBadge status={{ kind: 'info', label: `${counts.move} will move` }} />
            <StatusBadge status={{ kind: 'info', label: `${counts.update} will update` }} />
            <StatusBadge status={{ kind: 'unknown', label: `${counts.no_change} no change` }} />
            <StatusBadge status={{ kind: counts.error ? 'crit' : 'unknown', label: `${counts.error} errors` }} />
          </div>
          <Checkbox checked={onlyChanges} onCheckedChange={setOnlyChanges} label="Show only changes and errors" />
          <div className="rounded-md border border-border">
            <DataTable
              caption="Import preview"
              rows={shownRows}
              columns={cols}
              rowKey={(r) => r.line}
              pageSize={20}
              empty={<EmptyState title="No changes">Every row matches the current layout.</EmptyState>}
            />
          </div>
        </div>
      ) : (
        <div className="flex flex-col gap-4">
          <div className="rounded-md bg-surface-2 px-3 py-2 text-sm text-muted">
            <p>
              First line (header): <Mono className="text-text">hostname,branch_code,room_code,type,notes</Mono>
            </p>
            <p className="mt-1">
              <Mono>type</Mono> and <Mono>notes</Mono> are optional. Up to 2000 rows. Example:{' '}
              <Mono className="text-text">BR1-R2-PC05,BR1,R2,pc,Front desk</Mono>
            </p>
          </div>
          <Field label="CSV file" help={fileName ? `Loaded ${fileName}` : 'A .csv file saved from Excel or from Download CSV'}>
            {(p) => (
              <label className="flex h-8 cursor-pointer items-center gap-2 rounded-md border border-dashed border-border-strong px-2.5 text-sm text-muted hover:bg-surface-2">
                <FileUp className="size-4 shrink-0" aria-hidden />
                <span className="truncate">{fileName ?? 'Choose a file…'}</span>
                <input
                  {...p}
                  type="file"
                  accept=".csv,text/csv"
                  className="sr-only"
                  onChange={(e) => void onFile(e.target.files?.[0])}
                />
              </label>
            )}
          </Field>
          <Field label="Or paste the rows" error={inputError}>
            {(p) => (
              <textarea
                {...p}
                rows={6}
                spellCheck={false}
                value={text}
                onChange={(e) => {
                  setText(e.target.value)
                  setFileName(null)
                  setInputError(null)
                }}
                placeholder={'hostname,branch_code,room_code\nBR1-R2-PC05,BR1,R2'}
                className="w-full rounded-md border border-border-strong bg-surface px-2.5 py-2 font-mono text-sm text-text placeholder:text-subtle hover:border-muted focus-visible:border-ring aria-[invalid=true]:border-crit-dot dark:bg-surface-2"
              />
            )}
          </Field>
        </div>
      )}
    </Dialog>
  )
}
