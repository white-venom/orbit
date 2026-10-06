// The PC's details from Orbit Setup (alias, user, department, asset tag, notes) and the user's one-time consent, at the
// top of the device page's Overview tab. devices.manage edits them (PATCH /devices/{id}); the Windows name stays.
import { useState, type FormEvent, type ReactNode } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { Pencil } from 'lucide-react'
import { useAuth } from '@/lib/auth'
import { absoluteTime, DASH } from '@/lib/format'
import { cleanField, DETAIL_LIMITS, describeError, setupApi, type DeviceDetailsInput } from '@/lib/setup'
import { AGENT_DEVICE_TYPES } from '@/lib/status'
import type { DeviceDetail } from '@/lib/types'
import { Button } from '@/components/ui/button'
import { Card, CardBody, CardHeader } from '@/components/ui/card'
import { Dialog } from '@/components/ui/dialog'
import { Field, Input } from '@/components/ui/form'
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

/** "From Orbit Setup, 30 Sep 2026, 10:15 · asked for Head Office → Sales" */
function enrollmentLine(d: DeviceDetail): string | undefined {
  const e = d.enrollment
  if (!e) return undefined
  const where = e.room_name ? `${e.branch_name ? `${e.branch_name} → ` : ''}${e.room_name}` : null
  const from = e.source === 'pc' ? `Changed on the PC, ${absoluteTime(e.updated_at)}` : `From Orbit Setup, ${absoluteTime(e.updated_at)}`
  return where ? `${from} · asked for ${where}` : from
}

function EditDetailsDialog({ d, onClose }: { d: DeviceDetail; onClose: () => void }) {
  const qc = useQueryClient()
  const toast = useToast()
  const [alias, setAlias] = useState(d.alias ?? '')
  const [user, setUser] = useState(d.assigned_user ?? '')
  const [department, setDepartment] = useState(d.department ?? '')
  const [assetTag, setAssetTag] = useState(d.asset_tag ?? '')
  const [notes, setNotes] = useState(d.notes ?? '')

  const save = useMutation({
    mutationFn: () => {
      const body: DeviceDetailsInput = {}
      const set = <K extends keyof DeviceDetailsInput>(k: K, value: string, before: string | null | undefined) => {
        const v = cleanField(value)
        if (v !== (before ?? null)) body[k] = v
      }
      set('alias', alias, d.alias)
      set('assigned_user', user, d.assigned_user)
      set('department', department, d.department)
      set('asset_tag', assetTag, d.asset_tag)
      set('notes', notes, d.notes)
      return setupApi.updateDetails(d.id, body)
    },
    onSuccess: () => {
      toast.success('Details saved')
      void qc.invalidateQueries({ queryKey: ['device', d.id] })
      void qc.invalidateQueries({ queryKey: ['devices'] })
      void qc.invalidateQueries({ queryKey: ['pending'] })
      onClose()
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
        <Field label="Name" help="A friendly name, e.g. “Reception desk”.">
          {(p) => <Input {...p} autoFocus maxLength={DETAIL_LIMITS.alias} value={alias} onChange={(e) => setAlias(e.target.value)} />}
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
        </div>
        <Field label="Asset tag">
          {(p) => (
            <Input {...p} className="font-mono" maxLength={DETAIL_LIMITS.asset_tag} value={assetTag} onChange={(e) => setAssetTag(e.target.value)} />
          )}
        </Field>
        <Field label="Notes">
          {(p) => <textarea {...p} className={textarea} maxLength={DETAIL_LIMITS.notes} value={notes} onChange={(e) => setNotes(e.target.value)} />}
        </Field>
        {save.isError ? (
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
