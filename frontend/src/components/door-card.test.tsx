// The device page's "Outside door" card (request 71): the PC's certificate, Revoke with a reason, Allow again.
import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { DeviceDoor } from '@/lib/door'
import type { DeviceDetail } from '@/lib/types'
import { ToastProvider } from '@/components/ui/toast'
import { DoorCard } from './door-card'

const pc = { id: 5, hostname: 'LAPTOP-7', type: 'pc', discovered_by: 'agent' } as unknown as DeviceDetail

const active: DeviceDoor = {
  enabled: true,
  state: 'active',
  blocked: false,
  blocked_at: null,
  blocked_by: null,
  blocked_reason: null,
  last_used_at: new Date().toISOString(),
  last_ip: '203.0.113.50',
  tunnels_open: 2,
  certificates: [
    {
      id: 3,
      serial: '5f5d728f32a83591ba626f057cb37c86ea92735b',
      fingerprint: 'cd'.repeat(32),
      hostname: 'LAPTOP-7',
      device_id: 5,
      key_type: 'RSA 2048',
      state: 'active',
      issued_at: '2026-10-14T05:00:00Z',
      not_after: '2027-01-12T05:00:00Z',
      renew_from: '2026-12-13T05:00:00Z',
      revoked_at: null,
      revoked_by: null,
      revoked_reason: null,
      last_used_at: new Date().toISOString(),
      last_ip: '203.0.113.50',
      uses: 12,
    },
  ],
  can_revoke: true,
  can_allow: true,
}

function json(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })
}

function mount(d: DeviceDetail = pc) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={qc}>
      <ToastProvider>
        <DoorCard d={d} />
      </ToastProvider>
    </QueryClientProvider>,
  )
}

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

describe('Outside door card', () => {
  it('shows the certificate and where the PC came from, and revokes with a reason', async () => {
    const posts: { url: string; body: unknown }[] = []
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string, init?: RequestInit) => {
        if (init?.method === 'POST') {
          posts.push({ url, body: JSON.parse(String(init.body)) })
          return json({ ...active, state: 'revoked', blocked: true, blocked_by: 'admin', blocked_reason: 'Laptop lost', blocked_at: new Date().toISOString() })
        }
        return json(active)
      }),
    )
    mount()
    expect(await screen.findByText('Certificate active')).toBeInTheDocument()
    expect(screen.getByText('203.0.113.50')).toBeInTheDocument()
    expect(screen.getByText(/connected now/)).toBeInTheDocument()
    expect(screen.getByText(/serial/)).toHaveTextContent('5f5d728f32a83591')
    fireEvent.click(screen.getByRole('button', { name: 'Revoke' }))
    expect(await screen.findByText("Revoke LAPTOP-7's outside door access?")).toBeInTheDocument()
    fireEvent.change(screen.getByLabelText(/Reason/), { target: { value: 'Laptop lost' } })
    fireEvent.click(screen.getByRole('button', { name: 'Revoke now' }))
    await waitFor(() => expect(posts).toEqual([{ url: expect.stringMatching(/\/api\/devices\/5\/door\/revoke$/), body: { reason: 'Laptop lost' } }]))
    expect((await screen.findAllByText('Revoked')).length).toBeGreaterThan(0)
    expect(screen.getByText('Laptop lost')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Allow again' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Revoke' })).toBeNull()
  })

  it('a revoked PC: Allow again (super admins)', async () => {
    const posts: string[] = []
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string, init?: RequestInit) => {
        if (init?.method === 'POST') {
          posts.push(url)
          return json({ ...active, state: 'none', certificates: [], blocked: false })
        }
        return json({ ...active, state: 'revoked', blocked: true, blocked_reason: 'Left the company', certificates: [] })
      }),
    )
    mount()
    expect(await screen.findByText(/until a super admin allows it again/)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Allow again' }))
    await waitFor(() => expect(posts).toEqual([expect.stringMatching(/\/api\/devices\/5\/door\/allow$/)]))
    expect(await screen.findByText('Not used')).toBeInTheDocument()
  })

  it('shows no card when the door is switched off', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => json({ ...active, enabled: false })))
    mount()
    await waitFor(() => expect(fetch).toHaveBeenCalled())
    await new Promise((r) => setTimeout(r, 20))
    expect(screen.queryByText('Outside door')).toBeNull()
    expect(screen.queryByText('Certificate active')).toBeNull()
  })

  it('no buttons without the rights; nothing at all for a device without the agent', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => json({ ...active, can_revoke: false, can_allow: false })))
    mount()
    expect(await screen.findByText('Certificate active')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Revoke' })).toBeNull()
    cleanup()
    const fetchMock = vi.fn(async () => json(active))
    vi.stubGlobal('fetch', fetchMock)
    mount({ ...pc, discovered_by: 'scan' } as unknown as DeviceDetail)
    expect(screen.queryByText('Outside door')).toBeNull()
    expect(fetchMock).not.toHaveBeenCalled()
  })
})
