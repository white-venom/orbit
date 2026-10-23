// Settings > Outside door (super admins): the Off / On switch.
import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { ToastProvider } from '@/components/ui/toast'
import { OutsideDoorCard } from './door-settings-card'

function json(body: unknown) {
  return new Response(JSON.stringify(body), { status: 200, headers: { 'Content-Type': 'application/json' } })
}

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

describe('Outside door settings card', () => {
  it('shows Off by default, the help line, and switches it on', async () => {
    const patches: unknown[] = []
    vi.stubGlobal(
      'fetch',
      vi.fn(async (_url: string, init?: RequestInit) => {
        if (init?.method === 'PATCH') {
          const body = JSON.parse(String(init.body)) as { enabled: boolean }
          patches.push(body)
          return json(body)
        }
        return json({ enabled: false })
      }),
    )
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <QueryClientProvider client={qc}>
        <ToastProvider>
          <OutsideDoorCard />
        </ToastProvider>
      </QueryClientProvider>,
    )
    const select = (await screen.findByLabelText('Outside door for PCs on other networks')) as HTMLSelectElement
    expect(select.value).toBe('off')
    expect(screen.getByText(/forward a port to this server/)).toBeInTheDocument()
    fireEvent.change(select, { target: { value: 'on' } })
    await waitFor(() => expect(patches).toEqual([{ enabled: true }]))
  })
})