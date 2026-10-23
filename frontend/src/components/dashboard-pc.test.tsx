// Request 152: the device page's "Dashboard PC" button, dialog and chip.
import { afterEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { AuthProvider } from '@/lib/auth'
import { DASHBOARD_PC_TEXT, type DashboardPc } from '@/lib/dashboard-pcs'
import type { DeviceDetail, Permission, User } from '@/lib/types'
import { ToastProvider } from '@/components/ui/toast'
import { TooltipProvider } from '@/components/ui/tooltip'
import { DashboardPcChip } from './dashboard-pc'

const user = (permissions: Permission[]): User => ({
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
})

const off: DashboardPc = { on: false, state: 'off', detail: null, for_username: null, set_by: null, set_at: null, tried_at: null, done_at: null }

function json(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })
}

function show(permissions: Permission[], now: DashboardPc = off, os = 'Windows 11 Pro') {
  const puts: unknown[] = []
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string, init?: RequestInit) => {
      if (url.includes('/dashboard-pc')) {
        if (init?.method === 'PUT') {
          puts.push(JSON.parse(String(init.body)))
          return json({ ...now, on: true, state: 'waiting', detail: "Waiting: the PC is off or its remote control isn't connected" })
        }
        return json(now)
      }
      return json(user(permissions))
    }),
  )
  vi.stubGlobal('matchMedia', () => ({ matches: false, addEventListener() {}, removeEventListener() {} }))
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const d = {
    id: 7,
    hostname: 'PRINCE-PC',
    type: 'pc',
    state: 'approved',
    view_only: false,
    os: { name: os },
    remote: { mesh_node_id: 'node//x', rdp_address: null },
  } as unknown as DeviceDetail
  render(
    <QueryClientProvider client={qc}>
      <ToastProvider>
        <AuthProvider>
          <TooltipProvider>
            <DashboardPcChip d={d} />
            <DashboardPcChip d={d} always />
          </TooltipProvider>
        </AuthProvider>
      </ToastProvider>
    </QueryClientProvider>,
  )
  return puts
}

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

describe('Dashboard PC on the device page', () => {
  it('says what it does and turns it on', async () => {
    const puts = show(['devices.view', 'devices.manage', 'remote.control'])
    fireEvent.click(await screen.findByRole('button', { name: 'Dashboard PC: Off. Change or show details' }))
    const dialog = await screen.findByRole('dialog', { name: 'Dashboard PC: PRINCE-PC' })
    expect(dialog).toHaveTextContent(DASHBOARD_PC_TEXT)
    fireEvent.click(await screen.findByRole('button', { name: 'Turn on' }))
    await waitFor(() => expect(puts).toEqual([{ on: true }]))
    // While it waits, the chip shows next to the remote-control chip.
    expect(await screen.findByRole('button', { name: 'Dashboard PC: Waiting. Show details' })).toBeInTheDocument()
  })

  it('shows Ready and offers Turn off', async () => {
    show(['devices.view', 'devices.manage', 'remote.control'], { ...off, on: true, state: 'ready', for_username: 'prince' })
    fireEvent.click(await screen.findByRole('button', { name: 'Dashboard PC: Ready. Show details' }))
    const dialog = await screen.findByRole('dialog', { name: 'Dashboard PC: PRINCE-PC' })
    expect(dialog).toHaveTextContent('for prince')
    expect(await screen.findByRole('button', { name: 'Turn off' })).toBeInTheDocument()
  })

  it('only shows the state without both rights, and nothing for a Linux PC', async () => {
    show(['devices.view', 'remote.control'])
    await act(async () => {
      await new Promise((r) => setTimeout(r, 30))
    })
    fireEvent.click(await screen.findByRole('button', { name: 'Dashboard PC: Off. Change or show details' }))
    await screen.findByRole('dialog', { name: 'Dashboard PC: PRINCE-PC' })
    expect(screen.queryByRole('button', { name: 'Turn on' })).toBeNull()
    cleanup()
    vi.unstubAllGlobals()
    show(['devices.view', 'devices.manage', 'remote.control'], { ...off, on: true, state: 'ready' }, 'Ubuntu 24.04.1 LTS')
    await act(async () => {
      await new Promise((r) => setTimeout(r, 30))
    })
    expect(screen.queryByRole('button', { name: /Dashboard PC/ })).toBeNull()
  })
})
