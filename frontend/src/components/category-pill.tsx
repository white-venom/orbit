import { ShieldCheck } from 'lucide-react'
import { categoryClasses, PROTECTED_HINT } from '@/lib/categories'
import type { DeviceCategoryRef } from '@/lib/types'
import { cn } from '@/lib/utils'
import { Tooltip } from '@/components/ui/tooltip'

/** A device category as a small coloured pill; a shield marks "protected during market hours". "—" when none.
 *  `plain`: no tooltip of its own (inside a button that has one). */
export function CategoryPill({
  category,
  className,
  plain = false,
}: {
  category: DeviceCategoryRef | null | undefined
  className?: string
  plain?: boolean
}) {
  if (!category) return <span className="text-subtle">—</span>
  const c = categoryClasses(category.color)
  const pill = (
    <span className={cn('inline-flex h-5 max-w-full items-center gap-1.5 whitespace-nowrap rounded-sm px-1.5 text-xs font-medium', c.pill, className)}>
      <span className={cn('size-2 shrink-0 rounded-full', c.dot)} aria-hidden />
      <span className="truncate">{category.name}</span>
      {category.market_hours_guard ? (
        <>
          <ShieldCheck className="size-3 shrink-0" aria-hidden />
          <span className="sr-only">(protected during market hours)</span>
        </>
      ) : null}
    </span>
  )
  return category.market_hours_guard && !plain ? (
    <Tooltip content={PROTECTED_HINT}>
      <span className="inline-flex max-w-full">{pill}</span>
    </Tooltip>
  ) : (
    pill
  )
}
