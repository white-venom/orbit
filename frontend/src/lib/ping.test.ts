import { describe, expect, it } from 'vitest'
import { TRACE_NOTE, DEFAULT_FORM, buildRequest, formError, formatMs, sparkPoints, statusLabel, toCsv, toText, typedAddresses, verdict, type PingReply, type PingSummary } from './ping'

const form = (p: Partial<typeof DEFAULT_FORM> = {}) => ({ ...DEFAULT_FORM, ips: ['192.168.1.5'], ...p })
const sum = (p: Partial<PingSummary> = {}): PingSummary => ({
  sent: 4, received: 4, loss_pct: 0, min_ms: 1, avg_ms: 2, max_ms: 3, jitter_ms: 1, last_error: null, ...p,
})

describe('ping form', () => {
  it('needs an address and keeps within the limits', () => {
    expect(formError(form({ ips: [] }))).toMatch(/at least one address/i)
    expect(formError(form({ ips: [], extra: '10.0.0.1, 10.0.0.2' }))).toBeNull()
    expect(formError(form())).toBeNull()
    expect(formError(form({ count: '0' }))).toMatch(/1 to 500/)
    expect(formError(form({ count: '501' }))).toMatch(/1 to 500/)
    expect(formError(form({ count: '0', nonStop: true }))).toBeNull()
    expect(formError(form({ interval: '0.1' }))).toMatch(/0.2 to 10/)
    expect(formError(form({ timeout: '11' }))).toMatch(/0.5 to 10/)
    expect(formError(form({ size: '20' }))).toMatch(/32 to 1472/)
    expect(formError(form({ size: '5000', kind: 'port' }))).toBeNull() // size only matters for ping
    expect(formError(form({ kind: 'port', port: '0' }))).toMatch(/1 to 65535/)
    expect(formError(form({ kind: 'port', port: '3389' }))).toBeNull()
    expect(formError(form({ ips: Array.from({ length: 11 }, (_, i) => `10.0.0.${i}`) }))).toMatch(/At most 10/)
  })
  it('trace takes one address, from the server', () => {
    expect(formError(form({ kind: 'trace', source: 'pc', extra: '10.0.0.9' }))).toMatch(/one address/)
    expect(formError(form({ kind: 'trace', source: 'pc' }))).toBeNull()
    expect(formError(form({ kind: 'trace', source: 'server' }))).toMatch(/runs from the PC/)
  })
  it('builds the request', () => {
    expect(buildRequest(form({ kind: 'port', port: '445', extra: ' 10.0.0.1 ', nonStop: true }))).toMatchObject({
      kind: 'port', port: 445, count: null, extra: '10.0.0.1', device_ips: ['192.168.1.5'], interval: 1, timeout: 2, size: 32,
    })
    expect(buildRequest(form({ count: '10' })).count).toBe(10)
    expect(typedAddresses('a, b;c  d')).toEqual(['a', 'b', 'c', 'd'])
  })
})

describe('plain words and numbers', () => {
  it('names each result', () => {
    expect(statusLabel({ status: 'ok', detail: null }, 'ping')).toBe('Answering')
    expect(statusLabel({ status: 'timeout', detail: null }, 'ping')).toBe('No answer')
    expect(statusLabel({ status: 'timeout', detail: null }, 'port')).toMatch(/Timed out/)
    expect(statusLabel({ status: 'open', detail: null }, 'port')).toBe('Port open')
    expect(statusLabel({ status: 'closed', detail: 'Refused' }, 'port')).toBe('Port closed')
    expect(statusLabel({ status: 'error', detail: 'Name not found' }, 'ping')).toBe('Name not found')
  })
  it('formats times', () => {
    expect(formatMs(null)).toBe('–')
    expect(formatMs(2.345)).toBe('2.3')
    expect(formatMs(48.6)).toBe('49')
  })
  it('gives a verdict', () => {
    expect(verdict(sum({ sent: 0, received: 0 }), 'ping').tone).toBe('idle')
    expect(verdict(sum(), 'ping').tone).toBe('ok')
    expect(verdict(sum({ received: 3, loss_pct: 25 }), 'ping')).toMatchObject({ tone: 'warn' })
    const none = verdict(sum({ received: 0, loss_pct: 100 }), 'ping')
    expect(none.tone).toBe('crit')
    expect(none.text).toMatch(/blocks ping/)
    expect(verdict(sum({ received: 0, loss_pct: 100 }), 'port').text).toMatch(/Port not reachable/)
  })
  it('draws a line that breaks at a lost try', () => {
    expect(sparkPoints([], 100, 20)).toEqual({ path: '', gaps: [] })
    const s = sparkPoints([10, null, 20], 100, 20)
    expect(s.path).toBe('M0.0 10.0 M100.0 1.0')
    expect(s.gaps).toEqual([50])
  })
  it('exports csv and text', () => {
    const r: PingReply[] = [
      { seq: 1, target: '10.0.0.1', at: 0, ms: 2.5, ttl: 128, status: 'ok', detail: null },
      { seq: 2, target: '10.0.0.1', at: 1, ms: null, ttl: null, status: 'error', detail: 'bad, "name"' },
    ]
    const csv = toCsv(r, 'ping').split('\r\n')
    expect(csv[0]).toBe('seq,seconds,address,ms,ttl,result')
    expect(csv[1]).toBe('1,0,10.0.0.1,2.5,128,Answering')
    expect(csv[2]).toBe('2,1,10.0.0.1,,,"bad, ""name"""')
    expect(toText(r, 'ping').split('\n')[0]).toBe('#1  10.0.0.1  2.5 ms  TTL 128  Answering')
  })
})

describe('trace route', () => {
  it('has a plain note about where it runs', () => {
    expect(TRACE_NOTE).toMatch(/runs from the PC/)
  })
})

