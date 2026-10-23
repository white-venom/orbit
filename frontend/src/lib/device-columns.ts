// Devices page: the column choice ("Columns" menu, remembered per browser) and the labels of the inventory columns.
import { DASH, formatBytesGb } from './format'
import type { StatusView } from './status'
import type { ActivationFilter, ActivationStatus, AntivirusState, WindowsActivation } from './types'

/** What the "Columns" menu and the saved choice need from one entry of a table's column registry. */
export interface ColumnEntry {
  key: string
  /** Name in the "Columns" menu. */
  label: string
  /** Always shown; listed as ticked and disabled in the menu (e.g. Hostname and Status). */
  always?: boolean
  /** Part of the default set (shown until the user changes the choice). */
  defaultVisible?: boolean
}

export const COLUMNS_STORAGE_KEY = 'orbit-device-columns'

export interface ColumnChoice {
  /** The entries a user can show or hide, in table order. */
  optional: ColumnEntry[]
  /** Keys of the optional columns: every one, and the default set. */
  all: string[]
  defaults: string[]
  isDefault: (cols: readonly string[]) => boolean
  /** A stored choice: {"v":1,"cols":[...]}. Anything else (missing, broken JSON, wrong shape) gives the default. */
  parse: (raw: string | null) => string[]
  load: () => string[]
  save: (cols: readonly string[]) => void
  toggle: (cols: readonly string[], key: string, on: boolean) => string[]
}

/**
 * The shown optional columns of a table, remembered per browser under `storageKey`. Works from the table's
 * registry, so a new registry entry shows up in the menu without other changes. Stored keys the registry no
 * longer has are ignored; a new entry with `defaultVisible` shows only for users who kept the default.
 */
export function columnChoice(storageKey: string, registry: readonly ColumnEntry[]): ColumnChoice {
  const optional = registry.filter((c) => !c.always)
  const all = optional.map((c) => c.key)
  const defaults = optional.filter((c) => c.defaultVisible).map((c) => c.key)
  // Always in table order, never a key the registry doesn't know.
  const inOrder = (keys: Iterable<string>) => {
    const set = new Set(keys)
    return all.filter((k) => set.has(k))
  }
  const isDefault = (cols: readonly string[]) => cols.length === defaults.length && defaults.every((k) => cols.includes(k))

  function parse(raw: string | null): string[] {
    if (!raw) return defaults
    try {
      const v: unknown = JSON.parse(raw)
      if (!v || typeof v !== 'object' || (v as { v?: unknown }).v !== 1) return defaults
      const cols = (v as { cols?: unknown }).cols
      if (!Array.isArray(cols) || !cols.every((c) => typeof c === 'string')) return defaults
      return inOrder(cols as string[])
    } catch {
      return defaults
    }
  }

  return {
    optional,
    all,
    defaults,
    isDefault,
    parse,
    load() {
      try {
        return parse(window.localStorage.getItem(storageKey))
      } catch {
        return defaults // storage blocked (private window, policy): the default, every time
      }
    },
    save(cols) {
      try {
        if (isDefault(cols)) window.localStorage.removeItem(storageKey)
        else window.localStorage.setItem(storageKey, JSON.stringify({ v: 1, cols: inOrder(cols) }))
      } catch {
        // Not saved: the choice lasts until the page is closed.
      }
    },
    toggle(cols, key, on) {
      const next = new Set(cols)
      if (on) next.add(key)
      else next.delete(key)
      return inOrder(next)
    },
  }
}

// ---- Inventory column values ----

// Filler values cheap boards report instead of a serial number (same list as the agent's inventory.ps1).
const PLACEHOLDER_SERIAL =
  /^(|default string|to be filled by o\.e\.m\.?|system serial number|chassis serial number|base board serial number|serialnumber|none|n\/?a|not specified|not applicable|invalid|oem|o\.e\.m\.?|0+|1234567890|123456789|x+|\.+)$/i

/** True for "Default string", "To be filled by O.E.M.", "0000000" and other non-serials. */
export function isPlaceholderSerial(s: string | null | undefined): boolean {
  return PLACEHOLDER_SERIAL.test((s ?? '').trim())
}

const BRANDS: [RegExp, string][] = [
  [/^dell\b/i, 'Dell'],
  [/^(hp|hewlett[- ]packard)\b/i, 'HP'],
  [/^lenovo\b/i, 'Lenovo'],
  [/^gigabyte\b/i, 'Gigabyte'],
  [/^asus(tek)?\b/i, 'ASUS'],
  [/^asrock\b/i, 'ASRock'],
  [/^(msi\b|micro-star)/i, 'MSI'],
  [/^acer\b/i, 'Acer'],
  [/^intel\b/i, 'Intel'],
  [/^microsoft\b/i, 'Microsoft'],
  [/^vmware\b/i, 'VMware'],
  [/^innotek\b/i, 'VirtualBox'],
  [/^supermicro\b/i, 'Supermicro'],
  [/^fujitsu\b/i, 'Fujitsu'],
]

/** Short brand for the list ("Dell Inc." → "Dell"); unknown makers keep their name without "Inc.", "Ltd." etc. */
export function brandLabel(manufacturer: string | null | undefined): string | null {
  const m = (manufacturer ?? '').trim()
  if (!m) return null
  for (const [re, name] of BRANDS) if (re.test(m)) return name
  return m.replace(/[,.]?\s+(inc|ltd|llc|corp(oration)?|co|gmbh|limited|technology co)\.?(,?\s*ltd\.?)?$/i, '').trim() || m
}

/** "Intel(R) Core(TM) i5-10500 CPU @ 3.10GHz" → "Intel Core i5-10500". */
export function cpuLabel(cpu: string | null | undefined): string | null {
  const c = (cpu ?? '').trim()
  if (!c) return null
  const short = c
    .replace(/\((R|TM|C)\)/gi, '')
    .replace(/@.*$/, '')
    .replace(/\s+with\s+Radeon.*$/i, '')
    .replace(/\b(CPU|Processor)\b/gi, '')
    .replace(/\b\d+-Core\b/gi, '')
    .replace(/\s+/g, ' ')
    .trim()
  return short || c
}

export function formatRam(gb: number | null | undefined): string {
  if (gb === null || gb === undefined) return DASH
  return `${Number.isInteger(gb) ? gb : gb.toFixed(1)} GB`
}

/** "477 GB · 190 GB free" */
export function formatStorage(total: number | null | undefined, free: number | null | undefined): string {
  if (total === null || total === undefined) return DASH
  return free === null || free === undefined ? formatBytesGb(total) : `${formatBytesGb(total)} · ${formatBytesGb(free)} free`
}

export const antivirusStatus: Record<AntivirusState, StatusView> = {
  // Each label names its subject: a bare "Outdated" was read as an old PC Helper.
  ok: { kind: 'ok', label: 'Antivirus OK' },
  outdated: { kind: 'warn', label: 'Antivirus outdated' },
  off: { kind: 'crit', label: 'Antivirus off' },
  none: { kind: 'unknown', label: 'No antivirus found' },
  not_reported: { kind: 'unknown', label: 'Antivirus not reported' },
}
/** The list's antivirus status: the state in plain words; a third-party product that is on says it may block Orbit. */
export function antivirusListStatus(av: { state: AntivirusState; risk?: 'none' | 'may_block' }): StatusView {
  if (av.state === 'off') return { kind: 'crit', label: 'Off' }
  if (av.state === 'outdated') return { kind: 'warn', label: 'Out of date' }
  if (av.state === 'ok') return av.risk === 'may_block' ? { kind: 'warn', label: 'May block Orbit' } : { kind: 'ok', label: 'On' }
  return antivirusStatus[av.state]
}
/** "Quick Heal Total Security: May block Orbit" (PDF and tooltips). */
export function antivirusListText(av: { state: AntivirusState; name: string | null; risk?: 'none' | 'may_block' }): string {
  const s = antivirusListStatus(av).label
  return av.name && (av.state === 'ok' || av.state === 'off' || av.state === 'outdated') ? `${av.name}: ${s}` : s
}
/** Sort key for the PC specs column: RAM first, then the processor. */
export function specsSortKey(d: { ram_gb?: number | null; cpu?: string | null }): string | null {
  return d.ram_gb == null ? null : `${String(Math.round(d.ram_gb * 10)).padStart(6, '0')} ${cpuLabel(d.cpu) ?? ''}`
}
/** Problems first when sorted ascending. */
export const ANTIVIRUS_RANK: Record<AntivirusState, number> = { off: 0, outdated: 1, none: 2, not_reported: 3, ok: 4 }

export const activationStatus: Record<ActivationStatus, StatusView> = {
  licensed: { kind: 'ok', label: 'Activated' },
  unlicensed: { kind: 'warn', label: 'Not activated' },
  notification: { kind: 'warn', label: 'Not activated' },
  grace: { kind: 'warn', label: 'Grace period' },
  unknown: { kind: 'unknown', label: "Activation: can't check" },
}
export const ACTIVATION_RANK: Record<ActivationStatus, number> = { unlicensed: 0, notification: 1, grace: 2, unknown: 3, licensed: 4 }

/** Same text as the backend's security issue (risk.ACTIVATION_FIX). */
export const ACTIVATION_FIX = "Activate Windows in Settings → System → Activation, or with the company's volume licence key."

/** Device page text: "Activated (Retail)", "Not activated", "Grace period"… */
export function activationText(a: WindowsActivation): string {
  const base = activationStatus[a.status].label
  return a.status === 'licensed' && a.channel ? `${base} (${a.channel})` : base
}

// List filters (URL params, same values as the API).
export const ANTIVIRUS_FILTERS: { value: AntivirusState; label: string }[] = [
  { value: 'ok', label: 'Antivirus OK' },
  { value: 'outdated', label: 'Antivirus outdated' },
  { value: 'off', label: 'Antivirus off' },
  { value: 'none', label: 'No antivirus found' },
  { value: 'not_reported', label: 'Antivirus not reported' },
]
export const ACTIVATION_FILTERS: { value: ActivationFilter; label: string }[] = [
  { value: 'licensed', label: 'Windows activated' },
  { value: 'not_licensed', label: 'Windows not activated' },
  { value: 'unknown', label: 'Activation not reported' },
]

/** "Orbit agent" filter (URL param `agent`, applied in the browser on the loaded list): a version, or "none". */
export const NO_AGENT_FILTER = 'none'
export function readAgentFilter(v: string | null): string {
  return v === NO_AGENT_FILTER || (v !== null && /^\d{1,4}\.\d{1,4}\.\d{1,6}$/.test(v)) ? v : ''
}
export function matchesAgentFilter(d: { agent_version?: string | null }, filter: string): boolean {
  if (!filter) return true
  return filter === NO_AGENT_FILTER ? !d.agent_version : d.agent_version === filter
}
/** The versions in the loaded list, newest first ("0.10.0" after "0.9.9"). */
export function agentVersionOptions(rows: { agent_version?: string | null }[]): string[] {
  const key = (v: string) => v.split('.').map((n) => n.padStart(6, '0')).join('.')
  return [...new Set(rows.map((d) => d.agent_version).filter((v): v is string => !!v && /^\d+\.\d+\.\d+$/.test(v)))].sort(
    (a, b) => key(b).localeCompare(key(a)),
  )
}

/** Monitors filter (URL param `monitors`, applied in the browser on the loaded list): 2 or more connected screens. */
export const MONITOR_FILTERS: { value: 'multi'; label: string }[] = [{ value: 'multi', label: '2 or more monitors' }]
export function readMonitorsFilter(v: string | null): 'multi' | '' {
  return v === 'multi' ? 'multi' : ''
}
export function hasMultipleMonitors(d: { monitors_count?: number | null }): boolean {
  return (d.monitors_count ?? 0) >= 2
}

/** "May block Orbit" filter (URL param `av_risk`, same value as the API). */
export const AV_RISK_FILTERS: { value: 'may_block'; label: string }[] = [{ value: 'may_block', label: 'May block Orbit' }]
export function readAvRiskFilter(v: string | null): 'may_block' | '' {
  return v === 'may_block' ? 'may_block' : ''
}

export function readAntivirusFilter(v: string | null): AntivirusState | '' {
  return ANTIVIRUS_FILTERS.some((f) => f.value === v) ? (v as AntivirusState) : ''
}
export function readActivationFilter(v: string | null): ActivationFilter | '' {
  return ACTIVATION_FILTERS.some((f) => f.value === v) ? (v as ActivationFilter) : ''
}
