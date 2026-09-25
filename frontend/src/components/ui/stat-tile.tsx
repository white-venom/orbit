import type { ReactNode } from 'react'
import { Link } from 'react-router-dom'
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
  locked,
}: {
  label: string
  value: number | null | undefined
  of?: number | null
  parts?: StatPart[]
  to?: string
  icon?: ReactNode
  loading?: boolean
  /** The tile would link to a page the user has no right to open: shown lightly greyed out. */
  locked?: boolean
}) {
  const body = (
    <>
      <div className="flex items-center justify-between gap-2">
        <span className="text-xs font-medium uppercase tracking-[0.04em] text-muted">{label}</span>
        {icon ? <span className="text-subtle [&_svg]:size-4">{icon}</span> : null}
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
  // Muted surface and text (not opacity), so the numbers still meet contrast rules.
  if (locked)
    return (
      <div className={cn(cls, 'bg-surface-2 text-muted')} data-locked="true">
        {body}
      </div>
    )
  return <div className={cls}>{body}</div>
}
