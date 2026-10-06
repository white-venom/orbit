// PC placement: the IP addresses that belong to one room ("add IPs room wise"). A PC with an address in a room's range is
// seen in that room. Opened from the Locations page.
import { useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { Plus, Trash2 } from 'lucide-react'
import { parseRangeInput, placementApi, rangeText, useRoomRanges } from '@/lib/placement'
import { plural } from '@/lib/locations'
import type { Room } from '@/lib/types'
import { Dialog } from '@/components/ui/dialog'
import { Button } from '@/components/ui/button'
import { Field, Input } from '@/components/ui/form'
import { ErrorState, Skeleton } from '@/components/ui/feedback'
import { Tooltip } from '@/components/ui/tooltip'
import { useToast } from '@/components/ui/toast'
import { Mono } from '@/components/domain'

const errText = (e: unknown, fallback: string) => (e instanceof Error ? e.message : fallback)

export function RoomIpRangesDialog({
  room,
  where,
  canEdit,
  onClose,
}: {
  room: Pick<Room, 'id' | 'name'>
  /** "Head Office → Sales" for the title. */
  where: string
  canEdit: boolean
  onClose: () => void
}) {
  const qc = useQueryClient()
  const toast = useToast()
  const q = useRoomRanges(room.id)
  const [text, setText] = useState('')
  const [label, setLabel] = useState('')
  const [error, setError] = useState<string | null>(null)
  const changed = () => {
    void qc.invalidateQueries({ queryKey: ['placement'] })
    void qc.invalidateQueries({ queryKey: ['tree'] })
  }
  const add = useMutation({
    mutationFn: (b: { start_ip: string; end_ip: string | null; label: string }) => placementApi.addRange(room.id, b),
    onSuccess: (r) => {
      toast.success(`${rangeText(r)} added to ${room.name}`)
      setText('')
      setLabel('')
      changed()
    },
    onError: (e) => setError(errText(e, 'Could not add the range')),
  })
  const remove = useMutation({
    mutationFn: (id: number) => placementApi.deleteRange(room.id, id),
    onSuccess: () => {
      toast.success('Range removed')
      changed()
    },
    onError: (e) => toast.error(errText(e, 'Could not remove the range')),
  })
  const items = q.data?.items

  return (
    <Dialog
      open
      onOpenChange={(v) => !v && onClose()}
      title={`IP ranges of ${room.name}`}
      description={`${where}. A PC with an address in these ranges is seen in this room. Ranges can't overlap.`}
      footer={<Button onClick={onClose}>Close</Button>}
    >
      <div className="flex flex-col gap-4">
        {items ? (
          items.length === 0 ? (
            <p className="rounded-md bg-surface-2 px-3 py-2 text-sm text-muted">No IP ranges yet.</p>
          ) : (
            <ul className="flex flex-col divide-y divide-border rounded-md border border-border" aria-label={`IP ranges of ${room.name}`}>
              {items.map((r) => (
                <li key={r.id} className="flex min-h-10 flex-wrap items-center gap-x-3 gap-y-1 px-3 py-1.5 text-sm">
                  <Mono className="break-all">{rangeText(r)}</Mono>
                  {r.label ? <span className="min-w-0 truncate text-muted">{r.label}</span> : null}
                  {canEdit ? (
                    <Tooltip content="Remove">
                      <Button
                        size="icon-sm"
                        variant="ghost"
                        className="ml-auto"
                        aria-label={`Remove ${rangeText(r)}`}
                        loading={remove.isPending && remove.variables === r.id}
                        onClick={() => remove.mutate(r.id)}
                      >
                        <Trash2 />
                      </Button>
                    </Tooltip>
                  ) : null}
                </li>
              ))}
            </ul>
          )
        ) : q.isError ? (
          <ErrorState error={q.error} onRetry={() => void q.refetch()} />
        ) : (
          <div className="flex flex-col gap-2">
            <Skeleton />
            <Skeleton className="w-2/3" />
          </div>
        )}
        {items && items.length > 0 ? (
          <p className="text-xs text-subtle">
            {plural(items.length, 'range')} · {items.reduce((s, r) => s + r.size, 0)} addresses
          </p>
        ) : null}

        {canEdit ? (
          <form
            className="flex flex-col gap-3 rounded-md border border-border p-3"
            onSubmit={(e) => {
              e.preventDefault()
              setError(null)
              const parsed = parseRangeInput(text)
              if ('error' in parsed) return setError(parsed.error)
              add.mutate({ ...parsed, label: label.trim() })
            }}
          >
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-[1fr_12rem]">
              <Field label="Range" error={error} help="192.168.5.10-192.168.5.40, 192.168.5.0/26 or one address">
                {(p) => (
                  <Input
                    {...p}
                    className="font-mono"
                    value={text}
                    placeholder="192.168.5.10-192.168.5.40"
                    onChange={(e) => {
                      setText(e.target.value)
                      setError(null)
                    }}
                  />
                )}
              </Field>
              <Field label="Label (optional)">
                {(p) => <Input {...p} value={label} maxLength={80} placeholder="Desks 1-30" onChange={(e) => setLabel(e.target.value)} />}
              </Field>
            </div>
            <div className="flex justify-end">
              <Button size="sm" type="submit" variant="primary" icon={<Plus />} loading={add.isPending}>
                Add range
              </Button>
            </div>
          </form>
        ) : (
          <p className="text-xs text-subtle">Only users who can change placement for the whole branch can edit these.</p>
        )}
      </div>
    </Dialog>
  )
}
