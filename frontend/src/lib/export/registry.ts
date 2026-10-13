// Every page's export, loaded only when its Export dialog opens (each spec is its own small chunk). The key is the
// spec's `page` (the file name part and the remembered-choice key); registry.test.ts checks every spec.
import { apiGet, apiPost } from '@/lib/api'
import type { ExportSpec } from './types'

// eslint-disable-next-line @typescript-eslint/no-explicit-any
type SpecModule = { spec: ExportSpec<any> }

export const EXPORT_SPECS = {
  overview: () => import('./specs/overview'),
  devices: () => import('./specs/devices'),
  device: () => import('./specs/device'),
  placement: () => import('./specs/placement'),
  pending: () => import('./specs/pending'),
  rdp: () => import('./specs/rdp'),
  logins: () => import('./specs/logins'),
  security: () => import('./specs/security'),
  alerts: () => import('./specs/alerts'),
  lines: () => import('./specs/lines'),
  firewalls: () => import('./specs/firewalls'),
  networks: () => import('./specs/networks'),
  'network-devices': () => import('./specs/network-devices'),
  usage: () => import('./specs/usage'),
  jobs: () => import('./specs/jobs'),
  job: () => import('./specs/job'),
  scripts: () => import('./specs/scripts'),
  software: () => import('./specs/software'),
  'power-schedules': () => import('./specs/power-schedules'),
  messages: () => import('./specs/messages'),
  'windows-updates': () => import('./specs/windows-updates'),
  restrictions: () => import('./specs/restrictions'),
  'work-hours': () => import('./specs/work-hours'),
  'app-usage': () => import('./specs/app-usage'),
  'copy-paste': () => import('./specs/copy-paste'),
  compliance: () => import('./specs/compliance'),
  locations: () => import('./specs/locations'),
  'install-codes': () => import('./specs/install-codes'),
  staff: () => import('./specs/staff'),
  categories: () => import('./specs/categories'),
  'agent-updates': () => import('./specs/agent-updates'),
  audit: () => import('./specs/audit'),
} satisfies Record<string, () => Promise<SpecModule>>

export type ExportPage = keyof typeof EXPORT_SPECS

export async function loadSpec(page: ExportPage): Promise<SpecModule['spec']> {
  return (await EXPORT_SPECS[page]()).spec
}

export interface ExportInfo {
  /** The firm's name from Reports settings ("" = none): printed above the title. */
  firm_name: string
}

export const exportApi = {
  info: () => apiGet<ExportInfo>('/exports/info'),
  /** The audit entry for a saved PDF (page, sections, rows). */
  log: (b: { page: string; title: string; note?: string; sections: string[]; rows: number; device_id?: number | null }) =>
    apiPost<void>('/exports/log', b),
}
