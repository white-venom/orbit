// The "waiting for approval" notice on a device page: the normal text for a PC with the agent, and a different one for
// a PC known only from Remote Desktop sessions (no data yet; PC Helper install offered).
import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { AuthProvider } from '@/lib/auth'
import type { User } from '@/lib/types'
import { ToastProvider } from '@/components/ui/toast'
import { TooltipProvider } from '@/components/ui/tooltip'
import { PendingNotice } from './device-pending'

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

const target = { id: 9, hostname: 'BR3-R1-PC99', primary_ip: '10.10.3.199', discovered_by: 'rdp' as const }

async function setup(me: User, rdpOnly: boolean) {
  vi.stubGlobal(
    'fetch',
    vi.fn(async () => new Response(JSON.stringify(me), { status: 200, headers: { 'Content-Type': 'application/json' } })),
  )
  vi.stubGlobal('matchMedia', () => ({ matches: false, addEventListener() {}, removeEventListener() {} }))
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <MemoryRouter>
      <QueryClientProvider client={qc}>
        <ToastProvider>
          <AuthProvider>
            <TooltipProvider>
              <PendingNotice rdpOnly={rdpOnly} target={target} />
            </TooltipProvider>
          </AuthProvider>
        </ToastProvider>
      </QueryClientProvider>
    </MemoryRouter>,
  )
  await screen.findByText(rdpOnly ? 'Seen only through Remote Desktop' : 'Waiting for approval')
}

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

describe('PendingNotice', () => {
  it('keeps the old text for a normal pending device', async () => {
    await setup(user(['devices.view', 'devices.manage']), false)
    expect(screen.getByText(/Orbit already collects its data/)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Install PC Helper/ })).toBeNull()
    expect(await screen.findByRole('link', { name: 'Approve on the Pending page' })).toBeInTheDocument()
  })

  it('tells the truth for a PC seen only through Remote Desktop and offers the PC Helper install', async () => {
    await setup(user(['devices.view', 'devices.manage', 'devices.install']), true)
    expect(screen.queryByText(/Orbit already collects its data/)).toBeNull()
    expect(screen.getByText(/knows this PC only from its Remote Desktop sessions to a server/)).toBeInTheDocument()
    expect(screen.getByText(/Approving it only places it in a room/)).toBeInTheDocument()
    expect(await screen.findByRole('button', { name: /Install PC Helper/ })).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Approve on the Pending page' })).toBeInTheDocument()
  })

  it('hides the install button and the Pending link from people without those rights', async () => {
    await setup(user(['devices.view']), true)
    expect(screen.queryByRole('button', { name: /Install PC Helper/ })).toBeNull()
    expect(screen.queryByRole('link', { name: 'Approve on the Pending page' })).toBeNull()
  })
})
