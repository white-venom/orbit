// Script library (Phase 2, req 28): super admins keep the scripts; staff with scripts.run run them on devices.
// Types mirror docs/api-contract.md "Jobs, scripts and software".
import { apiDelete, apiGet, apiPatch, apiPost } from './api'
import type { Job } from './jobs'
import type { Ts } from './types'

/** bash runs on Linux devices only; PowerShell and cmd on Windows ones (the backend refuses the others: wrong_os). */
export type ScriptShell = 'powershell' | 'cmd' | 'bash'
export type RunAs = 'system' | 'user'

export interface Script {
  id: number
  name: string
  description: string
  shell: ScriptShell
  body: string
  run_as: RunAs
  timeout_seconds: number
  /** SHA-256 of the body; changes with every edit, like the version. */
  sha256: string
  version: number
  is_active: boolean
  created_by: string
  created_at: Ts
  updated_by: string
  updated_at: Ts
}

export interface ScriptInput {
  name: string
  description: string
  shell: ScriptShell
  body: string
  run_as: RunAs
  timeout_seconds: number
}

export const MIN_TIMEOUT = 10
export const MAX_TIMEOUT = 3600

export const listScripts = () => apiGet<{ items: Script[]; total: number }>('/scripts')
export const createScript = (b: ScriptInput) => apiPost<Script>('/scripts', b)
export const updateScript = (id: number, b: Partial<ScriptInput> & { is_active?: boolean }) => apiPatch<Script>(`/scripts/${id}`, b)
/** `deleted: false` = jobs used it, so it was turned off instead (the job history keeps it). */
export const deleteScript = (id: number) => apiDelete<{ deleted: boolean }>(`/scripts/${id}`)
export const runScript = (id: number, deviceIds: number[]) => apiPost<Job>(`/scripts/${id}/run`, { device_ids: deviceIds })

export const shellLabel: Record<ScriptShell, string> = {
  powershell: 'PowerShell',
  cmd: 'Command prompt (cmd)',
  bash: 'bash (Linux)',
}
export const runAsLabel: Record<RunAs, string> = { system: 'SYSTEM', user: 'The logged-in user' }

/** The operating system a script's shell runs on (the device picker lists only those devices). */
export function scriptOs(shell: ScriptShell): 'windows' | 'linux' {
  return shell === 'bash' ? 'linux' : 'windows'
}

/** "SYSTEM" on Windows is "root" on Linux. */
export function runAsText(s: Pick<Script, 'run_as' | 'shell'>): string {
  if (s.run_as === 'system') return s.shell === 'bash' ? 'root' : 'SYSTEM'
  return runAsLabel.user
}

/** "a1b2c3d4…" — enough to compare with what the job and the audit log show. */
export function shortSha(sha: string, n = 12): string {
  return sha.length > n ? `${sha.slice(0, n)}…` : sha
}

/** "90 s", "5 min", "1 h" */
export function formatTimeout(seconds: number): string {
  if (seconds >= 3600 && seconds % 3600 === 0) return `${seconds / 3600} h`
  if (seconds >= 60 && seconds % 60 === 0) return `${seconds / 60} min`
  return `${seconds} s`
}

export const EMPTY_SCRIPT: ScriptInput = {
  name: '',
  description: '',
  shell: 'powershell',
  body: '',
  run_as: 'system',
  timeout_seconds: 300,
}

/** Field errors before sending (the server checks the same). */
export function validateScript(s: ScriptInput): Partial<Record<keyof ScriptInput, string>> {
  const e: Partial<Record<keyof ScriptInput, string>> = {}
  if (!s.name.trim()) e.name = 'Give the script a name'
  else if (s.name.trim().length > 120) e.name = 'At most 120 characters'
  if (!s.body.trim()) e.body = 'The script is empty'
  if (!Number.isInteger(s.timeout_seconds) || s.timeout_seconds < MIN_TIMEOUT || s.timeout_seconds > MAX_TIMEOUT)
    e.timeout_seconds = `Between ${MIN_TIMEOUT} and ${MAX_TIMEOUT} seconds`
  return e
}

/** The run summary in the "Run on…" dialog: "2 devices · runs as SYSTEM · PowerShell · stops after 5 min". */
export function runSummary(s: Pick<Script, 'run_as' | 'shell' | 'timeout_seconds'>, devices: number): string {
  const who = s.run_as === 'user' ? 'runs as the logged-in user' : `runs as ${s.shell === 'bash' ? 'root' : 'SYSTEM'}`
  return `${devices} ${devices === 1 ? 'device' : 'devices'} · ${who} · ${shellLabel[s.shell]} · stops after ${formatTimeout(s.timeout_seconds)}`
}
