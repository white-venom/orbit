import type { HTMLAttributes, ReactNode } from 'react'
import { cn } from '@/lib/utils'

export function Card({ className, ...props }: HTMLAttributes<HTMLDivElement>) {
  return <div className={cn('rounded-lg border border-border bg-surface', className)} {...props} />
}

export function CardHeader({
  title,
  description,
  actions,
  className,
}: {
  title: ReactNode
  description?: ReactNode
  actions?: ReactNode
  className?: string
}) {
  // The title keeps at least 10rem: when the actions don't fit next to it (phones, many buttons) they wrap below
  // instead of squeezing the title to nothing, and they wrap themselves rather than widen the page (QA 2026-10-04).
  return (
    <div className={cn('flex min-h-11 flex-wrap items-center justify-between gap-x-3 gap-y-2 border-b border-border px-4 py-2', className)}>
      <div className="min-w-0 flex-[1_1_10rem]">
        <h2 className="truncate text-md font-medium">{title}</h2>
        {description ? <p className="text-xs text-subtle">{description}</p> : null}
      </div>
      {actions ? <div className="flex max-w-full shrink-0 flex-wrap items-center gap-2">{actions}</div> : null}
    </div>
  )
}

export function CardBody({ className, ...props }: HTMLAttributes<HTMLDivElement>) {
  return <div className={cn('p-4', className)} {...props} />
}
