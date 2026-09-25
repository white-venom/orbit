import { cn } from '@/lib/utils'
import type { StatusKind, StatusView } from '@/lib/status'
import { Tooltip } from './tooltip'

const dot: Record<StatusKind, string> = {
  ok: 'bg-ok-dot',
  warn: 'bg-warn-dot',
  crit: 'bg-crit-dot',
  info: 'bg-info-dot',
  unknown: 'bg-unknown-dot',
}
const soft: Record<StatusKind, string> = {
  ok: 'bg-ok-soft text-ok',
  warn: 'bg-warn-soft text-warn',
  crit: 'bg-crit-soft text-crit',
  info: 'bg-info-soft text-info',
  unknown: 'bg-unknown-soft text-unknown',
}
const text: Record<StatusKind, string> = {
  ok: 'text-ok',
  warn: 'text-warn',
  crit: 'text-crit',
  info: 'text-info',
  unknown: 'text-unknown',
}

export function StatusBadge({ status, className }: { status: StatusView; className?: string }) {
  return (
    <span
      className={cn(
        'inline-flex h-5 items-center gap-1.5 whitespace-nowrap rounded-sm px-1.5 text-xs font-medium',
        soft[status.kind],
        className,
      )}
    >
      <span className={cn('size-2 shrink-0 rounded-full', dot[status.kind])} aria-hidden />
      {status.label}
    </span>
  )
}

/** Dot plus plain label, no background — for dense tables. */
export function StatusText({ status, className }: { status: StatusView; className?: string }) {
  return (
    <span className={cn('inline-flex items-center gap-1.5 whitespace-nowrap text-sm', text[status.kind], className)}>
      <span className={cn('size-2 shrink-0 rounded-full', dot[status.kind])} aria-hidden />
      {status.label}
    </span>
  )
}

export function StatusDot({ status, className }: { status: StatusView; className?: string }) {
  return (
    <Tooltip content={status.label}>
      <span
        role="img"
        aria-label={status.label}
        className={cn('inline-block size-2 shrink-0 rounded-full', dot[status.kind], className)}
      />
    </Tooltip>
  )
}

export const statusTextClass = text
