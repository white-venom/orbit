// Request 147: removing PC Helper from a PC (backend app/agent_uninstall.py). Orbit's uninstaller on the PC asks for a
// reason and, while "Allow PC Helper uninstall without approval" is off, for a one-time code from the PC's page.
import { useQuery } from '@tanstack/react-query'
import { apiGet, apiPatch, apiPost } from './api'
import type { Ts } from './types'

export interface DeviceUninstall {
  open: boolean // uninstall allowed without approval
  code: { hint: string; expires_at: Ts; by: string } | null // a waiting one-time code (never the code itself)
  removed: { by: string; reason: string; at: Ts; with_code: boolean } | null
}

export interface UninstallCode {
  code: string // shown once
  expires_at: Ts
}

export const uninstallApi = {
  settings: () => apiGet<{ open: boolean }>('/settings/uninstall'),
  /** Super admins; needs "Confirm it's you" (asked by lib/api.ts). */
  setOpen: (open: boolean) => apiPatch<{ open: boolean }>('/settings/uninstall', { open }),
  device: (id: number) => apiGet<DeviceUninstall>(`/devices/${id}/uninstall`),
  /** devices.manage; needs "Confirm it's you". Valid 24 hours, one use; a new code replaces the old one. */
  makeCode: (id: number) => apiPost<UninstallCode>(`/devices/${id}/uninstall-code`),
}

export const useUninstallSettings = (enabled = true) =>
  useQuery({ queryKey: ['uninstall-settings'], queryFn: uninstallApi.settings, enabled })

export const useDeviceUninstall = (id: number, enabled = true) =>
  useQuery({ queryKey: ['device-uninstall', id], queryFn: () => uninstallApi.device(id), enabled, staleTime: 30_000 })
