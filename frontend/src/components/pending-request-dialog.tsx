// T6: a waiting PC's request on the Pending page: everything its user typed in Orbit Setup or the tray's "Change
// details" (name, the room asked for, user, department, asset tag, notes, category, the consent) with the install
// code's name and the versions that sent it. IT with the approve right (devices.manage) changes it here before
// approving (PATCH /devices/{id}/request: the device and what the PC sent get the new values; audited).
import { useState, type FormEvent, type ReactNode } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useTree } from '@/lib/queries'
import { categoryText, NO_CATEGORY_LABEL, useCategories } from '@/lib/categories'
import { absoluteTime, DASH } from '@/lib/format'
import { hasChanges, requestChanges, requestForm, requestedPlace, requestSourceText, type RequestForm } from '@/lib/pending-request'
import { consentLine, deviceNames, describeError, DETAIL_LIMITS, setupApi } from '@/lib/setup'
import type { DeviceSummary } from '@/lib/types'
import { Button } from '@/components/ui/button'
import { Dialog } from '@/components/ui/dialog'
import { Field, Input, NativeSelect } from '@/components/ui/form'
import { StatusBadge } from '@/components/ui/status'
import { useToast } from '@/components/ui/toast'
import { CategoryPill } from '@/components/category-pill'

function Item({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="flex min-w-0 flex-col gap-0.5">
      <dt className="text-xs text-muted">{label}</dt>
      <dd className="min-w-0 break-words text-sm text-text">{children}</dd>
    </div>
  )
}

const none = <span className="text-subtle">{DASH}</span>
const textarea =
  'min-h-16 w-full rounded-md border border-border-strong bg-surface px-2.5 py-1.5 text-base text-text placeholder:text-subtle transition-colors duration-[120ms] hover:border-muted focus-visible:border-ring dark:bg-surface-2'

/** What can't be changed here: the Windows name, the code, the versions, the consent and when it asked. */
function RequestFacts({ d }: { d: DeviceSummary }) {
  const versions = [d.request_agent_version ? `Agent ${d.request_agent_version}` : null, d.request_setup_version ? `Setup ${d.request_setup_version}` : null]
    .filter(Boolean)
    .join(' · ')
  return (
    <dl className="grid grid-cols-1 gap-x-6 gap-y-3 sm:grid-cols-2">
      <Item label="Windows name">
        <span className="font-mono">{d.setup_request?.hostname ?? d.hostname}</span>
      </Item>
      <Item label="Asked">{d.requested_at ? absoluteTime(d.requested_at) : none}</Item>
      <Item label="Install code">{d.request_code ?? none}</Item>
      <Item label="Agent / Setup">{versions || none}</Item>
      <Item label="Consent">
        {d.consent ? (
          <span className="flex flex-col items-start gap-1">
            <StatusBadge status={{ kind: 'ok', label: 'Agreed at install' }} />
            <span className="text-xs text-muted">
              {consentLine(d.consent)}
              {d.consent.version ? ` · text of ${d.consent.version}` : ''}
            </span>
          </span>
        ) : (
          <StatusBadge status={{ kind: 'unknown', label: 'No consent recorded' }} />
        )}
      </Item>
    </dl>
  )
}

/** The values the PC sent, read only (staff who may not approve). */
function RequestValues({ d }: { d: DeviceSummary }) {
  return (
    <dl className="grid grid-cols-1 gap-x-6 gap-y-3 sm:grid-cols-2">
      <Item label="Name">{d.alias ?? none}</Item>
      <Item label="Room asked for">{requestedPlace(d.setup_request) ?? none}</Item>
      <Item label="User">{d.assigned_user ?? none}</Item>
      <Item label="Department">{d.department ?? none}</Item>
      <Item label="Asset tag">{d.asset_tag ? <span className="font-mono">{d.asset_tag}</span> : none}</Item>
      <Item label="Category">{d.category ? <CategoryPill category={d.category} /> : <span className="text-subtle">{NO_CATEGORY_LABEL}</span>}</Item>
      <Item label="Notes">
        <span className="whitespace-pre-line">{d.setup_request?.notes ?? DASH}</span>
      </Item>
    </dl>
  )
}

export function PendingRequestDialog({ d, canEdit, onClose }: { d: DeviceSummary; canEdit: boolean; onClose: () => void }) {
  const qc = useQueryClient()
  const toast = useToast()
  const tree = useTree()
  const categories = useCategories(canEdit)
  const [f, setF] = useState<RequestForm>(() => requestForm(d))
  const set = (k: keyof RequestForm) => (e: { target: { value: string } }) => setF((x) => ({ ...x, [k]: e.target.value }))
  const changes = requestChanges(d, f)
  const agent = d.discovered_by === 'agent'
  const names = deviceNames(d)

  const save = useMutation({
    mutationFn: () => setupApi.updateRequest(d.id, changes),
    onSuccess: () => {
      toast.success(`Request of ${names.primary} saved`)
      void qc.invalidateQueries({ queryKey: ['pending'] })
      void qc.invalidateQueries({ queryKey: ['device', d.id] })
      void qc.invalidateQueries({ queryKey: ['devices'] })
      onClose()
    },
  })
  const submit = (e: FormEvent) => {
    e.preventDefault()
    if (hasChanges(changes)) save.mutate()
    else onClose()
  }

  const asked = d.setup_request?.room_id ?? null
  const visibleRooms = new Set((tree.data ?? []).flatMap((b) => b.rooms.map((r) => r.id)))
  const cats = categories.data?.items ?? []
  const ownCat = d.category && !cats.some((c) => c.id === d.category?.id) ? d.category : null

  return (
    <Dialog
      open
      size="detail"
      onOpenChange={(v) => (v ? null : onClose())}
      title={`Request of ${names.primary}`}
      description={requestSourceText(d.setup_request) ?? 'This PC sent no details of its own (no Orbit Setup request).'}
      footer={
        canEdit ? (
          <>
            <Button onClick={onClose}>Cancel</Button>
            <Button type="submit" form="pending-request" variant="primary" loading={save.isPending}>
              Save
            </Button>
          </>
        ) : (
          <Button onClick={onClose}>Close</Button>
        )
      }
    >
      <div className="flex flex-col gap-5" data-testid="pending-request">
        <RequestFacts d={d} />
        <div className="border-t border-border pt-4">
          {canEdit ? (
            <form id="pending-request" onSubmit={submit} className="flex flex-col gap-4">
              <p className="text-xs text-subtle">
                What the PC sent. Changes here are saved before approval and are used when it is approved; the PC keeps
                waiting under Pending.
              </p>
              <Field label="Name" help="A friendly name, shown next to the Windows name.">
                {(p) => <Input {...p} autoFocus maxLength={DETAIL_LIMITS.alias} value={f.alias} onChange={set('alias')} />}
              </Field>
              {agent ? (
                <Field label="Room asked for" help="“Approve to the requested room” puts the PC here.">
                  {(p) => (
                    <NativeSelect {...p} value={f.room} onChange={set('room')}>
                      <option value="" disabled={asked != null}>
                        No room asked for
                      </option>
                      {/* A room outside your access stays listed while it is the one asked for. */}
                      {asked != null && !visibleRooms.has(asked) ? (
                        <option value={asked}>{requestedPlace(d.setup_request) ?? `Room ${asked}`}</option>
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
              ) : null}
              <div className="grid gap-4 sm:grid-cols-2">
                <Field label="User" help="Who normally uses it.">
                  {(p) => <Input {...p} maxLength={DETAIL_LIMITS.assigned_user} value={f.assigned_user} onChange={set('assigned_user')} />}
                </Field>
                <Field label="Department">
                  {(p) => <Input {...p} maxLength={DETAIL_LIMITS.department} value={f.department} onChange={set('department')} />}
                </Field>
                <Field label="Asset tag">
                  {(p) => <Input {...p} className="font-mono" maxLength={DETAIL_LIMITS.asset_tag} value={f.asset_tag} onChange={set('asset_tag')} />}
                </Field>
                <Field label="Category">
                  {(p) => (
                    <NativeSelect {...p} value={f.category} onChange={set('category')}>
                      <option value="">{NO_CATEGORY_LABEL}</option>
                      {ownCat ? <option value={ownCat.id}>{categoryText(ownCat)}</option> : null}
                      {cats.map((c) => (
                        <option key={c.id} value={c.id}>
                          {categoryText(c)}
                        </option>
                      ))}
                    </NativeSelect>
                  )}
                </Field>
              </div>
              <Field label="Notes">
                {(p) => <textarea {...p} className={textarea} maxLength={DETAIL_LIMITS.notes} value={f.notes} onChange={set('notes')} />}
              </Field>
              {save.isError ? (
                <p role="alert" className="text-sm text-crit">
                  {describeError(save.error, 'Could not save the request')}
                </p>
              ) : null}
            </form>
          ) : (
            <RequestValues d={d} />
          )}
        </div>
      </div>
    </Dialog>
  )
}
