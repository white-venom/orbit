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
  /** Opens the list behind this number (e.g. the offline devices). Only used when the tile itself links. */
  to?: string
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
  emptyHint,
  flat,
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
  /** Shown instead of the parts when `of` is 0, e.g. "No lines added yet" (so "0 of 0" is not a riddle). */
  emptyHint?: string
  /**
   * No box of its own: the tile sits in a shared card and is separated by hairlines (right and bottom edge; the card
   * clips the outer ones). Calmer than one bordered box per number (UI tidy-up, PLACEMENT-PLAN §9).
   */
  flat?: boolean
}) {
  const empty = !loading && of === 0 && !!emptyHint
  const head = (
    <>
      <div className="flex items-center justify-between gap-2">
        <span className={flat ? 'text-sm text-muted' : 'text-xs font-medium uppercase tracking-[0.04em] text-muted'}>{label}</span>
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
    </>
  )
  const partCls = (p: StatPart) => cn(flat ? 'text-xs' : 'text-xs font-medium', p.value > 0 ? statusTextClass[p.kind] : 'text-subtle')
  // "0 offline" is useful news; "0 not reported" (grey) is only noise.
  const shownParts = parts?.filter((p) => p.kind !== 'unknown' || p.value > 0) ?? []
  const partsRow = (links: boolean) =>
    empty ? (
      <p className="mt-2 text-xs text-subtle">{emptyHint}</p>
    ) : shownParts.length > 0 && !loading ? (
      <div className="mt-2 flex flex-wrap gap-x-3 gap-y-1">
        {shownParts.map((p) =>
          links && p.to && p.value > 0 ? (
            // Sits above the tile's stretched link, so each number opens its own filtered list.
            <Link key={p.label} to={p.to} className={cn(partCls(p), 'relative z-10 rounded-sm underline-offset-2 hover:underline')}>
              {formatNumber(p.value)} {p.label}
            </Link>
          ) : (
            <span key={p.label} className={partCls(p)}>
              {formatNumber(p.value)} {p.label}
            </span>
          ),
        )}
      </div>
    ) : null
  const cls = flat
    ? 'block border-b border-r border-border bg-surface p-3 transition-colors duration-[120ms] sm:p-4'
    : 'block rounded-lg border border-border bg-surface p-4 transition-colors duration-[120ms]'
  if (to)
    return (
      <div className={cn(cls, 'relative hover:bg-surface-2', !flat && 'hover:border-border-strong')}>
        {/* Stretched link: the whole tile opens `to`; part links sit on top of it. */}
        <Link to={to} className="block rounded-sm after:absolute after:inset-0 after:rounded-lg after:content-['']">
          {head}
        </Link>
        {partsRow(true)}
      </div>
    )
  // Muted surface and text (not opacity), so the numbers still meet contrast rules.
  if (locked)
    return (
      <div className={cn(cls, 'bg-surface-2 text-muted')} data-locked="true">
        {head}
        {partsRow(false)}
      </div>
    )
  return (
    <div className={cls}>
      {head}
      {partsRow(false)}
    </div>
  )
}
