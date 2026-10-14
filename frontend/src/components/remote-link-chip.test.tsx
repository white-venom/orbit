// The device page's remote-control chip (T7): why it doesn't work, whether an antivirus is the cause, and "Repair
// remote control" for users with devices.manage + remote.control (it posts once, after the confirmation).
import { afterEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { AuthProvider } from '@/lib/auth'
import type { DeviceDetail, Permission, RemoteLink, User } from '@/lib/types'
import { ToastProvider } from '@/components/ui/toast'
import { TooltipProvider } from '@/components/ui/tooltip'
import { RemoteLinkChip } from './remote-link-chip'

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

const link: RemoteLink = {
  state: 'blocked',
  reason:
    'Microsoft Defender flagged the MeshCentral agent on this PC (HackTool:Win64/Meshagent!MSR, 2026-10-10: Quarantine), so it ' +
    "can't connect.",
  fix: 'On the PC, allow it in Windows Security, then use Repair remote control.',
  antivirus: 'yes',
  broken: true,
  applies: true,
  report: null,
  can_repair: true,
  repair_blocker: null,
  repair: null,
}

function json(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })
}

function show(permissions: Permission[], l: RemoteLink | null = link) {
  const posts: { url: string; body: unknown }[] = []
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string, init?: RequestInit) => {
      if (url.endsWith('/remote-link/repair') && init?.method === 'POST') {
        posts.push({ url, body: JSON.parse(String(init.body)) })
        return json({ ...link, repair: { status: 'requested', requested_at: '2026-10-13T10:00:00Z', requested_by: 'ravi', sent_at: null, finished_at: null, detail: null } })
      }
      return json(user(permissions))
    }),
  )
  vi.stubGlobal('matchMedia', () => ({ matches: false, addEventListener() {}, removeEventListener() {} }))
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const d = { id: 5, hostname: 'DESKTOP-IM6BU2R', type: 'pc', view_only: false, remote_link: l } as unknown as DeviceDetail
  render(
    <QueryClientProvider client={qc}>
      <ToastProvider>
        <AuthProvider>
          <TooltipProvider>
            <RemoteLinkChip d={d} />
          </TooltipProvider>
        </AuthProvider>
      </ToastProvider>
    </QueryClientProvider>,
  )
  return posts
}

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

describe('remote-control chip', () => {
  it('says why, names the antivirus and repairs after a confirmation', async () => {
    const posts = show(['devices.view', 'devices.manage', 'remote.control'])
    const chip = screen.getByRole('button', { name: 'Remote control: blocked by antivirus. Show why' })
    fireEvent.click(chip)
    expect(await screen.findByText(link.reason!)).toBeInTheDocument()
    expect(screen.getByText(link.fix!)).toBeInTheDocument()
    expect(screen.getByText('Yes: Microsoft Defender flagged the MeshCentral agent')).toBeInTheDocument()
    const repair = await screen.findByRole('button', { name: 'Repair remote control' })
    await waitFor(() => expect(repair).toBeEnabled())
    fireEvent.click(repair)
    const dialog = await screen.findByRole('dialog', { name: 'Repair remote control on DESKTOP-IM6BU2R?' })
    expect(dialog).toHaveTextContent("reinstalls its MeshCentral agent from Orbit's signed agent release")
    fireEvent.click(screen.getByRole('button', { name: 'Repair' }))
    await waitFor(() => expect(posts).toHaveLength(1))
    expect(posts[0].url).toMatch(/\/api\/devices\/5\/remote-link\/repair$/)
    expect(posts[0].body).toEqual({ replace_unknown: false })
  })

  it('offers "Replace anyway" with a warning when Orbit cannot tell whose agent it is', async () => {
    const blocker =
      "This PC's MeshCentral agent has no readable settings file (.msh), so Orbit can't tell whose agent it is. Use " +
      'Replace anyway only if no other remote tool on it uses MeshCentral.'
    const posts = show(['devices.view', 'devices.manage', 'remote.control'], {
      ...link,
      can_repair: false,
      repair_blocker: blocker,
      can_replace_unknown: true,
    })
    fireEvent.click(screen.getByRole('button', { name: /Remote control: blocked by antivirus/ }))
    expect(await screen.findByText(blocker)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Repair remote control' })).toBeNull()
    fireEvent.click(await screen.findByRole('button', { name: 'Replace anyway' }))
    const dialog = await screen.findByRole('dialog', { name: 'Replace the MeshCentral agent on DESKTOP-IM6BU2R?' })
    expect(dialog).toHaveTextContent('that tool stops working')
    fireEvent.click(screen.getAllByRole('button', { name: 'Replace anyway' }).at(-1)!)
    await waitFor(() => expect(posts).toHaveLength(1))
    expect(posts[0].body).toEqual({ replace_unknown: true })
  })

  it('offers no repair without both rights, and says why it cannot repair', async () => {
    show(['devices.view', 'remote.control'])
    fireEvent.click(screen.getByRole('button', { name: /Remote control: blocked by antivirus/ }))
    expect(await screen.findByText(link.reason!)).toBeInTheDocument()
    // Wait until the signed-in user (without devices.manage) is known, then: no button.
    await waitFor(() => expect(vi.mocked(fetch)).toHaveBeenCalled())
    await act(async () => {
      await new Promise((r) => setTimeout(r, 30))
    })
    expect(screen.queryByRole('button', { name: 'Repair remote control' })).toBeNull()
    cleanup()
    vi.unstubAllGlobals()
    const blocker = "Repair needs the next Orbit agent release on this PC: its updater can't do it yet"
    show(['devices.view', 'devices.manage', 'remote.control'], { ...link, can_repair: false, repair_blocker: blocker })
    fireEvent.click(screen.getByRole('button', { name: /Remote control: blocked by antivirus/ }))
    expect(await screen.findByText(blocker)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Repair remote control' })).toBeNull()
  })

  it('shows nothing when remote control works', () => {
    show(['devices.view'], { ...link, state: 'ok', broken: false, reason: null })
    expect(screen.queryByRole('button', { name: /Remote control/ })).toBeNull()
  })
})
