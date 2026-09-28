// A short list that shows the first few items and makes the rest reachable: "chrome, Code, msedge +5" is a
// button that opens a popover with every item and its details. Works with mouse, touch and keyboard
// (Enter / Space opens, Esc closes), unlike a hover-only tooltip.
import type { ReactNode } from 'react'
import { DASH } from '@/lib/format'
import { cn } from '@/lib/utils'
import { Popover } from '@/components/ui/popover'

export interface OverflowItem {
  key: string
  label: string
  /** Shown under or next to the label in the full list (e.g. "CPU 12% · 340 MB"). */
  detail?: ReactNode
}

export function OverflowList({
  items,
  shown = 3,
  noun,
  title,
  mono = false,
  empty = DASH,
  className,
}: {
  items: OverflowItem[]
  /** How many labels the summary shows before "+N". */
  shown?: number
  /** Singular and plural, e.g. ['app', 'apps']: used in "Show all 8 apps". */
  noun: [string, string]
  /** Popover heading; defaults to "8 apps". */
  title?: string
  /** Monospace labels (hostnames, MACs, IPs). */
  mono?: boolean
  /** Shown when the list is empty. */
  empty?: ReactNode
  className?: string
}) {
  if (items.length === 0) return <span className="text-subtle">{empty}</span>
  const head = items.slice(0, shown)
  const rest = items.length - head.length
  const hasDetails = items.some((i) => i.detail !== undefined && i.detail !== null && i.detail !== '')
  const summary = head.map((i) => i.label).join(', ')
  const count = `${items.length} ${items.length === 1 ? noun[0] : noun[1]}`
  const labelCls = mono ? 'font-mono text-[12.5px]' : undefined

  // Nothing hidden and nothing more to say: plain text.
  if (rest === 0 && !hasDetails) return <span className={cn('block truncate', labelCls, className)}>{summary}</span>

  return (
    <Popover
      title={title ?? count}
      trigger={
        <button
          type="button"
          data-overflow-trigger
          // `relative` keeps the sr-only text inside the button: in a sideways-scrolling table an absolutely
          // positioned span would otherwise escape the scroll box and widen the whole page on phones.
          className={cn(
            'group relative inline-flex max-w-full min-w-0 items-center gap-1.5 rounded-sm text-left align-middle',
            className,
          )}
        >
          {head.length === 0 ? (
            // shown={0}: the count itself is the button ("12 MAC addresses").
            <span className="min-w-0 truncate font-medium text-link underline-offset-2 group-hover:underline">{count}</span>
          ) : (
            <span className={cn('min-w-0 truncate decoration-dotted underline-offset-2 group-hover:underline', labelCls)}>{summary}</span>
          )}
          {rest > 0 && head.length > 0 ? (
            <span className="shrink-0 rounded-sm bg-surface-2 px-1 text-xs font-medium text-link group-hover:bg-surface-3">
              +{rest}
            </span>
          ) : null}
          {head.length > 0 ? <span className="sr-only">{`. Show all ${count}`}</span> : null}
        </button>
      }
    >
      <ul className="flex flex-col divide-y divide-border">
        {items.map((i) => (
          <li key={i.key} className="flex flex-col gap-0.5 px-3 py-1.5">
            <span className={cn('break-words font-medium', labelCls)}>{i.label}</span>
            {i.detail !== undefined && i.detail !== null && i.detail !== '' ? (
              <span className="break-words text-xs text-muted">{i.detail}</span>
            ) : null}
          </li>
        ))}
      </ul>
    </Popover>
  )
}
