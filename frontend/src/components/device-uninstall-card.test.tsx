// Request 147: Settings > "PC Helper uninstall" switch and the device page's uninstall card (removed note, code).
import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ReactNode } from 'react'
import type { DeviceDetail } from '@/lib/types'
import type { DeviceUninstall } from '@/lib/agent-uninstall'
import { ToastProvider } from '@/components/ui/toast'
import { DeviceUninstallCard } from './device-uninstall-card'
import { UninstallSettingsCard } from './uninstall-settings-card'

const perms = vi.hoisted(() => ({ manage: true }))
vi.mock('@/lib/auth', () => ({ useAuth: () => ({ can: () => perms.manage }) }))

const pc = { id: 7, hostname: 'ACC-PC-3', type: 'pc', discovered_by: 'agent' } as unknown as DeviceDetail

function json(body: unknown) {
  return new Response(JSON.stringify(body), { status: 200, headers: { 'Content-Type': 'application/json' } })
}

function wrap(node: ReactNode) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={qc}>
      <ToastProvider>{node}</ToastProvider>
    </QueryClientProvider>,
  )
}

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  perms.manage = true
})

describe('PC Helper uninstall settings card', () => {
  it('is Off by default and switches on', async () => {
    const patches: unknown[] = []
    vi.stubGlobal(
      'fetch',
      vi.fn(async (_url: string, init?: RequestInit) => {
        if (init?.method === 'PATCH') {
          const body = JSON.parse(String(init.body)) as { open: boolean }
          patches.push(body)
          return json(body)
        }
        return json({ open: false })
      }),
    )
    wrap(<UninstallSettingsCard />)
    const select = (await screen.findByLabelText('Allow PC Helper uninstall without approval')) as HTMLSelectElement
    expect(select.value).toBe('off')
    fireEvent.change(select, { target: { value: 'on' } })
    await waitFor(() => expect(patches).toEqual([{ open: true }]))
  })
})

describe('Device uninstall card', () => {
  const none: DeviceUninstall = { open: false, code: null, removed: null }

  it('makes a one-time code and shows it once', async () => {
    const posts: string[] = []
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string, init?: RequestInit) => {
        if (init?.method === 'POST') {
          posts.push(url)
          return json({ code: 'K7P-4QX-M2', expires_at: '2026-10-24T10:00:00Z' })
        }
        return json(none)
      }),
    )
    wrap(<DeviceUninstallCard d={pc} />)
    fireEvent.click(await screen.findByRole('button', { name: 'Uninstall code' }))
    expect(await screen.findByLabelText('Uninstall code')).toHaveTextContent('K7P-4QX-M2')
    expect(posts[0]).toContain('/devices/7/uninstall-code')
    expect(screen.getByRole('button', { name: 'New uninstall code' })).toBeInTheDocument()
  })

  it('shows who removed PC Helper and why, also without devices.manage', async () => {
    perms.manage = false
    const removed: DeviceUninstall = {
      ...none,
      removed: { by: 'OFFICE\\ramesh', reason: 'PC moved to the branch', at: new Date().toISOString(), with_code: true },
    }
    vi.stubGlobal('fetch', vi.fn(async () => json(removed)))
    wrap(<DeviceUninstallCard d={pc} />)
    const note = await screen.findByRole('status')
    expect(note).toHaveTextContent('PC Helper removed (by OFFICE\\ramesh, PC moved to the branch')
    expect(screen.queryByRole('button', { name: 'Uninstall code' })).toBeNull()
  })

  it('stays hidden for staff without devices.manage when nothing was removed', async () => {
    perms.manage = false
    const f = vi.fn(async () => json(none))
    vi.stubGlobal('fetch', f)
    const { container } = wrap(<DeviceUninstallCard d={pc} />)
    await waitFor(() => expect(f).toHaveBeenCalled())
    expect(container.textContent).toBe('')
  })
})
