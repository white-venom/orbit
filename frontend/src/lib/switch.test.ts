import { describe, expect, it } from 'vitest'
import { formatErrorRate, portErrors, portState, portStatus, portSummary, speedLabel } from './switch'
import type { SwitchPort } from './types'

function port(over: Partial<SwitchPort> = {}): SwitchPort {
  return {
    index: 1,
    name: 'GE1',
    alias: '',
    admin_up: true,
    oper_up: true,
    speed_mbps: 1000,
    rx_bps: 1000,
    tx_bps: 500,
    errors_in: 0,
    errors_out: 0,
    macs: [],
    uplink: false,
    neighbor: null,
    connected_device: null,
    ...over,
  }
}

describe('switch port status', () => {
  it('maps admin/oper state', () => {
    expect(portState(port())).toBe('up')
    expect(portState(port({ oper_up: false }))).toBe('down')
    expect(portState(port({ admin_up: false, oper_up: false }))).toBe('disabled')
    expect(portState(port({ admin_up: false, oper_up: true }))).toBe('disabled')
  })

  it('always has a text label, with the speed when up', () => {
    expect(portStatus(port())).toEqual({ kind: 'ok', label: 'Up 1G' })
    expect(portStatus(port({ speed_mbps: 100 }))).toEqual({ kind: 'ok', label: 'Up 100M' })
    expect(portStatus(port({ speed_mbps: null }))).toEqual({ kind: 'ok', label: 'Up' })
    expect(portStatus(port({ oper_up: false, speed_mbps: null }))).toEqual({ kind: 'unknown', label: 'Down' })
    expect(portStatus(port({ admin_up: false }))).toEqual({ kind: 'unknown', label: 'Disabled' })
  })

  it('a down uplink is critical, a down access port is not', () => {
    expect(portStatus(port({ oper_up: false, uplink: true })).kind).toBe('crit')
    expect(portStatus(port({ oper_up: false, uplink: false })).kind).toBe('unknown')
  })

  it('formats speeds and errors', () => {
    expect(speedLabel(10)).toBe('10M')
    expect(speedLabel(1000)).toBe('1G')
    expect(speedLabel(2500)).toBe('2.5G')
    expect(speedLabel(10000)).toBe('10G')
    expect(speedLabel(0)).toBeNull()
    expect(speedLabel(null)).toBeNull()
    expect(portErrors(port({ errors_in: 1.5, errors_out: null }))).toBe(1.5)
    expect(formatErrorRate(0.35)).toBe('0.35/s')
    expect(formatErrorRate(3.46)).toBe('3.5/s')
    expect(formatErrorRate(12.4)).toBe('12/s')
  })

  it('counts ports', () => {
    const s = portSummary([
      port(),
      port({ index: 2, oper_up: false }),
      port({ index: 3, admin_up: false, oper_up: false }),
      port({ index: 4, errors_in: 2 }),
    ])
    expect(s).toEqual({ total: 4, up: 2, down: 1, disabled: 1, withErrors: 1 })
  })
})
