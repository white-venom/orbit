// Filters that live inside a page's parts (the Login history's period and user, a device's Events kind, the Blocked
// activity's days) and not in the page itself: each part reports what it shows, and the Export button starts the
// dialog on those values, so "Same as the page" is true. Tiny on purpose: it is in the pages' bundle.
import { useEffect, useId } from 'react'
import type { PageParams } from './types'

const store = new Map<string, Map<string, PageParams>>()

export function setPageFilters(page: string, owner: string, values: PageParams | null): void {
  const byOwner = store.get(page) ?? new Map<string, PageParams>()
  if (values) byOwner.set(owner, values)
  else byOwner.delete(owner)
  if (byOwner.size) store.set(page, byOwner)
  else store.delete(page)
}

/** Everything the page's parts report now (later parts win on the same key). */
export function pageFilters(page: string): PageParams {
  const out: PageParams = {}
  for (const values of store.get(page)?.values() ?? []) Object.assign(out, values)
  return out
}

/** An ISO time as its India-time day, yyyy-mm-dd (what the export's date filters take). */
export function istDayOf(ts: string | number): string {
  const t = typeof ts === 'number' ? ts : Date.parse(ts)
  return Number.isNaN(t) ? '' : new Date(t + 5.5 * 3600_000).toISOString().slice(0, 10)
}

/** Reports a part's current filter values for the page's export while the part is shown. */
export function useExportFilters(page: string, values: PageParams): void {
  const owner = useId()
  const json = JSON.stringify(values)
  useEffect(() => {
    setPageFilters(page, owner, JSON.parse(json) as PageParams)
    return () => setPageFilters(page, owner, null)
  }, [page, owner, json])
}
