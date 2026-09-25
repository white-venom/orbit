import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { AuthProvider } from '@/lib/auth'
import type { User } from '@/lib/types'
import { SetPasswordPage } from './set-password'

const user: User = {
  id: 7,
  username: 'ravi',
  full_name: 'Ravi',
  designation: 'IT',
  role: 'staff',
  is_active: true,
  totp_enabled: false,
  must_change_password: true,
  permissions: ['devices.view'],
  scope: { all: true, branch_ids: [], room_ids: [] },
  last_login_at: null,
  created_at: '2026-09-25T04:00:00Z',
}

function json(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })
}

function setup(fetchImpl: (url: string, init?: RequestInit) => Response) {
  const fetchMock = vi.fn(async (url: string, init?: RequestInit) => fetchImpl(url, init))
  vi.stubGlobal('fetch', fetchMock)
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={qc}>
      <AuthProvider>
        <SetPasswordPage />
      </AuthProvider>
    </QueryClientProvider>,
  )
  return { fetchMock, qc }
}

function fill(label: string, value: string) {
  fireEvent.change(screen.getByLabelText(label), { target: { value } })
}

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

describe('SetPasswordPage', () => {
  it('checks the fields before sending anything', async () => {
    const { fetchMock } = setup(() => json(user))
    await screen.findByText('ravi')
    fill('Temporary password', 'temp-password-1')
    fill('New password', 'temp-password-1')
    fill('Confirm new password', 'something-else')
    fireEvent.click(screen.getByRole('button', { name: /save and continue/i }))
    expect(await screen.findByText('Choose a different password')).toBeInTheDocument()
    expect(screen.getByText('Passwords do not match')).toBeInTheDocument()
    expect(fetchMock.mock.calls.some(([url]) => String(url).includes('change-password'))).toBe(false)
  })

  it('changes the password and loads the updated user', async () => {
    let changed = false
    const { fetchMock, qc } = setup((url, init) => {
      if (url.endsWith('/auth/change-password')) {
        expect(JSON.parse(String(init?.body))).toEqual({ current_password: 'temp-password-1', new_password: 'my-new-password-1' })
        changed = true
        return new Response(null, { status: 204 })
      }
      return json({ ...user, must_change_password: !changed })
    })
    await screen.findByText('ravi')
    fill('Temporary password', 'temp-password-1')
    fill('New password', 'my-new-password-1')
    fill('Confirm new password', 'my-new-password-1')
    fireEvent.click(screen.getByRole('button', { name: /save and continue/i }))
    await waitFor(() => expect((qc.getQueryData(['me']) as User).must_change_password).toBe(false))
    expect(fetchMock).toHaveBeenCalledWith('/api/auth/change-password', expect.objectContaining({ method: 'POST' }))
  })

  it('shows a clear message for a wrong temporary password', async () => {
    setup((url) =>
      url.endsWith('/auth/change-password') ? json({ detail: 'Current password is wrong', code: 'wrong_password' }, 400) : json(user),
    )
    await screen.findByText('ravi')
    fill('Temporary password', 'bad-password-1')
    fill('New password', 'my-new-password-1')
    fill('Confirm new password', 'my-new-password-1')
    fireEvent.click(screen.getByRole('button', { name: /save and continue/i }))
    expect(await screen.findByRole('alert')).toHaveTextContent('The temporary password is wrong.')
  })
})
