// "Confirm it's you lasts" (Settings > Sign-in): the choices on the card, what is saved, and the line in the
// "Confirm it's you" dialog ("You won't be asked again for N minutes.").
import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { ToastProvider } from '@/components/ui/toast'
import { StepUpDialog } from '@/components/step-up-dialog'
import { SignInCard } from '@/components/sign-in-settings-card'
import { stepUpChoice, stepUpNote } from '@/lib/sign-in'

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
  // The Radix checkbox measures itself inside a form; jsdom has no ResizeObserver.
  vi.stubGlobal(
    'ResizeObserver',
    class {
      observe() {}
      unobserve() {}
      disconnect() {}
    },
  )
  vi.stubGlobal('matchMedia', () => ({ matches: false, addEventListener() {}, removeEventListener() {} }))
  return calls
}

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

const options = {
  allow_remember: true,
  remember_days: 7,
  session_hours: 12,
  remember_idle_days: 3,
  step_up_minutes: 30,
}

function renderCard() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={qc}>
      <ToastProvider>
        <SignInCard />
      </ToastProvider>
    </QueryClientProvider>,
  )
}

describe('the line in the dialog', () => {
  it('says how long the confirmation lasts', async () => {
    stubFetch(() => json({ active: false, expires_at: null, methods: ['password'], minutes: 15 }))
    render(<StepUpDialog onDone={vi.fn()} />)
    expect(await screen.findByText("You won't be asked again for 15 minutes.")).toBeInTheDocument()
    expect(screen.queryByText(/for 5 minutes/)).toBeNull()
  })

  it('shows the same line with a 2FA code', async () => {
    stubFetch(() => json({ active: false, expires_at: null, methods: ['totp'], minutes: 60 }))
    render(<StepUpDialog onDone={vi.fn()} />)
    expect(await screen.findByText("You won't be asked again for 60 minutes.")).toBeInTheDocument()
  })

  it('shows no number until the server has said (and never a made-up one)', async () => {
    stubFetch(() => json({ detail: 'x' }, 500))
    render(<StepUpDialog onDone={vi.fn()} />)
    await screen.findByLabelText('Your password')
    expect(screen.queryByText(/asked again/)).toBeNull()
  })

  it('stepUpNote falls back to 30 for a value outside the choices', () => {
    expect(stepUpNote(5)).toBe("You won't be asked again for 5 minutes.")
    expect(stepUpNote(undefined)).toBe("You won't be asked again for 30 minutes.")
    expect(stepUpNote(45)).toBe("You won't be asked again for 30 minutes.")
    expect(stepUpChoice(60)).toBe(60)
    expect(stepUpChoice(120)).toBe(30)
  })
})

describe('the Settings > Sign-in card', () => {
  it('offers 5, 15, 30 and 60 minutes, with the saved one chosen', async () => {
    stubFetch(() => json({ ...options, step_up_minutes: 15 }))
    renderCard()
    const select = (await screen.findByLabelText("Confirm it's you lasts")) as HTMLSelectElement
    expect(Array.from(select.options).map((o) => o.value)).toEqual(['5', '15', '30', '60'])
    expect(Array.from(select.options).map((o) => o.textContent)).toEqual([
      '5 minutes',
      '15 minutes',
      '30 minutes',
      '60 minutes',
    ])
    expect(select.value).toBe('15')
  })

  it('starts on 30 when the server sends nothing or something else', async () => {
    stubFetch(() => json({ ...options, step_up_minutes: 7 }))
    renderCard()
    const select = (await screen.findByLabelText("Confirm it's you lasts")) as HTMLSelectElement
    expect(select.value).toBe('30')
    expect(screen.getByRole('button', { name: 'Save' })).toBeDisabled()
  })

  it('saves only the changed minutes', async () => {
    const calls = stubFetch((c) =>
      c.method === 'PATCH' ? json({ ...options, step_up_minutes: 60 }) : json(options),
    )
    renderCard()
    const select = await screen.findByLabelText("Confirm it's you lasts")
    fireEvent.change(select, { target: { value: '60' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(calls.some((c) => c.method === 'PATCH')).toBe(true))
    expect(calls.find((c) => c.method === 'PATCH')?.body).toEqual({ allow_remember: true, step_up_minutes: 60 })
  })
})
