// The category on a device page: a pill in the badge row (no extra line, so the header keeps its height). With
// devices.manage the pill opens a small dialog to move the device to another category. Taking market-hours protection
// away needs the power right and "Confirm it's you" (the API asks for that by itself).
import { useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { Info, Tag } from 'lucide-react'
import { api } from '@/lib/api'
import { useAuth } from '@/lib/auth'
import {
  categoryText,
  NO_CATEGORY_LABEL,
  PROTECTED_HINT,
  removesProtection,
  selectToCategoryId,
  useCategories,
} from '@/lib/categories'
import { isStepUpCancelled } from '@/lib/step-up'
import type { DeviceCategoryRef, DeviceDetail } from '@/lib/types'
import { cn } from '@/lib/utils'
import { CategoryPill } from '@/components/category-pill'
import { Button } from '@/components/ui/button'
import { Dialog } from '@/components/ui/dialog'
import { Field, NativeSelect } from '@/components/ui/form'
import { useToast } from '@/components/ui/toast'
import { Tooltip } from '@/components/ui/tooltip'

export function DeviceCategoryChip({ d }: { d: DeviceDetail }) {
  const { can } = useAuth()
  const [open, setOpen] = useState(false)
  const canChange = can('devices.manage') && !d.view_only && d.state === 'approved'
  const current = d.category ?? null

  if (!canChange) return current ? <CategoryPill category={current} /> : null
  return (
    <>
      <Tooltip content={current?.market_hours_guard ? `${PROTECTED_HINT} Click to change the category.` : 'Change the category'}>
        <button
          type="button"
          className="inline-flex rounded-sm focus-visible:outline focus-visible:outline-2 focus-visible:outline-ring"
          aria-label={`Category: ${current ? current.name : NO_CATEGORY_LABEL}. Change it`}
          onClick={() => setOpen(true)}
        >
          {current ? (
            <CategoryPill category={current} plain />
          ) : (
            <span className="inline-flex h-5 items-center gap-1 rounded-sm border border-dashed border-border-strong px-1.5 text-xs text-muted">
              <Tag className="size-3" aria-hidden />
              Set category
            </span>
          )}
        </button>
      </Tooltip>
      {open ? <CategoryDialog d={d} current={current} onClose={() => setOpen(false)} /> : null}
    </>
  )
}

function CategoryDialog({ d, current, onClose }: { d: DeviceDetail; current: DeviceCategoryRef | null; onClose: () => void }) {
  const { can } = useAuth()
  const qc = useQueryClient()
  const toast = useToast()
  const categories = useCategories(true)
  const canUnprotect = can('power.control')
  const [value, setValue] = useState(current ? String(current.id) : '')
  const items = categories.data?.items ?? []
  // Without the power right, the choices that would take the protection away are shown but can't be picked.
  const locked = (c: { market_hours_guard: boolean } | null) => removesProtection(current, c) && !canUnprotect

  const change = useMutation({
    mutationFn: (categoryId: number | null) => api.updateDevice(d.id, { category_id: categoryId }),
    onSuccess: (r) => {
      toast.success(r.category ? `${d.hostname} is now in "${r.category.name}"` : `${d.hostname} has no category now`)
      onClose()
    },
    onError: (e) => {
      if (!isStepUpCancelled(e)) toast.error(e instanceof Error ? e.message : 'Could not change the category')
    },
    onSettled: () => {
      for (const key of ['device', 'devices', 'power-info', 'device-categories', 'pending', 'overview'])
        void qc.invalidateQueries({ queryKey: [key] })
    },
  })

  const unchanged = value === (current ? String(current.id) : '')
  return (
    <Dialog
      open
      onOpenChange={(v) => !v && onClose()}
      title={`Category of ${d.alias || d.hostname}`}
      description="What this PC is used for. Admin › Categories keeps the list."
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="primary" loading={change.isPending} disabled={unchanged} onClick={() => change.mutate(selectToCategoryId(value))}>
            Save
          </Button>
        </>
      }
    >
      <Field label="Category">
        {(p) => (
          <NativeSelect {...p} value={value} disabled={categories.isLoading} onChange={(e) => setValue(e.target.value)}>
            <option value="" disabled={locked(null)}>
              {NO_CATEGORY_LABEL}
            </option>
            {/* The device's own category stays listed even while the list loads. */}
            {current && !items.some((c) => c.id === current.id) ? <option value={current.id}>{categoryText(current)}</option> : null}
            {items.map((c) => (
              <option key={c.id} value={c.id} disabled={locked(c)}>
                {categoryText(c)}
              </option>
            ))}
          </NativeSelect>
        )}
      </Field>
      {current?.market_hours_guard ? (
        <p className={cn('mt-3 flex items-start gap-2 text-sm', canUnprotect ? 'text-muted' : 'text-subtle')}>
          <Info className="mt-0.5 size-4 shrink-0" aria-hidden />
          {canUnprotect
            ? 'Moving it to a category that is not protected lets it be restarted in market hours again; Orbit asks you to confirm it is you.'
            : 'Only staff with the power right can move this PC out of a protected category.'}
        </p>
      ) : null}
    </Dialog>
  )
}
