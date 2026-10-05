// The sign-in page: "Remember me on this computer" (sent with both steps, hidden when a super admin turned it off)
// and the eye button that shows or hides the password.
import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { TooltipProvider } from '@/components/ui/tooltip'
import type { User } from '@/lib/types'
import { LoginPage } from './login'

const user: User = {
  id: 1,
  username: 'admin',
  full_name: 'Super Admin',
  designation: 'IT',
  role: 'super_admin',
  is_active: true,
  totp_enabled: true,
  must_change_password: false,
  permissions: [],
  scope: { all: true, branch_ids: [], room_ids: [] },
  last_login_at: null,
  created_at: '2026-09-25T04:00:00Z',
}

function json(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })
}

const options = (allow: boolean) => ({ allow_remember: allow, remember_days: 7, session_hours: 12 })

function setup(fetchImpl: (url: string, init?: RequestInit) => Response) {
  const fetchMock = vi.fn(async (url: string, init?: RequestInit) => fetchImpl(url, init))
  vi.stubGlobal('fetch', fetchMock)
  // The Radix checkbox measures itself inside a form; jsdom has no ResizeObserver.
  vi.stubGlobal(
    'ResizeObserver',
    class {
      observe() {}
      unobserve() {}
      disconnect() {}
    },
  )
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={qc}>
      <TooltipProvider>
        <LoginPage />
      </TooltipProvider>
    </QueryClientProvider>,
  )
  const loginBodies = () =>
    fetchMock.mock.calls.filter(([url]) => String(url) === '/api/auth/login').map(([, init]) => JSON.parse(String(init?.body)))
  return { fetchMock, qc, loginBodies }
}

function fill(label: string, value: string) {
  fireEvent.change(screen.getByLabelText(label), { target: { value } })
}

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

describe('LoginPage: remember me', () => {
  it('offers the box and sends it with the password step and again with the 2FA step', async () => {
    let calls = 0
    const { qc, loginBodies } = setup((url) => {
      if (url === '/api/auth/options') return json(options(true))
      calls++
      return calls === 1 ? json({ detail: 'Enter the code', code: 'totp_required' }, 401) : json({ user })
    })
    const box = await screen.findByRole('checkbox', { name: /Remember me on this computer/ })
    expect(screen.getByText("Stay signed in for 7 days. Don't tick this on a shared PC.")).toBeInTheDocument()
    expect(box).toHaveAttribute('aria-checked', 'false')
    fireEvent.click(box)
    expect(box).toHaveAttribute('aria-checked', 'true')

    fill('Username', 'admin')
    fill('Password', 'orbit-admin-123')
    fireEvent.click(screen.getByRole('button', { name: 'Sign in' }))
    await screen.findByRole('heading', { name: '2-step verification' })
    fill('2FA code', '123456')
    fireEvent.click(screen.getByRole('button', { name: 'Verify' }))
    await waitFor(() => expect(qc.getQueryData(['me'])).toEqual(user))

    expect(loginBodies()).toEqual([
      { username: 'admin', password: 'orbit-admin-123', remember: true },
      { username: 'admin', password: 'orbit-admin-123', totp_code: '123456', remember: true },
    ])
  })

  it('sends remember false when the box is left alone', async () => {
    const { qc, loginBodies } = setup((url) => (url === '/api/auth/options' ? json(options(true)) : json({ user })))
    await screen.findByRole('checkbox', { name: /Remember me on this computer/ })
    fill('Username', 'admin')
    fill('Password', 'orbit-admin-123')
    fireEvent.click(screen.getByRole('button', { name: 'Sign in' }))
    await waitFor(() => expect(qc.getQueryData(['me'])).toEqual(user))
    expect(loginBodies()[0].remember).toBe(false)
  })

  it('hides the box when a super admin turned it off', async () => {
    const { fetchMock, qc, loginBodies } = setup((url) =>
      url === '/api/auth/options' ? json(options(false)) : json({ user }),
    )
    await waitFor(() => expect(qc.getQueryData(['auth-options'])).toEqual(options(false)))
    expect(screen.queryByRole('checkbox')).toBeNull()
    expect(screen.queryByText(/Remember me/)).toBeNull()
    fill('Username', 'admin')
    fill('Password', 'orbit-admin-123')
    fireEvent.click(screen.getByRole('button', { name: 'Sign in' }))
    await waitFor(() => expect(loginBodies()).toHaveLength(1))
    expect(loginBodies()[0].remember).toBe(false)
    expect(fetchMock).toHaveBeenCalledWith('/api/auth/options', expect.objectContaining({ method: 'GET' }))
  })

  it('hides the box when the options cannot be read', async () => {
    const { fetchMock } = setup(() => json({ detail: 'Server error', code: 'server_error' }, 500))
    await waitFor(() => expect(fetchMock).toHaveBeenCalled())
    await new Promise((r) => setTimeout(r, 0))
    expect(screen.queryByRole('checkbox')).toBeNull()
  })
})

describe('LoginPage: show password', () => {
  it('toggles the field between hidden and shown without sending the form', () => {
    const { loginBodies } = setup((url) => (url === '/api/auth/options' ? json(options(true)) : json({ user })))
    fill('Username', 'admin')
    fill('Password', 'secret-pass')
    const field = screen.getByLabelText('Password')
    expect(field).toHaveAttribute('type', 'password')
    expect(field).toHaveAttribute('autocomplete', 'current-password')

    const eye = screen.getByRole('button', { name: 'Show password' })
    expect(eye).toHaveAttribute('type', 'button')
    expect(eye).toHaveAttribute('aria-pressed', 'false')
    fireEvent.click(eye)
    expect(field).toHaveAttribute('type', 'text')
    expect(field).toHaveValue('secret-pass')
    expect(field).toHaveAttribute('autocomplete', 'current-password')
    const hide = screen.getByRole('button', { name: 'Hide password' })
    expect(hide).toHaveAttribute('aria-pressed', 'true')
    fireEvent.click(hide)
    expect(field).toHaveAttribute('type', 'password')
    expect(loginBodies()).toEqual([])
  })

  it('hides the password again after a failed sign-in', async () => {
    setup((url) =>
      url === '/api/auth/options'
        ? json(options(true))
        : json({ detail: 'Wrong username or password', code: 'invalid_credentials' }, 401),
    )
    fill('Username', 'admin')
    fill('Password', 'wrong-pass')
    fireEvent.click(screen.getByRole('button', { name: 'Show password' }))
    expect(screen.getByLabelText('Password')).toHaveAttribute('type', 'text')
    fireEvent.click(screen.getByRole('button', { name: 'Sign in' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('Wrong username or password.')
    expect(screen.getByLabelText('Password')).toHaveAttribute('type', 'password')
    expect(screen.getByRole('button', { name: 'Show password' })).toHaveAttribute('aria-pressed', 'false')
  })
})
