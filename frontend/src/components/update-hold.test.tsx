// "Hold PC Helper updates" on the device page: the control for devices.manage only, a held PC shows its reason with
// Clear hold, and the hold dialog sends "until restart" or "until a date".
import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { AuthProvider } from '@/lib/auth'
import type { DeviceDetail, User } from '@/lib/types'
import { canHoldUpdates, holdDateRange, type UpdateHold as Hold } from '@/lib/update-hold'
import { ToastProvider } from '@/components/ui/toast'
import { TooltipProvider } from '@/components/ui/tooltip'
import { UpdateHold } from './update-hold'

function user(permissions: string[]): User {
  return {
    id: 2,
    username: 'ravi',
    full_name: 'Ravi',
    designation: 'IT',
    role: 'staff',
    is_active: true,
    totp_enabled: false,
    must_change_password: false,
    permissions,
    scope: { all: true, branch_ids: [], room_ids: [] },
    last_login_at: null,
    created_at: '2026-09-25T04:00:00Z',
  } as User
}

const device = {
  id: 5,
  hostname: 'HO-R1-PC05',
  state: 'approved',
  view_only: false,
  os_family: 'windows',
  agent_version: '0.7.3',
  remote: { mesh_node_id: 'node//abc', rdp_address: null },
} as unknown as DeviceDetail

const free: Hold = { held: false, text: null, reason: null, until: null, until_restart: false, set_by: null, set_at: null }
const held: Hold = {
  held: true,
  text: 'held: Orbit Monitor was stuck and side-stepped (until the PC restarts)',
  reason: 'Orbit Monitor was stuck and side-stepped',
  until: null,
  until_restart: true,
  set_by: 'Orbit (autofix)',
  set_at: '2026-10-23T09:00:00Z',
}

function json(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })
}

function setup(me: User, state: Hold, calls: { method: string; body: unknown }[] = []) {
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string, init?: RequestInit) => {
      if (url.endsWith('/devices/5/agent/update-hold')) {
        const method = init?.method ?? 'GET'
        if (method !== 'GET') calls.push({ method, body: init?.body ? JSON.parse(String(init.body)) : null })
        if (method === 'PUT') return json({ ...held, until_restart: true })
        if (method === 'DELETE') return json(free)
        return json(state)
      }
      return json(me)
    }),
  )
  vi.stubGlobal('matchMedia', () => ({ matches: false, addEventListener() {}, removeEventListener() {} }))
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <MemoryRouter>
      <QueryClientProvider client={qc}>
        <ToastProvider>
          <AuthProvider>
            <TooltipProvider>
              <UpdateHold d={device} />
            </TooltipProvider>
          </AuthProvider>
        </ToastProvider>
      </QueryClientProvider>
    </MemoryRouter>,
  )
}

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

describe('Hold PC Helper updates', () => {
  it('is for devices.manage on an approved Windows PC with the agent', () => {
    const can = (p: string) => p === 'devices.manage'
    expect(canHoldUpdates(device, can)).toBe(true)
    expect(canHoldUpdates(device, () => false)).toBe(false)
    expect(canHoldUpdates({ ...device, agent_version: null } as unknown as DeviceDetail, can)).toBe(false)
    expect(canHoldUpdates({ ...device, view_only: true } as unknown as DeviceDetail, can)).toBe(false)
    const { min, max } = holdDateRange(new Date('2026-10-23T10:00:00Z'))
    expect(min).toBe('2026-10-24')
    expect(max).toBe('2027-01-21')
  })

  it('shows nothing without devices.manage', async () => {
    setup(user(['devices.view']), free)
    await new Promise((r) => setTimeout(r, 50))
    expect(screen.queryByRole('button', { name: /Hold updates/ })).toBeNull()
  })

  it('holds until the PC restarts', async () => {
    const calls: { method: string; body: unknown }[] = []
    setup(user(['devices.view', 'devices.manage']), free, calls)
    fireEvent.click(await screen.findByRole('button', { name: 'Hold updates' }))
    const dialog = await screen.findByRole('dialog', { name: 'Hold PC Helper updates on HO-R1-PC05?' })
    expect(dialog).toHaveTextContent('Update to latest asks you to confirm first')
    fireEvent.change(screen.getByLabelText('Why (optional)'), { target: { value: 'lab test' } })
    fireEvent.click(screen.getAllByRole('button', { name: 'Hold updates' }).at(-1) as HTMLElement)
    await waitFor(() => expect(calls).toEqual([{ method: 'PUT', body: { mode: 'restart', reason: 'lab test' } }]))
  })

  it('holds until a date', async () => {
    const calls: { method: string; body: unknown }[] = []
    setup(user(['devices.view', 'devices.manage']), free, calls)
    fireEvent.click(await screen.findByRole('button', { name: 'Hold updates' }))
    await screen.findByRole('dialog')
    fireEvent.click(screen.getByLabelText('Until a date'))
    fireEvent.change(screen.getByLabelText('Hold until'), { target: { value: holdDateRange().min } })
    fireEvent.click(screen.getAllByRole('button', { name: 'Hold updates' }).at(-1) as HTMLElement)
    await waitFor(() => expect(calls).toHaveLength(1))
    expect(calls[0].body).toEqual({ mode: 'date', reason: '', until: holdDateRange().min })
  })

  it('shows why a PC is held and clears the hold', async () => {
    const calls: { method: string; body: unknown }[] = []
    setup(user(['devices.view', 'devices.manage']), held, calls)
    expect(await screen.findByTestId('update-hold-held')).toHaveTextContent('Orbit Monitor was stuck and side-stepped')
    fireEvent.click(screen.getByRole('button', { name: 'Clear hold' }))
    await waitFor(() => expect(calls).toEqual([{ method: 'DELETE', body: null }]))
  })
})
