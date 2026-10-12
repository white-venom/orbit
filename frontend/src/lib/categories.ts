// Device categories ("Trading", "Dealer desk", ...): the colour slots, the API, and the small rules the pages share.
// A category can be "protected during market hours": its devices refuse restart, shutdown, sleep and Windows updates
// then. That is what the old "Trading PC" switch meant; it is now simply a protected category.
import { useQuery } from '@tanstack/react-query'
import { apiDelete, apiGet, apiPatch, apiPost } from './api'
import type { DeviceCategoryRef } from './types'

export interface DeviceCategory extends DeviceCategoryRef {
  built_in: boolean
  sort: number
  /** Devices in it (retired ones left out). */
  devices: number
  created_at?: string
  updated_at?: string
}

export interface CategoryList {
  items: DeviceCategory[]
  /** The colour slots the server accepts, in display order. */
  colors: string[]
}

export interface CategoryInput {
  name: string
  color: string
  market_hours_guard: boolean
}

/** Colour slots with full class names (Tailwind needs them written out). No red: red means critical in Orbit. */
const SLOT_CLASSES: Record<string, { pill: string; dot: string }> = {
  blue: { pill: 'bg-cat-blue-soft text-cat-blue', dot: 'bg-cat-blue-dot' },
  teal: { pill: 'bg-cat-teal-soft text-cat-teal', dot: 'bg-cat-teal-dot' },
  violet: { pill: 'bg-cat-violet-soft text-cat-violet', dot: 'bg-cat-violet-dot' },
  pink: { pill: 'bg-cat-pink-soft text-cat-pink', dot: 'bg-cat-pink-dot' },
  amber: { pill: 'bg-cat-amber-soft text-cat-amber', dot: 'bg-cat-amber-dot' },
  green: { pill: 'bg-cat-green-soft text-cat-green', dot: 'bg-cat-green-dot' },
  orange: { pill: 'bg-cat-orange-soft text-cat-orange', dot: 'bg-cat-orange-dot' },
  slate: { pill: 'bg-cat-slate-soft text-cat-slate', dot: 'bg-cat-slate-dot' },
}

/** The colour slots, in the order they are offered when the server doesn't send its own list. */
export const DEFAULT_COLORS = Object.keys(SLOT_CLASSES)

/** Classes for a colour slot; an unknown slot (a newer server) falls back to slate. */
export function categoryClasses(color: string | null | undefined): { pill: string; dot: string } {
  return SLOT_CLASSES[color ?? ''] ?? SLOT_CLASSES.slate
}

export function colorLabel(color: string): string {
  return color.charAt(0).toUpperCase() + color.slice(1)
}

export const NO_CATEGORY_LABEL = 'No category'

export const PROTECTED_HINT =
  'Protected during market hours: restart, shutdown, sleep and Windows updates are refused while the market is open, unless a super admin forces it.'

export const CATEGORIES_HINT =
  'A category marked "Protected during market hours" blocks restart, shutdown, sleep and Windows updates in market hours. This is what the old "Trading PC" switch did.'

export const categoryApi = {
  list: () => apiGet<CategoryList>('/device-categories'),
  create: (b: CategoryInput) => apiPost<DeviceCategory>('/device-categories', b),
  update: (id: number, b: Partial<CategoryInput>) => apiPatch<DeviceCategory>(`/device-categories/${id}`, b),
  order: (ids: number[]) => apiPost<CategoryList>('/device-categories/order', { ids }),
  /** `leave`: delete although devices are in it; they are left without a category. */
  remove: (id: number, leave = false) => apiDelete<void>(`/device-categories/${id}${leave ? '?reassign=none' : ''}`),
}

export const useCategories = (enabled = true) =>
  useQuery({ queryKey: ['device-categories'], queryFn: categoryApi.list, enabled, staleTime: 30_000 })

/** Moving a device from `from` to `to` takes market-hours protection away (needs the power right and a confirmation). */
export function removesProtection(
  from: Pick<DeviceCategoryRef, 'market_hours_guard'> | null | undefined,
  to: Pick<DeviceCategoryRef, 'market_hours_guard'> | null | undefined,
): boolean {
  return !!from?.market_hours_guard && !to?.market_hours_guard
}

/** The ids with `id` moved one place up or down; the same list when it can't move. */
export function moveId(ids: number[], id: number, dir: -1 | 1): number[] {
  const i = ids.indexOf(id)
  const j = i + dir
  if (i < 0 || j < 0 || j >= ids.length) return ids
  const next = [...ids]
  ;[next[i], next[j]] = [next[j], next[i]]
  return next
}

/** URL value of the Devices category filter: '' = all, '0' = no category, otherwise a category id. */
export function readCategoryFilter(v: string | null): string {
  return v !== null && /^\d+$/.test(v) ? v : ''
}

/** The value of the category `<select>` ('' = no category) as the id the API wants (null = none). */
export function selectToCategoryId(v: string): number | null {
  return v === '' ? null : Number(v)
}

/** "Dealer desk (protected)" for hints; "No category" when none. */
export function categoryText(c: Pick<DeviceCategoryRef, 'name' | 'market_hours_guard'> | null | undefined): string {
  if (!c) return NO_CATEGORY_LABEL
  return c.market_hours_guard ? `${c.name} (protected)` : c.name
}

/**
 * The `categories` map for approve-bulk: only the rows whose pick differs from what Orbit Setup sent
 * (rows not listed keep Setup's category). `picks` holds what the admin chose per device id (null = none).
 */
export function categoryChanges(
  devices: { id: number; category?: DeviceCategoryRef | null }[],
  picks: Record<number, number | null>,
): Record<number, number | null> {
  const out: Record<number, number | null> = {}
  for (const d of devices) {
    if (!(d.id in picks)) continue
    if (picks[d.id] !== (d.category?.id ?? null)) out[d.id] = picks[d.id]
  }
  return out
}

/** Why the server refused a category delete because devices are in it (409 category_in_use), or null. */
export function inUseCount(e: unknown): number | null {
  const status = (e as { status?: number } | null)?.status
  const code = (e as { code?: string } | null)?.code
  if (status !== 409 || code !== 'category_in_use') return null
  const m = /(\d+)/.exec((e as Error).message)
  return m ? Number(m[1]) : 0
}
