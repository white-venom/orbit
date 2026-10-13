// The PC's details from Orbit Setup (alias, user, department, asset tag, notes) and the user's one-time consent, at the
// top of the device page's Overview tab. devices.manage edits them (PATCH /devices/{id}); the Windows name stays.
import { useState, type FormEvent, type ReactNode } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { Pencil } from 'lucide-react'
import { useAuth } from '@/lib/auth'
import { categoryText, NO_CATEGORY_LABEL, PROTECTED_HINT, removesProtection, selectToCategoryId, useCategories } from '@/lib/categories'
import { absoluteTime, DASH } from '@/lib/format'
import { useTree } from '@/lib/queries'
import { cleanField, consentLine, DETAIL_LIMITS, describeError, setupApi, type DeviceDetailsInput } from '@/lib/setup'
import { AGENT_DEVICE_TYPES } from '@/lib/status'
import { isStepUpCancelled } from '@/lib/step-up'
import type { DeviceDetail } from '@/lib/types'
import { Button } from '@/components/ui/button'
import { Card, CardBody, CardHeader } from '@/components/ui/card'
import { Dialog } from '@/components/ui/dialog'
import { Field, Input, NativeSelect } from '@/components/ui/form'
import { StatusBadge } from '@/components/ui/status'
import { useToast } from '@/components/ui/toast'

function Item({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="flex min-w-0 flex-col gap-0.5">
      <dt className="text-xs text-muted">{label}</dt>
      <dd className="min-w-0 break-words text-sm text-text">{children}</dd>
    </div>
  )
}

const none = <span className="text-subtle">{DASH}</span>

/** Who is signed in on the PC now ("BSM", "anil, ravi +2"), a hint while no user is set. Null when nobody / unknown. */
function signedInNow(d: Pick<DeviceDetail, 'users' | 'logged_in_user'>): string | null {
  const names = [...new Set((d.users ?? []).map((u) => u.username).filter(Boolean))]
  if (names.length) return names.length > 3 ? `${names.slice(0, 3).join(', ')} +${names.length - 3}` : names.join(', ')
  const li = d.logged_in_user?.trim()
  return li ? (li.split('\\').pop() ?? li) : null
}

/** "Branch → Room" of what the PC last sent, or null. */
function enrollmentPlace(d: DeviceDetail): string | null {
  const e = d.enrollment
  if (!e?.room_name) return null
  return `${e.branch_name ? `${e.branch_name} → ` : ''}${e.room_name}`
}

/** "From Orbit Setup, 30 Sep 2026, 10:15 · asked for Head Office → Sales" */
function enrollmentLine(d: DeviceDetail): string | undefined {
  const e = d.enrollment
  if (!e) return undefined
  const where = enrollmentPlace(d)
  const when = absoluteTime(e.updated_at)
  const from = e.source === 'pc' ? `Changed on the PC, ${when}` : e.source === 'admin' ? `Room chosen by IT before approval, ${when}` : `From Orbit Setup, ${when}`
  return where ? `${from} · asked for ${where}` : from
}

type TextKey = 'alias' | 'assigned_user' | 'department' | 'asset_tag' | 'notes'

/**
 * Edit details after approval: every field the PC's user typed in Orbit Setup or "Change details" (name, room, user,
 * department, asset tag, notes, category) and the consent (read only). Taking market-hours protection away needs the
 * power right and "Confirm it's you" (the API asks for it by itself).
 */
function EditDetailsDialog({ d, onClose }: { d: DeviceDetail; onClose: () => void }) {
  const qc = useQueryClient()
  const toast = useToast()
  const { can } = useAuth()
  const tree = useTree()
  const categories = useCategories(true)
  const [alias, setAlias] = useState(d.alias ?? '')
  const [user, setUser] = useState(d.assigned_user ?? '')
  const [department, setDepartment] = useState(d.department ?? '')
  const [assetTag, setAssetTag] = useState(d.asset_tag ?? '')
  const [notes, setNotes] = useState(d.notes ?? '')
  const [room, setRoom] = useState(d.room_id != null ? String(d.room_id) : '')
  const [category, setCategory] = useState(d.category ? String(d.category.id) : '')
  const current = d.category ?? null
  const cats = categories.data?.items ?? []
  const ownCat = current && !cats.some((c) => c.id === current.id) ? current : null
  // Without the power right, the choices that would take the protection away are shown but can't be picked.
  const locked = (c: { market_hours_guard: boolean } | null) => removesProtection(current, c) && !can('power.control')
  const visibleRooms = new Set((tree.data ?? []).flatMap((b) => b.rooms.map((r) => r.id)))
  const asked = enrollmentPlace(d)

  const save = useMutation({
    mutationFn: () => {
      const body: DeviceDetailsInput = {}
      const set = (k: TextKey, value: string, before: string | null | undefined) => {
        const v = cleanField(value)
        if (v !== (before ?? null)) body[k] = v
      }
      set('alias', alias, d.alias)
      set('assigned_user', user, d.assigned_user)
      set('department', department, d.department)
      set('asset_tag', assetTag, d.asset_tag)
      set('notes', notes, d.notes)
      if (room && Number(room) !== d.room_id) body.room_id = Number(room)
      if (category !== (current ? String(current.id) : '')) body.category_id = selectToCategoryId(category)
      return setupApi.updateDetails(d.id, body)
    },
    onSuccess: () => {
      toast.success('Details saved')
      onClose()
    },
    onSettled: () => {
      for (const key of ['device', 'devices', 'pending', 'tree', 'power-info', 'device-categories'])
        void qc.invalidateQueries({ queryKey: [key] })
    },
  })
  const submit = (e: FormEvent) => {
    e.preventDefault()
    save.mutate()
  }
  const textarea =
    'min-h-16 w-full rounded-md border border-border-strong bg-surface px-2.5 py-1.5 text-base text-text placeholder:text-subtle transition-colors duration-[120ms] hover:border-muted focus-visible:border-ring dark:bg-surface-2'

  return (
    <Dialog
      open
      onOpenChange={(v) => (v ? null : onClose())}
      title={`Details of ${d.hostname}`}
      description="The name here is shown next to the Windows name, which stays the same. Empty fields are cleared."
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button type="submit" form="device-details" variant="primary" loading={save.isPending}>
            Save
          </Button>
        </>
      }
    >
      <form id="device-details" onSubmit={submit} className="flex flex-col gap-4">
        <dl className="grid grid-cols-1 gap-x-6 gap-y-3 sm:grid-cols-2">
          <Item label="Windows name">
            <span className="font-mono">{d.hostname}</span>
          </Item>
          <Item label="Consent">
            <span className="text-sm">
              {consentLine(d.consent)}
              {d.consent?.version ? <span className="text-xs text-muted"> · text of {d.consent.version}</span> : null}
            </span>
          </Item>
        </dl>
        <Field label="Name" help="A friendly name, e.g. “Reception desk”.">
          {(p) => <Input {...p} autoFocus maxLength={DETAIL_LIMITS.alias} value={alias} onChange={(e) => setAlias(e.target.value)} />}
        </Field>
        <Field
          label="Room"
          help={asked && d.enrollment?.source === 'pc' && d.enrollment.room_name !== d.room_name ? `Asked for on the PC: ${asked}` : 'Moves the device to this room.'}
        >
          {(p) => (
            <NativeSelect {...p} value={room} onChange={(e) => setRoom(e.target.value)}>
              {room === '' ? <option value="">No room</option> : null}
              {/* Its room stays listed even when it is outside your access. */}
              {d.room_id != null && !visibleRooms.has(d.room_id) ? (
                <option value={d.room_id}>{`${d.branch_name ?? ''} → ${d.room_name ?? ''}`}</option>
              ) : null}
              {(tree.data ?? []).map((b) => (
                <optgroup key={b.id} label={b.name}>
                  {b.rooms.map((r) => (
                    <option key={r.id} value={r.id}>
                      {b.name} → {r.name}
                    </option>
                  ))}
                </optgroup>
              ))}
            </NativeSelect>
          )}
        </Field>
        <div className="grid gap-4 sm:grid-cols-2">
          <Field label="User" help={signedInNow(d) ? `Who normally uses it. Signed in now: ${signedInNow(d)}` : 'Who normally uses it.'}>
            {(p) => <Input {...p} maxLength={DETAIL_LIMITS.assigned_user} value={user} onChange={(e) => setUser(e.target.value)} />}
          </Field>
          <Field label="Department">
            {(p) => (
              <Input {...p} maxLength={DETAIL_LIMITS.department} value={department} onChange={(e) => setDepartment(e.target.value)} />
            )}
          </Field>
          <Field label="Asset tag">
            {(p) => (
              <Input {...p} className="font-mono" maxLength={DETAIL_LIMITS.asset_tag} value={assetTag} onChange={(e) => setAssetTag(e.target.value)} />
            )}
          </Field>
          <Field label="Category" help={current?.market_hours_guard ? PROTECTED_HINT : undefined}>
            {(p) => (
              <NativeSelect {...p} value={category} disabled={categories.isLoading} onChange={(e) => setCategory(e.target.value)}>
                <option value="" disabled={locked(null)}>
                  {NO_CATEGORY_LABEL}
                </option>
                {ownCat ? <option value={ownCat.id}>{categoryText(ownCat)}</option> : null}
                {cats.map((c) => (
                  <option key={c.id} value={c.id} disabled={locked(c)}>
                    {categoryText(c)}
                  </option>
                ))}
              </NativeSelect>
            )}
          </Field>
        </div>
        <Field label="Notes">
          {(p) => <textarea {...p} className={textarea} maxLength={DETAIL_LIMITS.notes} value={notes} onChange={(e) => setNotes(e.target.value)} />}
        </Field>
        {save.isError && !isStepUpCancelled(save.error) ? (
          <p role="alert" className="text-sm text-crit">
            {describeError(save.error, 'Could not save the details')}
          </p>
        ) : null}
      </form>
    </Dialog>
  )
}

export function DeviceAssignmentCard({ d }: { d: DeviceDetail }) {
  const { can } = useAuth()
  const [editing, setEditing] = useState(false)
  const canEdit = can('devices.manage') && !d.view_only && d.state !== 'retired'
  const agentType = AGENT_DEVICE_TYPES.includes(d.type)
  const hasAny = !!(d.alias || d.assigned_user || d.department || d.asset_tag || d.consent || d.enrollment)
  if (!hasAny && !canEdit) return null

  return (
    <Card className="mb-4" data-testid="pc-details">
      <CardHeader
        title="PC details"
        description={enrollmentLine(d)}
        actions={
          canEdit ? (
            <Button size="sm" icon={<Pencil />} onClick={() => setEditing(true)}>
              Edit details
            </Button>
          ) : null
        }
      />
      <CardBody>
        <dl className="grid grid-cols-2 gap-x-6 gap-y-3 md:grid-cols-3 xl:grid-cols-6">
          <Item label="Name">{d.alias ?? none}</Item>
          <Item label="Windows name">
            <span className="font-mono">{d.hostname}</span>
          </Item>
          <Item label="User">
            {d.assigned_user ??
              (signedInNow(d) ? (
                <span className="flex flex-col">
                  <span className="text-subtle">Not set</span>
                  <span className="text-xs text-muted">Signed in now: {signedInNow(d)}</span>
                </span>
              ) : (
                none
              ))}
          </Item>
          <Item label="Department">{d.department ?? none}</Item>
          <Item label="Asset tag">{d.asset_tag ? <span className="font-mono">{d.asset_tag}</span> : none}</Item>
          {agentType ? (
            <Item label="Consent">
              {d.consent ? (
                <span className="flex flex-col items-start gap-1">
                  <StatusBadge status={{ kind: 'ok', label: 'Agreed at install' }} />
                  <span className="text-xs text-muted">
                    {d.consent.by ?? 'The PC’s user'} · {absoluteTime(d.consent.at)}
                    {d.consent.version ? ` · text of ${d.consent.version}` : ''}
                  </span>
                </span>
              ) : (
                <StatusBadge status={{ kind: 'unknown', label: 'No consent recorded' }} />
              )}
            </Item>
          ) : null}
          {/* Notes: shown in the Overview's details below (edited here too). */}
        </dl>
      </CardBody>
      {editing ? <EditDetailsDialog d={d} onClose={() => setEditing(false)} /> : null}
    </Card>
  )
}
