// Request 139: antivirus guides (backend app/antivirus_guides.py) and the per-PC risk (device.av_risk).
import { useQuery } from '@tanstack/react-query'
import { apiGet } from '@/lib/api'
import type { StatusView } from '@/lib/status'

export type AvRiskLevel = 'none' | 'may_block' | 'blocked'

export interface AvRisk {
  name: string
  known_product_id: string | null
  third_party: boolean
  risk: AvRiskLevel
  seen_at?: string | null
  last_error?: string | null
}

/** One screenshot of a guide step: a file under /av-guides/<product>/ and a one-line caption. */
export interface AvShot {
  src: string
  caption: string
}

export interface AvGuide {
  id: string
  name: string
  steps: string[]
  /** Screenshots per step, the same length as steps (an empty list for a step without one). */
  step_images?: AvShot[][]
  /** A short screen recording of the whole job (/av-guides/<product>/how-to.webm), when there is one. */
  video?: string | null
  /** The vendor's own help page about exclusions. */
  vendor_help_url?: string | null
  /** Where the trusted list is, in the product's own words ("Menu › Settings › Trust List"). */
  menu_path?: string | null
  folders: string[]
  processes: string[]
  steps_checked: boolean
  /** When the steps were checked in a real install (YYYY-MM-DD), and with which product version. */
  checked_on?: string | null
  checked_version?: string | null
  checked_note: string
  tested_note: string
  after_step: string
  needs_action: boolean
}

export interface AvGuides {
  guides: AvGuide[]
  may_affect: string[]
  short_affect: string
}

export const AV_GUIDES_PATH = '/admin/antivirus-guides'

export const useAntivirusGuides = () =>
  useQuery({ queryKey: ['antivirus-guides'], queryFn: () => apiGet<AvGuides>('/antivirus/guides'), staleTime: 3_600_000 })

/** The guide of a product id; "other" when the product is not in the catalogue. */
export const guideFor = (guides: AvGuide[] | undefined, id: string | null | undefined): AvGuide | undefined =>
  guides?.find((g) => g.id === (id ?? 'other'))

/** Show the notice? Not for Defender only, and not when no antivirus is reported. */
export const showsAvNotice = (r: AvRisk | null | undefined): r is AvRisk => !!r && r.risk !== 'none'

export function guideMatches(g: AvGuide, q: string): boolean {
  const s = q.trim().toLowerCase()
  return !s || g.name.toLowerCase().includes(s) || g.steps.some((x) => x.toLowerCase().includes(s))
}

/** "Menu (three lines) > Settings > Trust List" as the trail of the product's own menus. */
export function menuTrail(path: string | null | undefined): string[] {
  return (path ?? '')
    .split(/\s*[>›»]\s*/)
    .map((x) => x.trim())
    .filter(Boolean)
}

/** "2026-10-24" → "24 Oct 2026". */
export function shortDate(d: string): string {
  const t = new Date(`${d}T00:00:00`)
  return Number.isNaN(t.getTime()) ? d : t.toLocaleDateString('en-GB', { day: 'numeric', month: 'short', year: 'numeric' })
}

/** The line under each product in the guides list. */
export function guideState(g: AvGuide): StatusView {
  if (!g.needs_action) return { kind: 'unknown', label: 'Nothing to do' }
  if (g.steps_checked && g.checked_on) return { kind: 'ok', label: `Checked ${shortDate(g.checked_on)}` }
  return { kind: 'unknown', label: 'Steps not checked yet' }
}

/** The guide to show: the only match of a search, else the chosen one if it is still listed, else the first. */
export function pickGuide(list: AvGuide[], chosen: string | null): AvGuide | undefined {
  if (list.length === 1) return list[0]
  return list.find((g) => g.id === chosen) ?? list[0]
}
