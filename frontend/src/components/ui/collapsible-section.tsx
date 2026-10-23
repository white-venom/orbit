import { useId, useState, type ReactNode } from 'react'
import { ChevronRight } from 'lucide-react'
import { readSectionChoice, writeSectionOpen } from '@/lib/sections'
import { cn } from '@/lib/utils'
import { Card } from './card'

/**
 * A card whose body opens and closes (a real button: Enter and Space work; aria-expanded says the state). The
 * choice is remembered per browser under `id`. Until the person chooses, it starts open when `defaultOpen` is set
 * or when `attention` is true (something needs a look). `actions` stay visible when the section is closed.
 */
export function CollapsibleSection({
  id,
  title,
  description,
  count,
  badge,
  actions,
  defaultOpen = false,
  attention = false,
  open: controlledOpen,
  onOpenChange,
  icon,
  summary,
  children,
}: {
  id: string
  title: ReactNode
  description?: ReactNode
  /** Shown in a small badge next to the title. */
  count?: number | string | null
  /** Anything else next to the title (a status badge). */
  badge?: ReactNode
  actions?: ReactNode
  defaultOpen?: boolean
  attention?: boolean
  /** Controlled: the parent decides (Settings keeps the open sections in the URL). Nothing is stored here then. */
  open?: boolean
  onOpenChange?: (open: boolean) => void
  /** An icon before the title. */
  icon?: ReactNode
  /** A one-line state shown beside the title (outside the heading, so the heading name stays the title). */
  summary?: ReactNode
  children: ReactNode
}) {
  // The person's choice (remembered) wins; until then the section is open when it is open by default or needs a look
  // (the data may arrive after the first render, so this is worked out each time).
  const [choice, setChoice] = useState<boolean | null>(() => readSectionChoice(id))
  const controlled = controlledOpen !== undefined
  const open = controlled ? controlledOpen : (choice ?? (defaultOpen || attention))
  const bodyId = useId()
  const toggle = () => {
    if (controlled) {
      onOpenChange?.(!open)
      return
    }
    writeSectionOpen(id, !open)
    setChoice(!open)
  }
  return (
    <Card role="region" aria-label={typeof title === 'string' ? title : undefined} data-section={id}>
      <div className={cn('flex min-h-11 flex-wrap items-center justify-between gap-x-3 gap-y-2 px-4 py-2', open && 'border-b border-border')}>
        <h2 className="min-w-0 flex-[1_1_10rem]">
        <button
          type="button"
          onClick={toggle}
          aria-expanded={open}
          aria-controls={bodyId}
          className="flex w-full min-w-0 items-start gap-2 rounded-sm text-left"
        >
          <ChevronRight className={cn('mt-1 size-4 shrink-0 text-muted transition-transform motion-reduce:transition-none', open && 'rotate-90')} aria-hidden />
          {icon ? <span className="mt-0.5 shrink-0 text-muted [&_svg]:size-4" aria-hidden>{icon}</span> : null}
          <span className="min-w-0">
            <span className="flex flex-wrap items-center gap-x-2 gap-y-1">
              <span className="text-md font-medium">{title}</span>
              {count !== undefined && count !== null ? (
                <span className="rounded-full bg-surface-3 px-2 text-xs tabular-nums text-muted">
                  {count}
                  <span className="sr-only"> items</span>
                </span>
              ) : null}
              {badge}
            </span>
            {description ? <span className="block text-xs text-subtle">{description}</span> : null}
          </span>
        </button>
        </h2>
        {summary ? (
          <span className="min-w-0 text-sm text-muted" data-summary>
            {summary}
          </span>
        ) : null}
        {actions ? <div className="flex max-w-full shrink-0 flex-wrap items-center gap-2">{actions}</div> : null}
      </div>
      <div id={bodyId} hidden={!open}>
        {open ? children : null}
      </div>
    </Card>
  )
}
