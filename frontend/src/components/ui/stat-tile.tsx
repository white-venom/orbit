import type { ReactNode } from 'react'
import { Link } from 'react-router-dom'
import { Lock } from 'lucide-react'
import { Tooltip } from './tooltip'
import { cn } from '@/lib/utils'
import { DASH, formatNumber } from '@/lib/format'
import type { StatusKind } from '@/lib/status'
import { statusTextClass } from './status'

export interface StatPart {
  kind: StatusKind
  label: string
  value: number
}

export function StatTile({
  label,
  value,
  of,
  parts,
  to,
  icon,
  loading,
  lockedReason,
}: {
  label: string
  value: number | null | undefined
  of?: number | null
  parts?: StatPart[]
  to?: string
  icon?: ReactNode
  loading?: boolean
  /** Set when the tile would link to a page the user has no right to open. */
  lockedReason?: string
}) {
  const body = (
    <>
      <div className="flex items-center justify-between gap-2">
        <span className="text-xs font-medium uppercase tracking-[0.04em] text-muted">{label}</span>
        <span className="flex items-center gap-1.5 text-subtle [&_svg]:size-4">
          {lockedReason ? <Lock aria-hidden /> : null}
          {icon}
        </span>
      </div>
      {loading ? (
        <div className="skeleton mt-2 h-9 w-24" />
      ) : (
        <div className="mt-1 flex items-baseline gap-1.5">
          <span className="text-2xl font-semibold">{value === null || value === undefined ? DASH : formatNumber(value)}</span>
          {of !== undefined && of !== null ? <span className="text-base text-subtle">of {formatNumber(of)}</span> : null}
        </div>
      )}
      {parts && parts.length > 0 && !loading ? (
        <div className="mt-2 flex flex-wrap gap-x-3 gap-y-1">
          {parts.map((p) => (
            <span key={p.label} className={cn('text-xs font-medium', p.value > 0 ? statusTextClass[p.kind] : 'text-subtle')}>
              {formatNumber(p.value)} {p.label}
            </span>
          ))}
        </div>
      ) : null}
    </>
  )
  const cls = 'block rounded-lg border border-border bg-surface p-4 transition-colors duration-[120ms]'
  if (to)
    return (
      <Link to={to} className={cn(cls, 'hover:border-border-strong hover:bg-surface-2')}>
        {body}
      </Link>
    )
  if (lockedReason)
    return (
      <Tooltip content={lockedReason}>
        {/* Focusable so keyboard users can read why the tile doesn't open. */}
        <div className={cn(cls, 'cursor-not-allowed')} tabIndex={0} aria-label={`${label}. ${lockedReason}`}>
          {body}
        </div>
      </Tooltip>
    )
  return <div className={cls}>{body}</div>
}
