import { useState, type KeyboardEvent } from 'react'
import { Building2, ChevronRight, DoorOpen, Layers } from 'lucide-react'
import { cn } from '@/lib/utils'
import type { Branch } from '@/lib/types'

export interface TreeSelection {
  branchId: number | null
  roomId: number | null
}

function Count({ online, total }: { online: number; total: number }) {
  const down = total - online
  return (
    <span className="ml-auto flex shrink-0 items-center gap-1.5 text-xs tabular-nums text-subtle">
      {down > 0 ? <span className="size-1.5 rounded-full bg-crit-dot" aria-label={`${down} offline`} /> : null}
      {online}/{total}
    </span>
  )
}

/** Branch → Room tree (MASTER.md §8). Arrow keys move, Enter selects. */
export function HierarchyTree({
  branches,
  value,
  onChange,
}: {
  branches: Branch[]
  value: TreeSelection
  onChange: (v: TreeSelection) => void
}) {
  const [open, setOpen] = useState<Record<number, boolean>>(() =>
    Object.fromEntries(branches.map((b) => [b.id, b.is_head_office || b.id === value.branchId])),
  )
  const allOnline = branches.reduce((s, b) => s + b.online, 0)
  const allTotal = branches.reduce((s, b) => s + b.total, 0)

  function onKey(e: KeyboardEvent<HTMLDivElement>) {
    const items = Array.from(e.currentTarget.querySelectorAll<HTMLButtonElement>('[data-tree-item]'))
    const i = items.indexOf(document.activeElement as HTMLButtonElement)
    if (e.key === 'ArrowDown') {
      e.preventDefault()
      items[Math.min(items.length - 1, i + 1)]?.focus()
    } else if (e.key === 'ArrowUp') {
      e.preventDefault()
      items[Math.max(0, i - 1)]?.focus()
    } else if (e.key === 'Home') {
      e.preventDefault()
      items[0]?.focus()
    } else if (e.key === 'End') {
      e.preventDefault()
      items[items.length - 1]?.focus()
    }
  }

  const row =
    'flex h-7 w-full items-center gap-1.5 rounded-md pr-2 text-left text-sm transition-colors duration-[120ms] hover:bg-surface-2'
  const sel = 'bg-surface-3 font-medium text-text'

  return (
    <div role="tree" aria-label="Branches and rooms" onKeyDown={onKey} className="flex flex-col gap-0.5">
      <button
        data-tree-item
        role="treeitem"
        aria-selected={!value.branchId && !value.roomId}
        className={cn(row, 'pl-2', !value.branchId && !value.roomId ? sel : 'text-muted')}
        onClick={() => onChange({ branchId: null, roomId: null })}
      >
        <Layers className="size-4 shrink-0 text-subtle" aria-hidden />
        All devices
        <Count online={allOnline} total={allTotal} />
      </button>
      {branches.map((b) => {
        const isOpen = !!open[b.id]
        return (
          <div key={b.id} role="group">
            <div className="flex items-center">
              <button
                type="button"
                aria-label={isOpen ? `Collapse ${b.name}` : `Expand ${b.name}`}
                aria-expanded={isOpen}
                onClick={() => setOpen((o) => ({ ...o, [b.id]: !isOpen }))}
                className="flex size-7 shrink-0 items-center justify-center rounded-md text-subtle hover:bg-surface-2"
              >
                <ChevronRight className={cn('size-3.5 transition-transform duration-[120ms]', isOpen && 'rotate-90')} />
              </button>
              <button
                data-tree-item
                role="treeitem"
                aria-selected={value.branchId === b.id && !value.roomId}
                aria-expanded={isOpen}
                className={cn(row, value.branchId === b.id && !value.roomId ? sel : 'text-text')}
                onClick={() => {
                  onChange({ branchId: b.id, roomId: null })
                  setOpen((o) => ({ ...o, [b.id]: true }))
                }}
              >
                <Building2 className="size-4 shrink-0 text-subtle" aria-hidden />
                <span className="truncate">{b.name}</span>
                <Count online={b.online} total={b.total} />
              </button>
            </div>
            {isOpen
              ? b.rooms.map((r) => (
                  <button
                    key={r.id}
                    data-tree-item
                    role="treeitem"
                    aria-selected={value.roomId === r.id}
                    className={cn(row, 'pl-11', value.roomId === r.id ? sel : 'text-muted')}
                    onClick={() => onChange({ branchId: b.id, roomId: r.id })}
                  >
                    <DoorOpen className="size-3.5 shrink-0 text-subtle" aria-hidden />
                    <span className="truncate">{r.name}</span>
                    <Count online={r.online} total={r.total} />
                  </button>
                ))
              : null}
          </div>
        )
      })}
    </div>
  )
}
