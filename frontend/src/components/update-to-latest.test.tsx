// "Update to latest" on the device page (request 146): the button only for an outdated PC and the right permissions,
// and the dialog: the warning, the versions, and "Update now" switched on only after typing update.
import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { AuthProvider } from '@/lib/auth'
import type { DeviceDetail, User } from '@/lib/types'
import { updateConfirmed, type UpdatePlan } from '@/lib/update-to-latest'
import { ToastProvider } from '@/components/ui/toast'
import { TooltipProvider } from '@/components/ui/tooltip'
import { UpdateToLatest } from './update-to-latest'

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
  agent_version: '0.2.6',
  remote: { mesh_node_id: 'node//abc', rdp_address: null },
} as unknown as DeviceDetail

const plan: UpdatePlan = {
  outdated: true,
  can_update: true,
  blocker: null,
  current_version: '0.2.6',
  target_version: '0.7.3',
  path: 'repair',
  market_hours: true,
  market_hours_note: 'Trading PC: it updates after the market closes',
  warning_text: 'IT is updating Orbit on this PC now.',
}

function json(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })
}

function setup(me: User, p: UpdatePlan = plan, posts: unknown[] = []) {
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string, init?: RequestInit) => {
      if (url.endsWith('/devices/5/agent/update-to-latest')) {
        if (init?.method === 'POST') {
          posts.push(JSON.parse(String(init.body)))
          return json({
            started: true,
            path: 'repair',
            message: 'Repair PC Helper started; it installs the latest PC Helper (2 to 6 minutes). The people signed in on the PC were told.',
            job_id: 41,
            from_version: '0.2.6',
            to_version: '0.7.3',
            market_hours_overridden: true,
            warning_sent: true,
            warning_note: 'The people signed in on the PC were told',
          })
        }
        return json(p)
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
              <UpdateToLatest d={device} />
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

const RIGHTS = ['devices.view', 'devices.manage', 'remote.control']

describe('Update to latest', () => {
  it('accepts only the word update (spaces and capitals do not matter)', () => {
    expect(updateConfirmed('update')).toBe(true)
    expect(updateConfirmed('  Update ')).toBe(true)
    expect(updateConfirmed('updat')).toBe(false)
    expect(updateConfirmed('yes')).toBe(false)
    expect(updateConfirmed('')).toBe(false)
  })

  it('shows the button with the target version, and the dialog enables Update now only after typing update', async () => {
    const posts: unknown[] = []
    setup(user(RIGHTS), plan, posts)
    fireEvent.click(await screen.findByRole('button', { name: /Update to latest \(0\.7\.3\)/ }))
    const dialog = await screen.findByRole('dialog', { name: 'Update PC Helper on HO-R1-PC05?' })
    expect(dialog).toHaveTextContent('0.2.6')
    expect(dialog).toHaveTextContent('0.7.3')
    expect(dialog).toHaveTextContent('Nothing restarts the PC.')
    expect(dialog).toHaveTextContent('even on a trading PC during market hours')
    expect(dialog).toHaveTextContent('The market is open and this is a trading PC')
    const go = screen.getByRole('button', { name: 'Update now' })
    expect(go).toBeDisabled()
    const box = screen.getByLabelText('Type update to confirm')
    fireEvent.change(box, { target: { value: 'updat' } })
    expect(go).toBeDisabled()
    fireEvent.change(box, { target: { value: 'update' } })
    await waitFor(() => expect(go).toBeEnabled())
    fireEvent.click(go)
    await waitFor(() => expect(posts).toEqual([{ confirm: 'update' }]))
    expect(await screen.findByText(/Repair PC Helper started/)).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Open the job' })).toHaveAttribute('href', '/control/jobs/41')
  })

  it('shows one quiet line with the reason, not a button, when the PC cannot be updated now', async () => {
    setup(user(RIGHTS), { ...plan, can_update: false, blocker: 'The PC is off or its remote control isn’t connected' })
    const line = await screen.findByTestId('update-to-latest-later')
    expect(line).toHaveTextContent(/available · The PC is off or its remote control isn’t connected/)
    expect(screen.queryByRole('button', { name: /Update to latest/ })).not.toBeInTheDocument()
  })

  it('shows nothing when the PC runs the latest, or without the rights', async () => {
    setup(user(RIGHTS), { ...plan, outdated: false, can_update: false })
    await new Promise((r) => setTimeout(r, 50))
    expect(screen.queryByRole('button', { name: /Update to latest/ })).not.toBeInTheDocument()
    cleanup()
    setup(user(['devices.view', 'remote.control']))
    await new Promise((r) => setTimeout(r, 50))
    expect(screen.queryByRole('button', { name: /Update to latest/ })).not.toBeInTheDocument()
  })

  it('warns about a held PC and needs the extra tick before it updates', async () => {
    const posts: unknown[] = []
    setup(user(RIGHTS), { ...plan, held: 'held: Orbit Monitor was stuck and side-stepped (until the PC restarts)' }, posts)
    fireEvent.click(await screen.findByRole('button', { name: /Update to latest/ }))
    const dialog = await screen.findByRole('dialog')
    expect(dialog).toHaveTextContent('Updates are on hold for this PC')
    fireEvent.change(screen.getByLabelText('Type update to confirm'), { target: { value: 'update' } })
    const go = screen.getByRole('button', { name: 'Update now' })
    expect(go).toBeDisabled()
    fireEvent.click(screen.getByRole('checkbox', { name: 'Update it anyway' }))
    await waitFor(() => expect(go).toBeEnabled())
    fireEvent.click(go)
    await waitFor(() => expect(posts).toEqual([{ confirm: 'update', confirm_hold: true }]))
  })
})
