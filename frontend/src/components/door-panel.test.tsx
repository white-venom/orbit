// The Firewalls page's "Outside door" panel (request 71): the door's state, blocked addresses with Unblock, the
// never-block list (super admins).
import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { DoorStatus } from '@/lib/door'
import { ToastProvider } from '@/components/ui/toast'
import { DoorPanel } from './door-panel'

const status: DoorStatus = {
  enabled: true,
  ready: true,
  ca: { fingerprint: 'ab'.repeat(32), not_after: '2046-10-14T00:00:00Z', subject: 'CN=Orbit outside door CA' },
  ca_error: null,
  guard: { seen_at: new Date().toISOString(), running: true, version: '1.0.0', up_seconds: 60, open: 3, accepted: 40, refused: 2, blocked_refused: 5, listen: '8444' },
  tunnels_open: 3,
  pcs_connected: 2,
  certificates: { active: 2, pcs: 2, used_7d: 2, revoked: 1, expiring_30d: 0 },
  refused_24h: 37,
  addresses_24h: 2,
  top_refused: [
    { ip: '198.51.100.7', count: 30, last_at: new Date().toISOString(), reasons: [{ reason: 'bad_certificate', label: 'Wrong, expired or self-made certificate', count: 30 }] },
  ],
  blocked: [
    {
      ip: '198.51.100.7',
      until: '2026-10-14T06:00:00Z',
      level: 0,
      duration_minutes: 15,
      reason: '20 refused attempts in 10 minutes (wrong, expired or self-made certificate)',
      times: 1,
      first_blocked_at: '2026-10-14T05:45:00Z',
      last_blocked_at: '2026-10-14T05:45:00Z',
    },
  ],
  never_block: ['203.0.113.10'],
  rules: { block_after: 20, window_minutes: 10, block_steps_minutes: [15, 60, 360, 1440, 10080], cert_days: 90, renew_days: 30 },
  can_unblock: true,
  can_edit_never_block: true,
}

function json(body: unknown, status = 200) {
  return new Response(body === undefined ? null : JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })
}

function mount() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={qc}>
      <ToastProvider>
        <DoorPanel />
      </ToastProvider>
    </QueryClientProvider>,
  )
}

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

describe('Outside door panel', () => {
  it('shows the door open, the counts, the blocked address and unblocks it', async () => {
    const calls: { method: string; url: string; body?: unknown }[] = []
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string, init?: RequestInit) => {
        const method = init?.method ?? 'GET'
        calls.push({ method, url, body: init?.body ? JSON.parse(String(init.body)) : undefined })
        if (method === 'DELETE') return new Response(null, { status: 204 })
        return json(status)
      }),
    )
    mount()
    const panel = await screen.findByRole('region', { name: 'Outside door' })
    expect(await within(panel).findByText('Open')).toBeInTheDocument()
    expect(within(panel).getByText(/answers only Orbit's programs/)).toBeInTheDocument()
    expect(within(panel).getByText('37 attempts from 2 addresses')).toBeInTheDocument()
    expect(within(panel).getByText(/20 refused attempts in 10 minutes block an address for 15 minutes/)).toBeInTheDocument()
    fireEvent.click(within(panel).getByRole('button', { name: 'Unblock 198.51.100.7' }))
    expect(await screen.findByText('Unblock 198.51.100.7?')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Unblock' }))
    await waitFor(() => expect(calls.some((c) => c.method === 'DELETE' && c.url.endsWith('/api/door/blocks/198.51.100.7'))).toBe(true))
  })

  it('checks the never-block list before saving and sends the addresses', async () => {
    const puts: unknown[] = []
    vi.stubGlobal(
      'fetch',
      vi.fn(async (_url: string, init?: RequestInit) => {
        if (init?.method === 'PUT') {
          const body = JSON.parse(String(init.body)) as { addresses: string[] }
          puts.push(body)
          return json({ addresses: body.addresses })
        }
        return json(status)
      }),
    )
    mount()
    const box = await screen.findByLabelText('Never block these addresses')
    expect((box as HTMLTextAreaElement).value).toBe('203.0.113.10')
    const save = screen.getByRole('button', { name: 'Save list' })
    expect(save).toBeDisabled()
    fireEvent.change(box, { target: { value: '203.0.113.10\nbranch-office' } })
    expect(screen.getByText(/"branch-office" is not an address/)).toBeInTheDocument()
    expect(save).toBeDisabled()
    fireEvent.change(box, { target: { value: '203.0.113.10, 198.51.100.0/28' } })
    expect(save).toBeEnabled()
    fireEvent.click(save)
    await waitFor(() => expect(puts).toEqual([{ addresses: ['203.0.113.10', '198.51.100.0/28'] }]))
  })

  it('shows nothing when the door is switched off (the default), not even while it loads', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => json({ ...status, enabled: false })))
    mount()
    expect(screen.queryByRole('region', { name: 'Outside door' })).toBeNull()
    await waitFor(() => expect(fetch).toHaveBeenCalled())
    await new Promise((r) => setTimeout(r, 20))
    expect(screen.queryByRole('region', { name: 'Outside door' })).toBeNull()
    expect(screen.queryByText(/Outside door/)).toBeNull()
  })

  it('says the door is closed when the guard never reported, and hides the actions without the rights', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => json({ ...status, guard: null, can_unblock: false, can_edit_never_block: false })),
    )
    mount()
    const panel = await screen.findByRole('region', { name: 'Outside door' })
    expect(await within(panel).findByText('Closed')).toBeInTheDocument()
    expect(within(panel).getByText(/never been turned on: port 8444 on the Orbit host is closed/)).toBeInTheDocument()
    expect(within(panel).queryByRole('button', { name: /Unblock/ })).toBeNull()
    expect(within(panel).queryByLabelText('Never block these addresses')).toBeNull()
    expect(within(panel).getByText('203.0.113.10')).toBeInTheDocument()
  })
})
