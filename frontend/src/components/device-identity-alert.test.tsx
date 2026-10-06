// A device that reports another operating system (security review C10): the device page says Orbit keeps the current
// one with its rules, and offers "Keep current" / "Accept the new OS", which send keep / accept_os.
import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { AuthProvider } from '@/lib/auth'
import type { IdentityClaim, User } from '@/lib/types'
import { ToastProvider } from '@/components/ui/toast'
import { TooltipProvider } from '@/components/ui/tooltip'
import { DeviceIdentityAlert } from './device-identity-alert'

const manager: User = {
  id: 2,
  username: 'ravi',
  full_name: 'Ravi',
  designation: 'IT',
  role: 'staff',
  is_active: true,
  totp_enabled: false,
  must_change_password: false,
  permissions: ['devices.view', 'devices.manage'],
  scope: { all: true, branch_ids: [], room_ids: [] },
  last_login_at: null,
  created_at: '2026-09-25T04:00:00Z',
}

const claim: IdentityClaim = {
  id: 7,
  kind: 'os_family',
  severity: 'critical',
  host_id: '10101',
  host_name: 'HO-R1-PC05',
  bound_host_id: '10101',
  bound_host_name: 'Windows',
  ips: [],
  agent_version: '0.2.6',
  mesh_node_id: null,
  current_mesh_node_id: null,
  first_seen_at: '2026-10-05T10:00:00Z',
  last_seen_at: null,
  os_family: 'linux',
  current_os_family: 'windows',
}

function json(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })
}

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

describe('OS family alert', () => {
  it('explains that the current OS stays and sends accept_os', async () => {
    const posts: unknown[] = []
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string, init?: RequestInit) => {
        if (url.endsWith('/identity')) {
          posts.push(JSON.parse(String(init?.body)))
          return json({ id: 5, hostname: 'HO-R1-PC05', identity_claims: [] })
        }
        return json(manager)
      }),
    )
    vi.stubGlobal('matchMedia', () => ({ matches: false, addEventListener() {}, removeEventListener() {} }))
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <QueryClientProvider client={qc}>
        <ToastProvider>
          <AuthProvider>
            <TooltipProvider>
              <DeviceIdentityAlert d={{ id: 5, hostname: 'HO-R1-PC05', identity_claims: [claim], view_only: false }} />
            </TooltipProvider>
          </AuthProvider>
        </ToastProvider>
      </QueryClientProvider>,
    )
    expect(screen.getByRole('heading', { name: 'HO-R1-PC05 reports another operating system' })).toBeInTheDocument()
    expect(screen.getByText(/now says this device runs Linux.*keeps it as Windows/)).toBeInTheDocument()
    fireEvent.click(await screen.findByRole('button', { name: 'Accept the new OS' }))
    expect(await screen.findByText('Treat HO-R1-PC05 as Linux from now on?')).toBeInTheDocument()
    const confirm = screen.getAllByRole('button', { name: 'Accept the new OS' }).at(-1)!
    fireEvent.click(confirm)
    await waitFor(() => expect(posts).toEqual([{ action: 'accept_os', claim_id: 7 }]))
    expect(screen.getByRole('button', { name: 'Keep current' })).toBeInTheDocument()
  })
})
