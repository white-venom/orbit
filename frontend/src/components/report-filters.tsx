// The filter bar of the Work hours and App usage reports: period (today / this week / this month / custom), branch,
// room and user. The filters live in the page's URL (?from=&to=&branch=&room=&user=), so a report can be shared as a
// link and survives a reload.
import { useEffect, useMemo, useState, type ReactNode } from 'react'
import { Search } from 'lucide-react'
import { useTree } from '@/lib/queries'
import { periodRange, PERIODS, type PeriodKey, type ReportFilters } from '@/lib/reports'
import { Field, Input, NativeSelect } from '@/components/ui/form'
import { RangeSwitch } from '@/components/data-usage'

export function ReportFilterBar({
  filters,
  period,
  error,
  update,
}: {
  filters: ReportFilters
  period: PeriodKey
  error: string | null
  update: (next: Record<string, string | null>) => void
}) {
  const tree = useTree()
  // The user box updates the report after a short pause, not on every key.
  const [user, setUser] = useState(filters.username)
  const [urlUser, setUrlUser] = useState(filters.username)
  if (filters.username !== urlUser) {
    // Changed from outside the box (e.g. a click on a user row): show it.
    setUrlUser(filters.username)
    setUser(filters.username)
  }
  useEffect(() => {
    if (user === filters.username) return
    const t = setTimeout(() => update({ user: user.trim() ? user : null }), 350)
    return () => clearTimeout(t)
  }, [user, filters.username, update])
  const branches = useMemo(() => [...(tree.data ?? [])].sort((a, b) => a.name.localeCompare(b.name)), [tree.data])
  const rooms = useMemo(() => {
    const out: { id: number; label: string }[] = []
    for (const b of branches)
      if (filters.branchId === null || b.id === filters.branchId)
        for (const r of b.rooms) out.push({ id: r.id, label: filters.branchId === null ? `${b.name} → ${r.name}` : r.name })
    return out
  }, [branches, filters.branchId])

  function pickPeriod(key: PeriodKey) {
    if (key === 'custom') update({ period: 'custom' })
    else {
      const r = periodRange(key)
      update({ period: null, from: r.from, to: r.to })
    }
  }

  return (
    <div className="flex flex-col gap-3" data-print-hide>
      <div className="flex flex-wrap items-end gap-3">
        <div className="flex flex-col gap-1.5">
          <span className="text-sm font-medium text-text" aria-hidden>
            Period
          </span>
          <RangeSwitch label="Period" value={period} options={PERIODS.map((p) => ({ value: p.key, label: p.label }))} onChange={pickPeriod} />
        </div>
        {period === 'custom' ? (
          <>
            <Field label="From" className="w-40">
              {(p) => (
                <Input {...p} type="date" value={filters.from} max={filters.to} onChange={(e) => update({ period: 'custom', from: e.target.value })} />
              )}
            </Field>
            <Field label="To" className="w-40">
              {(p) => (
                <Input {...p} type="date" value={filters.to} min={filters.from} onChange={(e) => update({ period: 'custom', to: e.target.value })} />
              )}
            </Field>
          </>
        ) : null}
      </div>
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
        <Field label="Branch">
          {(p) => (
            <NativeSelect
              {...p}
              value={filters.branchId ?? ''}
              onChange={(e) => update({ branch: e.target.value || null, room: null })}
            >
              <option value="">All branches</option>
              {branches.map((b) => (
                <option key={b.id} value={b.id}>
                  {b.name}
                </option>
              ))}
            </NativeSelect>
          )}
        </Field>
        <Field label="Room">
          {(p) => (
            <NativeSelect {...p} value={filters.roomId ?? ''} onChange={(e) => update({ room: e.target.value || null })}>
              <option value="">All rooms</option>
              {rooms.map((r) => (
                <option key={r.id} value={r.id}>
                  {r.label}
                </option>
              ))}
            </NativeSelect>
          )}
        </Field>
        <Field label="User">
          {(p) => (
            <div className="relative">
              <Search className="pointer-events-none absolute left-2.5 top-1/2 size-4 -translate-y-1/2 text-subtle" aria-hidden />
              <Input
                {...p}
                className="pl-8"
                placeholder="Windows user name"
                value={user}
                maxLength={128}
                onChange={(e) => setUser(e.target.value)}
              />
            </div>
          )}
        </Field>
      </div>
      {error ? (
        <p role="alert" className="text-sm text-crit">
          {error}
        </p>
      ) : null}
    </div>
  )
}

/** A download link that looks like a secondary button (a plain link, so the browser saves the file). */
export function DownloadLink({ href, children, disabled }: { href: string; children: ReactNode; disabled?: boolean }) {
  const cls =
    'inline-flex h-8 items-center justify-center gap-2 whitespace-nowrap rounded-md border border-border-strong bg-surface px-3 text-base font-medium text-text transition-colors duration-[120ms] hover:bg-surface-2 [&_svg]:size-4 [&_svg]:shrink-0'
  if (disabled)
    return (
      <span className={`${cls} cursor-not-allowed opacity-50`} aria-disabled="true">
        {children}
      </span>
    )
  return (
    <a href={href} download className={cls}>
      {children}
    </a>
  )
}
