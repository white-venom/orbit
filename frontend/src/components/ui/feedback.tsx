import { useEffect, useState, type ReactNode } from 'react'
import { AlertTriangle, RefreshCw } from 'lucide-react'
import { cn } from '@/lib/utils'
import { absoluteTime, relativeTime } from '@/lib/format'
import { Button } from './button'
import { Tooltip } from './tooltip'
import { StatusBadge } from './status'

export function Skeleton({ className }: { className?: string }) {
  return <div className={cn('skeleton h-4', className)} aria-hidden />
}

export function EmptyState({
  icon,
  title,
  children,
  action,
  className,
}: {
  icon?: ReactNode
  title: string
  children?: ReactNode
  action?: ReactNode
  className?: string
}) {
  return (
    <div className={cn('flex flex-col items-center justify-center gap-2 px-6 py-12 text-center', className)}>
      {icon ? <div className="text-subtle [&_svg]:size-6">{icon}</div> : null}
      <p className="text-md font-medium">{title}</p>
      {children ? <p className="max-w-[48ch] text-sm text-muted">{children}</p> : null}
      {action ? <div className="mt-2">{action}</div> : null}
    </div>
  )
}

export function ErrorState({ error, onRetry }: { error: unknown; onRetry?: () => void }) {
  const msg = error instanceof Error ? error.message : 'Something went wrong'
  return (
    <EmptyState
      icon={<AlertTriangle className="text-crit" />}
      title="Could not load data"
      action={
        onRetry ? (
          <Button size="sm" onClick={onRetry} icon={<RefreshCw />}>
            Retry
          </Button>
        ) : undefined
      }
    >
      {msg}
    </EmptyState>
  )
}

const STALE_AFTER_S = 180

/** "Updated 12s ago" → amber "Stale" badge after 3 minutes (MASTER.md §1.4). */
export function Freshness({ asOf, onRefresh, refreshing }: { asOf?: string | null; onRefresh?: () => void; refreshing?: boolean }) {
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    const t = setInterval(() => setNow(Date.now()), 5000)
    return () => clearInterval(t)
  }, [])
  const age = asOf ? (now - Date.parse(asOf)) / 1000 : null
  const stale = age !== null && age > STALE_AFTER_S
  return (
    <div className="flex items-center gap-1.5">
      {asOf ? (
        stale ? (
          <StatusBadge status={{ kind: 'warn', label: `Stale — ${relativeTime(asOf, now).replace(' ago', '')} old` }} />
        ) : (
          <Tooltip content={absoluteTime(asOf)}>
            <span className="text-xs text-subtle" aria-live="off">
              Updated {relativeTime(asOf, now)}
            </span>
          </Tooltip>
        )
      ) : null}
      {onRefresh ? (
        <Tooltip content="Refresh">
          <Button variant="ghost" size="icon-sm" aria-label="Refresh" onClick={onRefresh} disabled={refreshing}>
            <RefreshCw className={refreshing ? 'animate-spin' : undefined} />
          </Button>
        </Tooltip>
      ) : null}
    </div>
  )
}

export function KeyValue({ items, className }: { items: [ReactNode, ReactNode, boolean?][]; className?: string }) {
  return (
    <dl className={cn('grid grid-cols-[minmax(120px,max-content)_1fr] gap-x-6 gap-y-2', className)}>
      {items.map(([k, v, mono], i) => (
        <div key={i} className="contents">
          <dt className="text-sm text-muted">{k}</dt>
          <dd className={cn('min-w-0 break-words text-sm text-text', mono && 'font-mono')}>{v}</dd>
        </div>
      ))}
    </dl>
  )
}

export function PageHeader({
  title,
  description,
  actions,
}: {
  title: ReactNode
  description?: ReactNode
  actions?: ReactNode
}) {
  return (
    <div className="mb-5 flex flex-wrap items-end justify-between gap-3">
      <div className="min-w-0">
        <h1 className="text-xl font-semibold">{title}</h1>
        {description ? <p className="mt-0.5 text-base text-muted">{description}</p> : null}
      </div>
      {actions ? <div className="flex flex-wrap items-center gap-2">{actions}</div> : null}
    </div>
  )
}
