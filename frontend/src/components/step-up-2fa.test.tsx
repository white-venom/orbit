// 2-step verification guards "Confirm it's you" and turning it off (security review C16): with 2FA on the dialog
// asks for the code only, a server that refuses the password switches it to the code, and the Settings "Turn off"
// form sends the password and a current code.
import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { AuthProvider } from '@/lib/auth'
import type { User } from '@/lib/types'
import { ToastProvider } from '@/components/ui/toast'
import { StepUpDialog } from '@/components/step-up-dialog'
import { MemoryRouter } from 'react-router-dom'
import { SettingsPage } from '@/pages/settings'

// Staff (not a super admin), so the Settings page shows no super-admin cards that would call other endpoints.
const bossWith2fa: User = {
  id: 1,
  username: 'ravi',
  full_name: 'Ravi',
  designation: 'IT head',
  role: 'staff',
  is_active: true,
  totp_enabled: true,
  must_change_password: false,
  permissions: ['devices.view'],
  scope: { all: true, branch_ids: [], room_ids: [] },
  last_login_at: null,
  created_at: '2026-09-25T04:00:00Z',
}

function json(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })
}

type Call = { url: string; method: string; body: unknown }

function stubFetch(answer: (c: Call) => Response): Call[] {
  const calls: Call[] = []
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string, init?: RequestInit) => {
      const c = { url, method: init?.method ?? 'GET', body: init?.body ? JSON.parse(String(init.body)) : undefined }
      calls.push(c)
      return answer(c)
    }),
  )
  vi.stubGlobal('matchMedia', () => ({ matches: false, addEventListener() {}, removeEventListener() {} }))
  return calls
}

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

describe('"Confirm it\'s you" with 2-step verification on', () => {
  it('asks for the code only and sends it', async () => {
    const calls = stubFetch((c) =>
      c.method === 'GET'
        ? json({ active: false, expires_at: null, methods: ['totp'] })
        : json({ expires_at: '2026-10-05T10:05:00Z' }),
    )
    const onDone = vi.fn()
    render(<StepUpDialog onDone={onDone} />)
    const field = await screen.findByLabelText('6-digit code')
    expect(screen.queryByLabelText('Your password')).toBeNull()
    expect(screen.queryByRole('button', { name: /instead/ })).toBeNull() // no way back to the password
    expect(screen.getByText(/needs a code from your authenticator app/)).toBeInTheDocument()
    fireEvent.change(field, { target: { value: '12a3456' } })
    fireEvent.click(screen.getByRole('button', { name: 'Confirm' }))
    await waitFor(() => expect(onDone).toHaveBeenCalledWith(true))
    expect(calls.find((c) => c.method === 'POST')?.body).toEqual({ totp_code: '123456' })
  })

  it('without 2FA it asks for the password and offers no code', async () => {
    stubFetch(() => json({ active: false, expires_at: null, methods: ['password'] }))
    render(<StepUpDialog onDone={vi.fn()} />)
    await screen.findByLabelText('Your password')
    await waitFor(() => expect(screen.queryByRole('button', { name: /instead/ })).toBeNull())
  })

  it('switches to the code when the server refuses the password', async () => {
    stubFetch((c) =>
      c.method === 'GET'
        ? json({ detail: 'down' }, 500) // the state could not be read: the dialog starts with the password
        : json({ detail: '2-step verification is on', code: 'totp_required' }, 400),
    )
    const onDone = vi.fn()
    render(<StepUpDialog onDone={onDone} />)
    fireEvent.change(await screen.findByLabelText('Your password'), { target: { value: 'my-password-1' } })
    fireEvent.click(screen.getByRole('button', { name: 'Confirm' }))
    expect(await screen.findByLabelText('6-digit code')).toBeInTheDocument()
    expect(screen.getByRole('alert')).toHaveTextContent('Enter the 6-digit code from your authenticator app')
    expect(onDone).not.toHaveBeenCalled()
  })
})

describe('turning 2-step verification off', () => {
  it('needs the password and a 6-digit code, and sends both', async () => {
    const calls = stubFetch((c) => (c.url.endsWith('/auth/totp/disable') ? new Response(null, { status: 204 }) : json(bossWith2fa)))
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <QueryClientProvider client={qc}>
        <ToastProvider>
          <AuthProvider>
            <MemoryRouter initialEntries={['/settings?open=2fa']}>
              <SettingsPage />
            </MemoryRouter>
          </AuthProvider>
        </ToastProvider>
      </QueryClientProvider>,
    )
    const password = await screen.findByLabelText('Enter your password to turn it off')
    const code = screen.getByLabelText('6-digit code from the app')
    const turnOff = screen.getByRole('button', { name: 'Turn off' })
    fireEvent.change(password, { target: { value: 'my-password-1' } })
    expect(turnOff).toBeDisabled() // no code yet
    fireEvent.change(code, { target: { value: '65 43 21' } })
    expect(turnOff).toBeEnabled()
    fireEvent.click(turnOff)
    await waitFor(() => expect(calls.some((c) => c.url.endsWith('/auth/totp/disable'))).toBe(true))
    expect(calls.find((c) => c.url.endsWith('/auth/totp/disable'))?.body).toEqual({ password: 'my-password-1', code: '654321' })
  })
})
