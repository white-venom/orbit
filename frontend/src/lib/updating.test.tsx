import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { ApiError, api } from './api'
import {
  HEALTH_POLL_MS,
  UPDATING_GRACE_MS,
  isUpdating,
  isUpdatingResponse,
  reportBackendFailure,
  reportBackendOk,
  resetUpdating,
} from './updating'
import { UpdatingOverlay } from '@/components/updating-overlay'

function json(status: number, body: unknown) {
  return new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })
}

beforeEach(() => {
  vi.useFakeTimers()
  resetUpdating()
})
afterEach(() => {
  cleanup()
  vi.useRealTimers()
  vi.unstubAllGlobals()
  resetUpdating()
})

describe('what counts as "being updated"', () => {
  it('is 502, 503 and 504 only', () => {
    expect(isUpdatingResponse(502, null)).toBe(true)
    expect(isUpdatingResponse(503, { status: 'updating' })).toBe(true)
    expect(isUpdatingResponse(504, null)).toBe(true)
    for (const s of [200, 401, 403, 404, 422, 500]) expect(isUpdatingResponse(s, null)).toBe(false)
  })
})

describe('the updating state', () => {
  it('does not flash for one failed request that is followed by a success', () => {
    reportBackendFailure()
    vi.advanceTimersByTime(UPDATING_GRACE_MS - 100)
    reportBackendOk()
    vi.advanceTimersByTime(UPDATING_GRACE_MS * 2)
    expect(isUpdating()).toBe(false)
  })

  it('turns on after one failure that persists about 2 s', () => {
    reportBackendFailure()
    expect(isUpdating()).toBe(false)
    vi.advanceTimersByTime(UPDATING_GRACE_MS + 10)
    expect(isUpdating()).toBe(true)
  })

  it('turns on at once after 2 failures in a row', () => {
    reportBackendFailure()
    reportBackendFailure()
    expect(isUpdating()).toBe(true)
  })
})

describe('the API wrapper', () => {
  it('reports 502/503/504 and network failures, and leaves 401/403/404/422 alone', async () => {
    for (const status of [401, 403, 404, 422]) {
      vi.stubGlobal('fetch', vi.fn().mockImplementation(async () => json(status, { detail: 'x' })))
      await expect(api.me()).rejects.toMatchObject({ status })
    }
    vi.advanceTimersByTime(UPDATING_GRACE_MS * 2)
    expect(isUpdating()).toBe(false)

    vi.stubGlobal('fetch', vi.fn().mockImplementation(async () => json(503, { status: 'updating', detail: 'Orbit is being updated. Try again in a minute.' })))
    await expect(api.me()).rejects.toBeInstanceOf(ApiError)
    await expect(api.me()).rejects.toMatchObject({ status: 503 })
    expect(isUpdating()).toBe(true)
  })

  it('reports a network failure (fetch throws) and still throws it', async () => {
    vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new TypeError('Failed to fetch')))
    await expect(api.me()).rejects.toThrow('Failed to fetch')
    vi.advanceTimersByTime(UPDATING_GRACE_MS + 10)
    expect(isUpdating()).toBe(true)
  })
})

describe('UpdatingOverlay', () => {
  function mount() {
    const qc = new QueryClient()
    const spy = vi.spyOn(qc, 'invalidateQueries')
    render(
      <QueryClientProvider client={qc}>
        <UpdatingOverlay />
      </QueryClientProvider>,
    )
    return spy
  }
  const health = (version: string) => json(200, { status: 'ok', version })

  it('shows the card, then hides and refetches when the same version answers', async () => {
    const fetchMock = vi.fn().mockImplementation(async () => health('1.0'))
    vi.stubGlobal('fetch', fetchMock)
    const spy = mount()
    await act(async () => {}) // baseline health check
    expect(screen.queryByText('Orbit is being updated')).toBeNull()

    act(() => {
      reportBackendFailure()
      reportBackendFailure()
    })
    expect(screen.getByText('Orbit is being updated')).toBeInTheDocument()
    expect(screen.getByText('This takes a minute or two. This page comes back by itself.')).toBeInTheDocument()

    fetchMock.mockImplementation(async () => json(503, { status: 'updating' }))
    await act(async () => {
      await vi.advanceTimersByTimeAsync(HEALTH_POLL_MS)
    })
    expect(screen.getByText('Orbit is being updated')).toBeInTheDocument()

    fetchMock.mockImplementation(async () => health('1.0'))
    await act(async () => {
      await vi.advanceTimersByTimeAsync(HEALTH_POLL_MS)
    })
    expect(screen.queryByText('Orbit is being updated')).toBeNull()
    expect(spy).toHaveBeenCalled()
  })

  it('reloads the page instead when the version changed', async () => {
    const fetchMock = vi.fn().mockImplementation(async () => health('1.0'))
    vi.stubGlobal('fetch', fetchMock)
    const reload = vi.fn()
    vi.stubGlobal('location', { ...window.location, reload })
    const spy = mount()
    await act(async () => {})
    act(() => {
      reportBackendFailure()
      reportBackendFailure()
    })
    fetchMock.mockImplementation(async () => health('2.0'))
    await act(async () => {
      await vi.advanceTimersByTimeAsync(HEALTH_POLL_MS)
    })
    expect(reload).toHaveBeenCalledTimes(1)
    expect(spy).not.toHaveBeenCalled()
  })
})
