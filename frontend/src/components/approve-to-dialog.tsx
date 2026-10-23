// T5: "Approve to…" from a Pending row's actions menu: one waiting PC to a room the admin picks (the room it asked
// for, or its room as an RDP-connected PC, is preselected), with its type and category (POST /devices/{id}/approve).
import { useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { AlertTriangle } from 'lucide-react'
import { api } from '@/lib/api'
import { categoryText, NO_CATEGORY_LABEL, selectToCategoryId, useCategories } from '@/lib/categories'
import { deviceNames } from '@/lib/setup'
import { AGENT_DEVICE_TYPES, deviceTypeLabel } from '@/lib/status'
import type { Branch, DeviceSummary, DeviceType } from '@/lib/types'
import { Button } from '@/components/ui/button'
import { Dialog } from '@/components/ui/dialog'
import { Field, NativeSelect } from '@/components/ui/form'
import { useToast } from '@/components/ui/toast'

export function ApproveToDialog({
  device,
  branches,
  type: initialType,
  categoryId,
  onClose,
}: {
  device: DeviceSummary
  branches: Branch[]
  /** The type picked on the row (or Orbit's guess). */
  type: DeviceType
  /** The category picked on the row (or what Orbit Setup asked for); null = none. */
  categoryId: number | null
  onClose: () => void
}) {
  const qc = useQueryClient()
  const toast = useToast()
  const categories = useCategories()
  const visible = new Set(branches.flatMap((b) => b.rooms.map((r) => r.id)))
  const suggested = device.suggested_room_id != null && visible.has(device.suggested_room_id) ? String(device.suggested_room_id) : ''
  const [roomId, setRoomId] = useState(suggested)
  const [type, setType] = useState<DeviceType>(initialType)
  const [category, setCategory] = useState(categoryId != null ? String(categoryId) : '')
  const [touched, setTouched] = useState(false)
  const [serverError, setServerError] = useState<string | null>(null)
  const name = deviceNames(device).primary
  const roomError = touched && !roomId ? 'Choose a room' : null
  const types = AGENT_DEVICE_TYPES.includes(type) ? AGENT_DEVICE_TYPES : [type, ...AGENT_DEVICE_TYPES]
  const own = device.category && !(categories.data?.items ?? []).some((c) => c.id === device.category?.id) ? device.category : null

  const m = useMutation({
    mutationFn: () =>
      api.approve(device.id, {
        room_id: Number(roomId),
        type,
        ...(category !== (device.category ? String(device.category.id) : '') ? { category_id: selectToCategoryId(category) } : {}),
      }),
    onSuccess: (d) => {
      toast.success(`${name} approved to ${d.branch_name ? `${d.branch_name} → ` : ''}${d.room_name ?? 'the room'}`)
      for (const key of ['pending', 'devices', 'tree', 'overview', 'device']) void qc.invalidateQueries({ queryKey: [key] })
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
      title={`Approve ${name}`}
      description="Puts it in the room you choose; its details from Orbit Setup are kept."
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
        <Field label="Room" error={roomError}>
          {(p) => (
            <NativeSelect {...p} value={roomId} autoFocus onChange={(e) => setRoomId(e.target.value)}>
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
        {AGENT_DEVICE_TYPES.includes(type) ? (
          <p className="text-xs text-subtle" role="note">
            This PC will report only. Enforce the blocks on it from its page if needed.
          </p>
        ) : null}
        <Field label="Type">
          {(p) => (
            <NativeSelect {...p} value={type} onChange={(e) => setType(e.target.value as DeviceType)}>
              {types.map((t) => (
                <option key={t} value={t}>
                  {deviceTypeLabel[t]}
                </option>
              ))}
            </NativeSelect>
          )}
        </Field>
        <Field label="Category">
          {(p) => (
            <NativeSelect {...p} value={category} onChange={(e) => setCategory(e.target.value)}>
              <option value="">{NO_CATEGORY_LABEL}</option>
              {own ? <option value={own.id}>{categoryText(own)}</option> : null}
              {(categories.data?.items ?? []).map((c) => (
                <option key={c.id} value={c.id}>
                  {categoryText(c)}
                </option>
              ))}
            </NativeSelect>
          )}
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
