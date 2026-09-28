import * as P from '@radix-ui/react-popover'
import type { ReactNode, SyntheticEvent } from 'react'
import { X } from 'lucide-react'
import { cn } from '@/lib/utils'

/** React events bubble through portals: keep clicks and keys inside a popover from reaching a clickable table row. */
const stop = (e: SyntheticEvent) => e.stopPropagation()

/**
 * Click / tap / keyboard popover (MASTER.md §8: floating layer with --shadow-pop). Use it for information a user
 * needs, instead of a hover-only tooltip. `trigger` must be a single focusable element (usually a <button>).
 */
export function Popover({
  trigger,
  title,
  children,
  side = 'bottom',
  align = 'start',
  className,
}: {
  trigger: ReactNode
  /** Heading of the popover; also its accessible name. */
  title: string
  children: ReactNode
  side?: 'top' | 'bottom' | 'left' | 'right'
  align?: 'start' | 'center' | 'end'
  className?: string
}) {
  return (
    <P.Root>
      <P.Trigger asChild onClick={stop} onKeyDown={stop}>
        {trigger}
      </P.Trigger>
      <P.Portal>
        <P.Content
          side={side}
          align={align}
          sideOffset={6}
          collisionPadding={16}
          aria-label={title}
          onClick={stop}
          onKeyDown={stop}
          className={cn(
            'z-50 flex max-h-[min(24rem,var(--radix-popover-content-available-height))] w-80 max-w-[calc(100vw-32px)] flex-col rounded-md border border-border bg-surface text-sm text-text shadow-pop',
            className,
          )}
        >
          <div className="flex items-center justify-between gap-2 border-b border-border py-1.5 pl-3 pr-1.5">
            <p className="min-w-0 truncate text-sm font-medium">{title}</p>
            <P.Close
              aria-label="Close"
              className="inline-flex size-7 shrink-0 items-center justify-center rounded-md text-muted transition-colors duration-[120ms] hover:bg-surface-2 hover:text-text [&_svg]:size-4"
            >
              <X aria-hidden />
            </P.Close>
          </div>
          {/* Focusable so a long list can be scrolled with the keyboard too. */}
          <div tabIndex={0} role="group" aria-label={title} className="min-h-0 overflow-y-auto rounded-b-md">
            {children}
          </div>
        </P.Content>
      </P.Portal>
    </P.Root>
  )
}
