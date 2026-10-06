import { useEffect, useState, type ReactNode } from 'react'
import { AlertTriangle, RefreshCw } from 'lucide-react'
import { cn } from '@/lib/utils'
import { absoluteTime, relativeTime } from '@/lib/format'
import type { StatusKind } from '@/lib/status'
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

const bannerCls: Record<StatusKind, { box: string; accent: string }> = {
  ok: { box: 'bg-ok-soft', accent: 'text-ok' },
  warn: { box: 'bg-warn-soft', accent: 'text-warn' },
  crit: { box: 'bg-crit-soft', accent: 'text-crit' },
  info: { box: 'bg-info-soft', accent: 'text-info' },
  unknown: { box: 'bg-surface-2', accent: 'text-muted' },
}

/**
 * A full-width notice at the top of a page or card: icon, a short bold title, one or two sentences and an optional
 * action (a button or link). The title carries the status in words, so it never relies on colour.
 */
export function Banner({
  kind = 'info',
  icon,
  title,
  children,
  action,
  className,
}: {
  kind?: StatusKind
  icon?: ReactNode
  title: string
  children?: ReactNode
  action?: ReactNode
  className?: string
}) {
  const c = bannerCls[kind]
  return (
    <div className={cn('flex flex-wrap items-center gap-x-3 gap-y-2 rounded-lg border border-border px-4 py-2.5 text-sm text-text', c.box, className)}>
      <div className="flex min-w-0 flex-1 basis-64 items-start gap-2">
        {icon ? <span className={cn('mt-0.5 shrink-0 [&_svg]:size-4', c.accent)} aria-hidden>{icon}</span> : null}
        <p className="min-w-0">
          <span className={cn('font-semibold', c.accent)}>{title}.</span>
          {children ? <> {children}</> : null}
        </p>
      </div>
      {action ? <div className="flex shrink-0 flex-wrap items-center gap-2">{action}</div> : null}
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
    // The title block grows but starts at 20rem: a long description wraps next to the actions, which stay on the
    // right (they went below it, on the left, on pages like Networks); on phones they still wrap below.
    <div className="mb-5 flex flex-wrap items-end justify-between gap-3">
      <div className="min-w-0 flex-[1_1_20rem]">
        <h1 className="text-xl font-semibold">{title}</h1>
        {description ? <p className="mt-0.5 text-base text-muted">{description}</p> : null}
      </div>
      {actions ? <div className="flex flex-wrap items-center gap-2">{actions}</div> : null}
    </div>
  )
}
