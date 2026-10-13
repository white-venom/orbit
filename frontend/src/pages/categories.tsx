// Admin → Categories (super admins): the device categories in order, with add, rename, recolour, market-hours
// protection, move up/down and delete. Changing protection and deleting ask "Confirm it's you" (lib/api.ts does that).
import { useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { AlertTriangle, ArrowDown, ArrowUp, Lock, Pencil, Plus, Trash2 } from 'lucide-react'
import {
  categoryApi,
  CATEGORIES_HINT,
  categoryClasses,
  colorLabel,
  DEFAULT_COLORS,
  inUseCount,
  moveId,
  useCategories,
  type DeviceCategory,
} from '@/lib/categories'
import { isStepUpCancelled } from '@/lib/step-up'
import { cn } from '@/lib/utils'
import { Card } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { Dialog, ConfirmDialog } from '@/components/ui/dialog'
import { Checkbox, Field, Input } from '@/components/ui/form'
import { EmptyState, ErrorState, PageHeader } from '@/components/ui/feedback'
import { DataTable, type Column } from '@/components/ui/data-table'
import { StatusBadge } from '@/components/ui/status'
import { Tooltip } from '@/components/ui/tooltip'
import { useToast } from '@/components/ui/toast'
import { CategoryPill } from '@/components/category-pill'
import { ExportButton } from '@/components/export/export-button'

export function CategoriesPage() {
  const q = useCategories()
  const qc = useQueryClient()
  const toast = useToast()
  const [editing, setEditing] = useState<DeviceCategory | 'new' | null>(null)
  const [deleting, setDeleting] = useState<DeviceCategory | null>(null)
  // After a "category in use" refusal: how many devices would be left without a category.
  const [leaveCount, setLeaveCount] = useState<number | null>(null)
  const items = q.data?.items ?? []
  const colors = q.data?.colors?.length ? q.data.colors : DEFAULT_COLORS

  const refresh = () => {
    for (const key of ['device-categories', 'devices', 'device', 'pending', 'power-info'])
      void qc.invalidateQueries({ queryKey: [key] })
  }

  const reorder = useMutation({
    mutationFn: (ids: number[]) => categoryApi.order(ids),
    onSuccess: (r) => qc.setQueryData(['device-categories'], r),
    onError: (e) => toast.error(e instanceof Error ? e.message : 'Could not change the order'),
  })

  const remove = useMutation({
    mutationFn: (v: { c: DeviceCategory; leave: boolean }) => categoryApi.remove(v.c.id, v.leave),
    onSuccess: (_, v) => {
      toast.success(`Deleted "${v.c.name}"`)
      setDeleting(null)
      setLeaveCount(null)
      refresh()
    },
    onError: (e) => {
      const n = inUseCount(e)
      if (n !== null) setLeaveCount(n)
      else if (!isStepUpCancelled(e)) toast.error(e instanceof Error ? e.message : 'Could not delete the category')
    },
  })

  const ids = items.map((c) => c.id)
  const cols: Column<DeviceCategory>[] = [
    {
      key: 'order',
      header: <span className="sr-only">Order</span>,
      cell: (c) => (
        <span className="inline-flex gap-1">
          <Button
            size="icon-sm"
            variant="ghost"
            aria-label={`Move ${c.name} up`}
            disabled={ids[0] === c.id || reorder.isPending}
            onClick={() => reorder.mutate(moveId(ids, c.id, -1))}
          >
            <ArrowUp />
          </Button>
          <Button
            size="icon-sm"
            variant="ghost"
            aria-label={`Move ${c.name} down`}
            disabled={ids[ids.length - 1] === c.id || reorder.isPending}
            onClick={() => reorder.mutate(moveId(ids, c.id, 1))}
          >
            <ArrowDown />
          </Button>
        </span>
      ),
    },
    {
      key: 'name',
      header: 'Category',
      cell: (c) => (
        <span className="flex flex-wrap items-center gap-2">
          <CategoryPill category={c} />
          {c.built_in ? (
            <Tooltip content="Built in: it can't be renamed, unprotected or deleted. You can still change its colour and place.">
              <span className="inline-flex">
                <StatusBadge status={{ kind: 'info', label: 'Built in' }} />
              </span>
            </Tooltip>
          ) : null}
        </span>
      ),
    },
    {
      key: 'guard',
      header: 'Protected during market hours',
      cell: (c) =>
        c.market_hours_guard ? <StatusBadge status={{ kind: 'ok', label: 'Protected' }} /> : <span className="text-subtle">No</span>,
      hideBelow: 'md',
    },
    {
      key: 'devices',
      header: 'Devices',
      align: 'right',
      sort: (c) => c.devices,
      cell: (c) => c.devices,
    },
    {
      key: 'actions',
      header: <span className="sr-only">Actions</span>,
      align: 'right',
      cell: (c) => (
        <span className="inline-flex gap-1">
          <Button size="sm" icon={<Pencil />} aria-label={`Edit ${c.name}`} onClick={() => setEditing(c)}>
            Edit
          </Button>
          {c.built_in ? (
            <Tooltip content="The built-in category can't be deleted">
              <span className="inline-flex">
                <Button size="sm" variant="ghost" icon={<Lock />} disabled aria-label={`${c.name} can't be deleted`} />
              </span>
            </Tooltip>
          ) : (
            <Button size="sm" variant="danger" icon={<Trash2 />} aria-label={`Delete ${c.name}`} onClick={() => setDeleting(c)}>
              Delete
            </Button>
          )}
        </span>
      ),
    },
  ]

  return (
    <div className="mx-auto max-w-[1100px]">
      <PageHeader
        title="Categories"
        description={CATEGORIES_HINT}
        actions={
          <>
            <ExportButton page="categories" />
            <Button variant="primary" icon={<Plus />} onClick={() => setEditing('new')}>
              Add category
            </Button>
          </>
        }
      />
      <Card>
        {q.isError && !q.data ? (
          <ErrorState error={q.error} onRetry={() => void q.refetch()} />
        ) : (
          <DataTable
            caption="Device categories"
            rows={q.data ? items : undefined}
            loading={q.isLoading}
            columns={cols}
            rowKey={(c) => c.id}
            empty={<EmptyState title="No categories yet">Add one to group devices, for example Dealer desk or Back office.</EmptyState>}
          />
        )}
      </Card>
      {editing ? (
        <CategoryDialog
          key={editing === 'new' ? 'new' : editing.id}
          category={editing === 'new' ? null : editing}
          colors={colors}
          onClose={() => setEditing(null)}
          onDone={refresh}
        />
      ) : null}
      <ConfirmDialog
        open={deleting !== null && leaveCount === null}
        onOpenChange={(v) => !v && setDeleting(null)}
        title={`Delete the category ${deleting?.name ?? ''}?`}
        body={
          deleting?.market_hours_guard
            ? 'It is protected during market hours. Deleting it removes that protection from any device still in it. You will be asked to confirm it is you.'
            : 'You will be asked to confirm it is you.'
        }
        confirmLabel="Delete category"
        loading={remove.isPending}
        onConfirm={() => deleting && remove.mutate({ c: deleting, leave: false })}
      />
      <ConfirmDialog
        open={deleting !== null && leaveCount !== null}
        onOpenChange={(v) => {
          if (!v) {
            setDeleting(null)
            setLeaveCount(null)
          }
        }}
        title={`${deleting?.name ?? 'This category'} still has devices`}
        body={
          deleting?.market_hours_guard
            ? 'These devices lose the market-hours protection too.'
            : 'The devices stay as they are; they just have no category.'
        }
        confirmLabel={`Delete and leave its ${leaveCount === 1 ? '1 device' : `${leaveCount ?? 0} devices`} without a category`}
        loading={remove.isPending}
        onConfirm={() => deleting && remove.mutate({ c: deleting, leave: true })}
      />
    </div>
  )
}

function CategoryDialog({
  category,
  colors,
  onClose,
  onDone,
}: {
  category: DeviceCategory | null
  colors: string[]
  onClose: () => void
  onDone: () => void
}) {
  const toast = useToast()
  const builtIn = category?.built_in ?? false
  const [name, setName] = useState(category?.name ?? '')
  const [color, setColor] = useState(category?.color ?? colors[0] ?? 'blue')
  const [guard, setGuard] = useState(category?.market_hours_guard ?? false)
  const [touched, setTouched] = useState(false)
  const [serverError, setServerError] = useState<string | null>(null)
  const trimmed = name.trim()
  const nameError = touched && !trimmed ? 'Enter a name' : null

  const save = useMutation({
    mutationFn: () => {
      if (!category) return categoryApi.create({ name: trimmed, color, market_hours_guard: guard })
      // Only what changed (the server records the changes, and a protection change needs the confirmation).
      return categoryApi.update(category.id, {
        ...(!builtIn && trimmed !== category.name ? { name: trimmed } : {}),
        ...(color !== category.color ? { color } : {}),
        ...(!builtIn && guard !== category.market_hours_guard ? { market_hours_guard: guard } : {}),
      })
    },
    onSuccess: (c) => {
      toast.success(category ? `Saved "${c.name}"` : `Added "${c.name}"`)
      onDone()
      onClose()
    },
    onError: (e) => {
      if (!isStepUpCancelled(e)) setServerError(e instanceof Error ? e.message : 'Could not save the category')
    },
  })

  function submit() {
    setTouched(true)
    setServerError(null)
    if (trimmed) save.mutate()
  }

  return (
    <Dialog
      open
      onOpenChange={(v) => !v && onClose()}
      title={category ? `Edit ${category.name}` : 'Add a category'}
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="primary" onClick={submit} loading={save.isPending}>
            {category ? 'Save' : 'Add category'}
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
        <Field label="Name" error={nameError} help={builtIn ? 'The built-in category keeps its name.' : undefined}>
          {(p) => (
            <Input {...p} value={name} maxLength={64} disabled={builtIn} autoFocus={!builtIn} onChange={(e) => setName(e.target.value)} />
          )}
        </Field>
        <div role="radiogroup" aria-label="Colour" className="flex flex-col gap-1.5">
          <span className="text-sm font-medium text-text">Colour</span>
          <div className="flex flex-wrap gap-2">
            {colors.map((c) => (
              <button
                key={c}
                type="button"
                role="radio"
                aria-checked={color === c}
                aria-label={colorLabel(c)}
                title={colorLabel(c)}
                onClick={() => setColor(c)}
                className={cn(
                  'flex size-8 items-center justify-center rounded-md border-2 transition-colors',
                  color === c ? 'border-ring' : 'border-transparent hover:border-border-strong',
                )}
              >
                <span className={cn('size-5 rounded-full', categoryClasses(c).dot)} aria-hidden />
              </button>
            ))}
          </div>
        </div>
        {builtIn ? (
          <p className="text-sm text-muted">This category is always protected during market hours.</p>
        ) : (
          <Checkbox
            checked={guard}
            onCheckedChange={setGuard}
            label="Protected during market hours"
            description="Restart, shutdown, sleep and Windows updates are refused while the market is open. Turning it on or off asks you to confirm it is you."
          />
        )}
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
