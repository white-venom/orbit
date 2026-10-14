// The device page's "Wake from sleep" card and "Fix wake settings" (T10): the state with the reason and the checks,
// the fix button only for users who may, and the fix dialog's network-drop tick and request.
import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { AuthProvider } from '@/lib/auth'
import type { DeviceDetail, User } from '@/lib/types'
import type { WakeReadiness } from '@/lib/wake'
import { ToastProvider } from '@/components/ui/toast'
import { TooltipProvider } from '@/components/ui/tooltip'
import { WakeCard } from './wake-card'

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

const wake: WakeReadiness = {
  state: 'no',
  reason: "'Wake on Magic Packet' is off on Realtek PCIe GbE Family Controller",
  fix: "Use 'Fix wake settings', or turn it on in the network card's Advanced settings",
  fixable: true,
  checks: [
    { key: 'cable', label: 'Network cable', state: 'ok', text: 'Connected by cable (Ethernet)' },
    { key: 'magic', label: "'Wake on Magic Packet'", state: 'bad', text: "'Wake on Magic Packet' is off on Realtek" },
    {
      key: 'hibernate',
      label: 'Hibernate after sleep',
      state: 'unknown',
      text: 'After 3 hours of sleep Windows moves it to hibernate, and the card may not wake it from there',
    },
  ],
  notes: ['The PC’s BIOS must allow wake-on-LAN too.'],
  network: '192.168.5.0/24',
  mac: '10:FF:E0:06:9E:85',
  card: 'Realtek PCIe GbE Family Controller',
  senders: 4,
  senders_online: 2,
  last_sleep: { at: '2026-10-13T08:00:00Z', state: 'hibernate' },
  last_wake: { at: '2026-10-13T09:00:00Z', source: 'Power Button' },
  hibernate_after_s: 10800,
  fast_startup: false,
  as_of: '2026-10-13T10:00:00Z',
}

const device = { id: 5, hostname: 'HO-R1-PC05', state: 'approved', view_only: false, os_family: 'windows', wake } as unknown as DeviceDetail

function json(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })
}

function setup(me: User, posts: unknown[] = [], users: string | null = null) {
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string, init?: RequestInit) => {
      if (url.includes('/wake-fix')) {
        posts.push(JSON.parse(String(init?.body)))
        return json({ id: 77, kind: 'power.fix_wake', title: 'Fix wake settings on HO-R1-PC05', targets: [], counts: {} }, 201)
      }
      if (url.endsWith('/devices/5/power'))
        return json({ wake, can_fix_wake: true, fix_wake_refusal: null, fix_wake_users: users })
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
              <WakeCard d={device} />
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

describe('Wake from sleep card', () => {
  it('shows the state, the reason with the fix, the checks and the last sleep and wake', () => {
    setup(user(['devices.view']))
    expect(screen.getByText('Wake from sleep')).toBeInTheDocument()
    expect(screen.getByText('Can’t be woken')).toBeInTheDocument()
    expect(screen.getByText(/'Wake on Magic Packet' is off on Realtek PCIe GbE Family Controller\./)).toBeInTheDocument()
    expect(screen.getByText(/Use 'Fix wake settings'/)).toBeInTheDocument()
    const checks = screen.getByRole('list', { name: 'Wake checks' })
    expect(checks).toHaveTextContent('Network cable: Connected by cable (Ethernet)')
    expect(checks).toHaveTextContent("'Wake on Magic Packet': 'Wake on Magic Packet' is off on Realtek")
    expect(screen.getByText(/\(hibernate\)/)).toBeInTheDocument()
    expect(screen.getByText(/woken by Power Button/)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Fix wake settings' })).not.toBeInTheDocument()
  })

  it('fixes the settings after the network-drop tick, with the hibernate fix off unless ticked', async () => {
    const posts: unknown[] = []
    setup(user(['devices.view', 'devices.manage', 'power.control']), posts)
    fireEvent.click(await screen.findByRole('button', { name: 'Fix wake settings' }))
    const dialog = await screen.findByRole('dialog', { name: 'Fix wake settings on HO-R1-PC05?' })
    expect(dialog).toBeInTheDocument()
    const go = () => screen.getAllByRole('button', { name: 'Fix wake settings' }).at(-1)!
    expect(go()).toBeDisabled()
    expect(await screen.findByRole('checkbox', { name: /Hibernate after/ })).not.toBeChecked()
    fireEvent.click(screen.getByRole('checkbox', { name: /network drops for a few seconds/ }))
    await waitFor(() => expect(go()).toBeEnabled())
    fireEvent.click(go())
    await waitFor(() =>
      expect(posts).toEqual([{ fast_startup_off: false, hibernate_after_off: false, confirm_network_drop: true }]),
    )
    expect(await screen.findByRole('link', { name: 'Open the job' })).toHaveAttribute('href', '/control/jobs/77')
  })

  it('needs a second tick when people are signed in, and sends it', async () => {
    const posts: unknown[] = []
    setup(user(['devices.view', 'devices.manage', 'power.control']), posts, '2 people are signed in; their session will drop for a few seconds')
    fireEvent.click(await screen.findByRole('button', { name: 'Fix wake settings' }))
    await screen.findByRole('dialog', { name: 'Fix wake settings on HO-R1-PC05?' })
    const go = () => screen.getAllByRole('button', { name: 'Fix wake settings' }).at(-1)!
    fireEvent.click(await screen.findByRole('checkbox', { name: /network drops for a few seconds/ }))
    expect(go()).toBeDisabled()
    fireEvent.click(await screen.findByRole('checkbox', { name: /2 people are signed in/ }))
    await waitFor(() => expect(go()).toBeEnabled())
    fireEvent.click(go())
    await waitFor(() =>
      expect(posts).toEqual([
        { fast_startup_off: false, hibernate_after_off: false, confirm_network_drop: true, confirm_users: true },
      ]),
    )
  })
})
