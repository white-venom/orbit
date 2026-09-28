import { useState, type KeyboardEvent } from 'react'
import { Building2, ChevronRight, DoorOpen, Inbox, Layers } from 'lucide-react'
import { cn } from '@/lib/utils'
import type { Branch } from '@/lib/types'

export interface TreeSelection {
  branchId: number | null
  roomId: number | null
  /** Approved devices with no room (Locations page only). */
  unassigned?: boolean
}

function Code({ code }: { code: string }) {
  return <span className="shrink-0 font-mono text-xs text-muted">{code}</span>
}

function Count({ online, total, offline }: { online: number; total: number; offline?: number }) {
  // Only devices that are really offline get the red dot; "unknown" (e.g. an agentless PC between RDP sessions) doesn't.
  const down = offline ?? total - online
  return (
    // text-muted, not text-subtle: subtle falls just under 4.5:1 on the selected row (surface-3).
    <span className="ml-auto flex shrink-0 items-center gap-1.5 text-xs tabular-nums text-muted">
      {down > 0 ? <span role="img" className="size-1.5 rounded-full bg-crit-dot" aria-label={`${down} offline`} /> : null}
      {online}/{total}
    </span>
  )
}

/** Branch → Room tree (MASTER.md §8). Arrow keys move, Enter selects. */
export function HierarchyTree({
  branches,
  value,
  onChange,
  showCodes = false,
  unassignedCount = null,
}: {
  branches: Branch[]
  value: TreeSelection
  onChange: (v: TreeSelection) => void
  /** Show branch and room codes (BR1, R2) next to the names. */
  showCodes?: boolean
  /** When a number, an "Unassigned" node is shown at the end. */
  unassignedCount?: number | null
}) {
  // Only branches the user opened or closed are stored; others default to open for the
  // head office and for the branch holding the selection (so a newly selected room is visible).
  const [open, setOpen] = useState<Record<number, boolean>>({})
  const isAll = !value.branchId && !value.roomId && !value.unassigned
  const allOnline = branches.reduce((s, b) => s + b.online, 0)
  const allTotal = branches.reduce((s, b) => s + b.total, 0)
  const allOffline = branches.every((b) => b.offline !== undefined) ? branches.reduce((s, b) => s + (b.offline ?? 0), 0) : undefined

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
    } else if (e.key === 'ArrowRight' || e.key === 'ArrowLeft') {
      // Right opens a branch, left closes it (WAI-ARIA tree pattern).
      const id = Number((document.activeElement as HTMLElement | null)?.dataset.branchId)
      if (!id) return
      e.preventDefault()
      setOpen((o) => ({ ...o, [id]: e.key === 'ArrowRight' }))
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
        aria-selected={isAll}
        className={cn(row, 'pl-2', isAll ? sel : 'text-muted')}
        onClick={() => onChange({ branchId: null, roomId: null })}
      >
        <Layers className="size-4 shrink-0 text-subtle" aria-hidden />
        All devices
        <Count online={allOnline} total={allTotal} offline={allOffline} />
      </button>
      {branches.map((b) => {
        const isOpen = open[b.id] ?? (b.is_head_office || b.id === value.branchId)
        return (
          <div key={b.id}>
            <div className="flex items-center">
              {/* Mouse shortcut only; keyboard users open and close a branch with the arrow keys. */}
              <span
                aria-hidden
                title={isOpen ? `Collapse ${b.name}` : `Expand ${b.name}`}
                onClick={() => setOpen((o) => ({ ...o, [b.id]: !isOpen }))}
                className="flex size-7 shrink-0 cursor-pointer items-center justify-center rounded-md text-subtle hover:bg-surface-2"
              >
                <ChevronRight className={cn('size-3.5 transition-transform duration-[120ms]', isOpen && 'rotate-90')} />
              </span>
              <button
                data-tree-item
                data-branch-id={b.id}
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
                {showCodes ? <Code code={b.code} /> : null}
                <Count online={b.online} total={b.total} offline={b.offline} />
              </button>
            </div>
            {isOpen ? (
              <div role="group" aria-label={b.name}>
                {b.rooms.map((r) => (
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
                    {showCodes ? <Code code={r.code} /> : null}
                    <Count online={r.online} total={r.total} offline={r.offline} />
                  </button>
                ))}
              </div>
            ) : null}
          </div>
        )
      })}
      {unassignedCount !== null ? (
        <button
          data-tree-item
          role="treeitem"
          aria-selected={!!value.unassigned}
          className={cn(row, 'pl-2', value.unassigned ? sel : 'text-muted')}
          onClick={() => onChange({ branchId: null, roomId: null, unassigned: true })}
        >
          <Inbox className="size-4 shrink-0 text-subtle" aria-hidden />
          Unassigned
          <span className="ml-auto shrink-0 text-xs tabular-nums text-muted">{unassignedCount}</span>
        </button>
      ) : null}
    </div>
  )
}
