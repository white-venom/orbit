// Every password field has its eye button: the Settings page of someone who still has 2-step verification on (the
// "turn it off" form only shows then, so the e2e check can't reach it without turning 2FA on for the shared admin),
// and the "Confirm it's you" dialog, which renders in its own React root with no providers at all.
import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { AuthProvider } from '@/lib/auth'
import type { User } from '@/lib/types'
import { ToastProvider } from '@/components/ui/toast'
import { StepUpDialog } from '@/components/step-up-dialog'
import { SettingsPage } from './settings'

const staffWith2fa: User = {
  id: 9,
  username: 'ravi',
  full_name: 'Ravi',
  designation: 'IT',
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

/** Names of the password fields on screen that have no eye button right after them. */
function fieldsWithoutEye(): string[] {
  return Array.from(document.querySelectorAll<HTMLInputElement>('input[type="password"]'))
    .filter((el) => {
      const b = el.nextElementSibling
      return !(
        b instanceof HTMLButtonElement &&
        b.type === 'button' &&
        /^Show (password|secret)$/.test(b.getAttribute('aria-label') ?? '') &&
        b.getAttribute('aria-pressed') === 'false'
      )
    })
    .map((el) => el.labels?.[0]?.textContent ?? el.id)
}

function stubBrowser(fetchImpl: (url: string) => Response) {
  vi.stubGlobal('fetch', vi.fn(async (url: string) => fetchImpl(url)))
  vi.stubGlobal('matchMedia', () => ({ matches: false, addEventListener() {}, removeEventListener() {} }))
}

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

describe('password fields have an eye button', () => {
  it('Settings: change password and turning 2-step verification off', async () => {
    stubBrowser(() => json(staffWith2fa))
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <QueryClientProvider client={qc}>
        <ToastProvider>
          <AuthProvider>
            <MemoryRouter initialEntries={['/settings?open=password,2fa']}>
              <SettingsPage />
            </MemoryRouter>
          </AuthProvider>
        </ToastProvider>
      </QueryClientProvider>,
    )
    await screen.findByLabelText('Enter your password to turn it off')
    expect(document.querySelectorAll('input[type="password"]')).toHaveLength(4)
    expect(fieldsWithoutEye()).toEqual([])

    // Shown, then the form is sent: hidden again. Turning 2FA off needs a code too.
    const off = screen.getByLabelText('Enter your password to turn it off')
    fireEvent.change(off, { target: { value: 'my-password-1' } })
    fireEvent.change(screen.getByLabelText('6-digit code from the app'), { target: { value: '123456' } })
    const eyes = screen.getAllByRole('button', { name: 'Show password' })
    fireEvent.click(eyes[eyes.length - 1])
    expect(off).toHaveAttribute('type', 'text')
    fireEvent.click(screen.getByRole('button', { name: 'Turn off' }))
    expect(off).toHaveAttribute('type', 'password')
  })

  it('"Confirm it\'s you" works without any provider and hides the password when Confirm is pressed', async () => {
    stubBrowser((url) =>
      url.endsWith('/auth/step-up') ? json({ active: false, expires_at: null, methods: ['password'] }) : json({}),
    )
    const onDone = vi.fn()
    render(<StepUpDialog onDone={onDone} />)
    const field = await screen.findByLabelText('Your password')
    expect(fieldsWithoutEye()).toEqual([])
    fireEvent.click(screen.getByRole('button', { name: 'Show password' }))
    expect(field).toHaveAttribute('type', 'text')
    fireEvent.click(screen.getByRole('button', { name: 'Confirm' })) // in the footer, outside the form
    await waitFor(() => expect(field).toHaveAttribute('type', 'password'))
  })
})
