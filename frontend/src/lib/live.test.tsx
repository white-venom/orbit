import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, render, screen } from '@testing-library/react'
import { QueryClient } from '@tanstack/react-query'
import { TooltipProvider } from '@/components/ui/tooltip'
import { LiveDot } from '@/components/layout/app-shell'
import {
  FLUSH_MS,
  RETRY_MIN_MS,
  getLiveStatus,
  keysFor,
  parseLiveMessage,
  resetLiveStatus,
  startLive,
} from './live'

class FakeSource {
  static all: FakeSource[] = []
  url: string
  closed = false
  onopen: (() => void) | null = null
  onmessage: ((ev: MessageEvent) => void) | null = null
  onerror: (() => void) | null = null
  constructor(url: string) {
    this.url = url
    FakeSource.all.push(this)
  }
  close() {
    this.closed = true
  }
  open() {
    this.onopen?.()
  }
  send(data: unknown, id = '') {
    this.onmessage?.({ data: JSON.stringify(data), lastEventId: id } as MessageEvent)
  }
  fail() {
    this.onerror?.()
  }
}
const ES = FakeSource as unknown as new (url: string) => EventSource
const last = () => FakeSource.all[FakeSource.all.length - 1]

beforeEach(() => {
  vi.useFakeTimers()
  FakeSource.all = []
  resetLiveStatus()
})
afterEach(() => {
  cleanup()
  vi.useRealTimers()
  resetLiveStatus()
})

describe('messages', () => {
  it('accepts only known shapes', () => {
    expect(parseLiveMessage('{"t":"device","id":538,"what":["events",3]}')).toEqual({ t: 'device', id: 538, what: ['events'] })
    expect(parseLiveMessage('{"t":"alerts"}')).toEqual({ t: 'alerts' })
    expect(parseLiveMessage('{"t":"device","id":"538","what":[]}')).toBeNull()
    expect(parseLiveMessage('{"t":"rm -rf"}')).toBeNull()
    expect(parseLiveMessage('not json')).toBeNull()
    expect(parseLiveMessage('null')).toBeNull()
  })

  it('maps each message to the query keys the pages use', () => {
    expect(keysFor({ t: 'resync' })).toBe('all')
    expect(keysFor({ t: 'hello' })).toEqual([])
    expect(keysFor({ t: 'alerts' })).toEqual([['alerts'], ['alerts-summary']])
    expect(keysFor({ t: 'placement' })).toEqual([['placement']])
    const usb = keysFor({ t: 'device', id: 7, what: ['events'] })
    expect(usb).toEqual([['device', 7], ['device-events', 7]])
    const status = keysFor({ t: 'device', id: 7, what: ['status'] }) as unknown[]
    expect(status).toEqual(expect.arrayContaining([['device', 7], ['devices'], ['overview'], ['tree'], ['pending']]))
    const sessions = keysFor({ t: 'device', id: 9, what: ['sessions'] }) as unknown[]
    expect(sessions).toEqual(expect.arrayContaining([['rdp-sessions'], ['rdp-servers']]))
    expect(keysFor({ t: 'device', id: 9, what: ['logons'] })).toEqual([['device', 9], ['logons']])
  })
})

describe('the stream', () => {
  it('invalidates the matching queries together, once per key', () => {
    const qc = new QueryClient()
    const inv = vi.spyOn(qc, 'invalidateQueries').mockResolvedValue()
    const stop = startLive(qc, { EventSourceImpl: ES })
    expect(last().url).toBe('/api/live/stream')
    expect(getLiveStatus()).toBe('connecting')
    last().open()
    expect(getLiveStatus()).toBe('live')
    last().send({ t: 'hello' }, '4')
    last().send({ t: 'device', id: 7, what: ['events'] }, '5')
    last().send({ t: 'device', id: 7, what: ['events'] }, '6')
    expect(inv).not.toHaveBeenCalled()
    vi.advanceTimersByTime(FLUSH_MS)
    const keys = inv.mock.calls.map((c) => JSON.stringify(c[0]?.queryKey))
    expect(keys.sort()).toEqual(['["device",7]', '["device-events",7]'])
    stop()
    expect(last().closed).toBe(true)
    expect(getLiveStatus()).toBe('polling')
  })

  it('refetches everything on a resync', () => {
    const qc = new QueryClient()
    const inv = vi.spyOn(qc, 'invalidateQueries').mockResolvedValue()
    const stop = startLive(qc, { EventSourceImpl: ES })
    last().send({ t: 'alerts' })
    last().send({ t: 'resync' })
    vi.advanceTimersByTime(FLUSH_MS)
    expect(inv).toHaveBeenCalledTimes(1)
    expect(inv).toHaveBeenCalledWith()
    stop()
  })

  it('falls back to polling and reconnects with a growing wait and the last id', () => {
    const qc = new QueryClient()
    vi.spyOn(qc, 'invalidateQueries').mockResolvedValue()
    const stop = startLive(qc, { EventSourceImpl: ES })
    last().open()
    last().send({ t: 'hello' }, '41')
    last().fail()
    expect(FakeSource.all[0].closed).toBe(true)
    expect(getLiveStatus()).toBe('polling')
    vi.advanceTimersByTime(RETRY_MIN_MS - 1)
    expect(FakeSource.all).toHaveLength(1)
    vi.advanceTimersByTime(1)
    expect(FakeSource.all).toHaveLength(2)
    expect(last().url).toBe('/api/live/stream?last=41')
    last().fail() // e.g. 401 or 429: no message, so the wait doubles
    vi.advanceTimersByTime(RETRY_MIN_MS * 2 - 1)
    expect(FakeSource.all).toHaveLength(2)
    vi.advanceTimersByTime(1)
    expect(FakeSource.all).toHaveLength(3)
    stop()
    vi.advanceTimersByTime(120_000)
    expect(FakeSource.all).toHaveLength(3) // stopped: no more tries
  })

  it('stays on polling without EventSource or in an automated browser', () => {
    const qc = new QueryClient()
    const stop = startLive(qc) // jsdom has no EventSource
    expect(getLiveStatus()).toBe('polling')
    stop()
  })
})

describe('the header dot', () => {
  it('is grey while polling and green while live', () => {
    render(
      <TooltipProvider>
        <LiveDot />
      </TooltipProvider>,
    )
    expect(screen.getByRole('status', { name: /not live/i })).toBeInTheDocument()
    const qc = new QueryClient()
    let stop = () => {}
    act(() => {
      stop = startLive(qc, { EventSourceImpl: ES })
      last().open()
    })
    expect(screen.getByRole('status', { name: /^live/i })).toBeInTheDocument()
    act(() => stop())
  })
})
