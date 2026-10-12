import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { ApiError, api } from './api'
import {
  CONFIRM_CHECK_MS,
  DOWN_CONFIRM_MS,
  HEALTH_POLL_MS,
  isConfirming,
  isProxyFailure,
  isUpdating,
  isUpdatingResponse,
  reportBackendFailure,
  reportBackendOk,
  reportUpdatingResponse,
  resetUpdating,
} from './updating'
import { startLive } from './live'
import { UpdatingOverlay } from '@/components/updating-overlay'

function json(status: number, body: unknown) {
  return new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })
}
const MAINTENANCE = { status: 'updating', detail: 'Orbit is being updated. Try again in a minute.' }
const healthy = () => json(200, { status: 'ok', version: '1.0' })

/** fetch: /api/health answers with `health()`, every other path with `other()`. */
function stubFetch(health: () => Response | Promise<Response>, other: () => Response | Promise<Response> = healthy) {
  const fn = vi.fn().mockImplementation(async (url: string) => (String(url).startsWith('/api/health') ? health() : other()))
  vi.stubGlobal('fetch', fn)
  return fn
}

async function advance(ms: number) {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms)
  })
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
  it('only the maintenance answer: 503 with {"status": "updating"}', () => {
    expect(isUpdatingResponse(503, MAINTENANCE)).toBe(true)
    // The backend's own 503 (MeshCentral unavailable, try again) is an answer: the server is up.
    expect(isUpdatingResponse(503, { detail: 'MeshCentral is not reachable', code: 'mesh_unavailable' })).toBe(false)
    expect(isUpdatingResponse(503, null)).toBe(false)
    for (const s of [200, 401, 403, 404, 422, 500, 502, 504]) expect(isUpdatingResponse(s, null)).toBe(false)
  })

  it('a bare 502/504 is a possible proxy failure; the backend\'s own 502/504 (with a code) is not', () => {
    expect(isProxyFailure(502, null)).toBe(true)
    expect(isProxyFailure(504, { detail: '<html>Gateway Timeout</html>' })).toBe(true)
    expect(isProxyFailure(504, { detail: 'The PC did not answer', code: 'pc_timeout' })).toBe(false)
    expect(isProxyFailure(502, { detail: 'Zabbix error', code: 'zabbix_error' })).toBe(false)
    expect(isProxyFailure(503, null)).toBe(false)
  })
})

describe('the updating state', () => {
  it('turns on at once for the maintenance answer', () => {
    reportUpdatingResponse()
    expect(isUpdating()).toBe(true)
  })

  it('a network failure only turns it on when /api/health keeps failing for 10 s', async () => {
    stubFetch(() => Promise.reject(new TypeError('Failed to fetch')))
    reportBackendFailure(new TypeError('Failed to fetch'))
    expect(isConfirming()).toBe(true)
    await advance(DOWN_CONFIRM_MS - CONFIRM_CHECK_MS)
    expect(isUpdating()).toBe(false)
    await advance(CONFIRM_CHECK_MS + 10)
    expect(isUpdating()).toBe(true)
  })

  it('stays off when /api/health answers again within the 10 s', async () => {
    let down = true
    stubFetch(() => (down ? Promise.reject(new TypeError('Failed to fetch')) : healthy()))
    reportBackendFailure()
    await advance(CONFIRM_CHECK_MS * 2)
    down = false
    await advance(CONFIRM_CHECK_MS)
    expect(isConfirming()).toBe(false)
    await advance(DOWN_CONFIRM_MS * 2)
    expect(isUpdating()).toBe(false)
  })

  it('stays off when a single failure is followed by a healthy /api/health', async () => {
    stubFetch(healthy)
    reportBackendFailure()
    await advance(0)
    expect(isConfirming()).toBe(false)
    await advance(DOWN_CONFIRM_MS * 2)
    expect(isUpdating()).toBe(false)
  })

  it('a success from any other request cancels the check', async () => {
    stubFetch(() => Promise.reject(new TypeError('Failed to fetch')))
    reportBackendFailure()
    await advance(CONFIRM_CHECK_MS)
    reportBackendOk()
    await advance(DOWN_CONFIRM_MS * 2)
    expect(isUpdating()).toBe(false)
  })

  it('turns on at once when /api/health gets the maintenance answer', async () => {
    stubFetch(() => json(503, MAINTENANCE))
    reportBackendFailure()
    await advance(0)
    expect(isUpdating()).toBe(true)
  })

  it('ignores aborted requests', async () => {
    const fetchMock = stubFetch(() => Promise.reject(new TypeError('Failed to fetch')))
    reportBackendFailure(new DOMException('The user aborted a request.', 'AbortError'))
    expect(isConfirming()).toBe(false)
    await advance(DOWN_CONFIRM_MS * 2)
    expect(isUpdating()).toBe(false)
    expect(fetchMock).not.toHaveBeenCalled()
  })

  it('does not count while this computer is offline (a laptop waking up)', async () => {
    stubFetch(() => Promise.reject(new TypeError('Failed to fetch')))
    const onLine = vi.spyOn(navigator, 'onLine', 'get').mockReturnValue(false)
    reportBackendFailure()
    await advance(DOWN_CONFIRM_MS * 3)
    expect(isUpdating()).toBe(false)
    onLine.mockReturnValue(true) // back online, the server still unreachable: 10 s more
    await advance(DOWN_CONFIRM_MS - CONFIRM_CHECK_MS)
    expect(isUpdating()).toBe(false)
    await advance(CONFIRM_CHECK_MS * 2)
    expect(isUpdating()).toBe(true)
    onLine.mockRestore()
  })
})

describe('the API wrapper', () => {
  it('leaves 401/403/404/422/500 and the backend\'s own 502/503/504 alone', async () => {
    const answers: [number, unknown][] = [
      [401, { detail: 'x' }],
      [403, { detail: 'x' }],
      [404, { detail: 'x' }],
      [422, { detail: 'x' }],
      [500, { detail: 'x', code: 'server_error' }],
      [503, { detail: 'MeshCentral is not reachable', code: 'mesh_unavailable' }],
      [504, { detail: 'The PC did not answer in time', code: 'pc_timeout' }],
      [502, { detail: 'Could not add the switch to Zabbix', code: 'zabbix_error' }],
      [502, { detail: 'Invalid node id', code: 'mesh_error' }],
    ]
    for (const [status, body] of answers) {
      const fetchMock = stubFetch(healthy, () => json(status, body))
      // The page still gets the backend's own message.
      await expect(api.me()).rejects.toMatchObject({ status, message: (body as { detail: string }).detail })
      expect(fetchMock).toHaveBeenCalledTimes(1) // no health check started
    }
    await advance(DOWN_CONFIRM_MS * 2)
    expect(isUpdating()).toBe(false)
  })

  it('shows the overlay at once for the maintenance answer', async () => {
    stubFetch(healthy, () => json(503, MAINTENANCE))
    await expect(api.me()).rejects.toBeInstanceOf(ApiError)
    expect(isUpdating()).toBe(true)
  })

  it('a single bare 502 or 504 from a proxy only starts a health check', async () => {
    for (const status of [502, 504]) {
      resetUpdating()
      stubFetch(healthy, () => new Response('<html>Bad Gateway</html>', { status }))
      await expect(api.me()).rejects.toMatchObject({ status })
      await advance(0)
      expect(isConfirming()).toBe(false) // health answered: done
      await advance(DOWN_CONFIRM_MS * 2)
      expect(isUpdating()).toBe(false)
    }
  })

  it('a network failure (fetch throws) is still thrown, and shows nothing while /api/health answers', async () => {
    stubFetch(healthy, () => Promise.reject(new TypeError('Failed to fetch')))
    await expect(api.me()).rejects.toThrow('Failed to fetch')
    await advance(DOWN_CONFIRM_MS * 2)
    expect(isUpdating()).toBe(false)
  })

  it('an aborted request is thrown and ignored', async () => {
    const fetchMock = stubFetch(healthy, () => Promise.reject(new DOMException('aborted', 'AbortError')))
    await expect(api.me()).rejects.toMatchObject({ name: 'AbortError' })
    await advance(DOWN_CONFIRM_MS * 2)
    expect(isUpdating()).toBe(false)
    expect(fetchMock).toHaveBeenCalledTimes(1) // no health check
  })
})

describe('the live stream', () => {
  it('a dropped stream never shows the overlay', async () => {
    const fetchMock = stubFetch(() => Promise.reject(new TypeError('Failed to fetch')))
    const made: { onerror: (() => void) | null; close: () => void }[] = []
    class FakeES {
      onopen: (() => void) | null = null
      onmessage: ((ev: MessageEvent) => void) | null = null
      onerror: (() => void) | null = null
      close = vi.fn()
      constructor() {
        made.push(this)
      }
    }
    const stop = startLive(new QueryClient(), { EventSourceImpl: FakeES as unknown as new (url: string) => EventSource })
    for (let i = 0; i < 5; i++) {
      made[made.length - 1].onerror?.()
      await advance(60_000)
    }
    stop()
    expect(made.length).toBeGreaterThan(1) // it reconnected on its own
    expect(isConfirming()).toBe(false)
    expect(isUpdating()).toBe(false)
    expect(fetchMock).not.toHaveBeenCalled()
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
      reportUpdatingResponse()
    })
    expect(screen.getByText('Orbit is being updated')).toBeInTheDocument()
    expect(screen.getByText('This takes a minute or two. This page comes back by itself.')).toBeInTheDocument()

    fetchMock.mockImplementation(async () => json(503, MAINTENANCE))
    await advance(HEALTH_POLL_MS)
    expect(screen.getByText('Orbit is being updated')).toBeInTheDocument()

    fetchMock.mockImplementation(async () => health('1.0'))
    await advance(HEALTH_POLL_MS)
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
      reportUpdatingResponse()
    })
    fetchMock.mockImplementation(async () => health('2.0'))
    await advance(HEALTH_POLL_MS)
    expect(reload).toHaveBeenCalledTimes(1)
    expect(spy).not.toHaveBeenCalled()
  })
})
