import { describe, expect, it } from 'vitest'
import {
  historyLabel,
  parseRangeInput,
  PLACEMENT_CHIPS,
  placementView,
  rangeText,
  roomKindLabel,
  roomKindPhrase,
  setupHints,
  splitEvidence,
  type PlacementEvidence,
} from './placement'

describe('PC placement', () => {
  it('names each status, and a snoozed PC says so', () => {
    expect(placementView('ok')).toEqual({ kind: 'ok', label: 'In place' })
    expect(placementView('possible_move').label).toBe('Possibly moved')
    expect(placementView('moved')).toEqual({ kind: 'crit', label: 'Wrong room' })
    expect(placementView('role_misuse').label).toBe('Wrong role')
    expect(placementView('unknown').label).toBe('Not checked')
    expect(placementView('moved', true)).toEqual({ kind: 'info', label: 'Allowed for a while' })
    expect(PLACEMENT_CHIPS.map((c) => c.label)).toEqual(['In place', 'Possibly moved', 'Wrong room', 'Wrong role', 'Allowed for a while'])
  })

  it('reads the range the admin typed', () => {
    expect(parseRangeInput('192.168.5.10-192.168.5.40')).toEqual({ start_ip: '192.168.5.10', end_ip: '192.168.5.40' })
    expect(parseRangeInput(' 192.168.5.10 to 192.168.5.40 ')).toEqual({ start_ip: '192.168.5.10', end_ip: '192.168.5.40' })
    expect(parseRangeInput('192.168.5.10 – 192.168.5.40')).toEqual({ start_ip: '192.168.5.10', end_ip: '192.168.5.40' })
    expect(parseRangeInput('192.168.5.0/26')).toEqual({ start_ip: '192.168.5.0/26', end_ip: null })
    expect(parseRangeInput('192.168.5.7')).toEqual({ start_ip: '192.168.5.7', end_ip: null })
    expect(parseRangeInput('')).toHaveProperty('error')
    expect(parseRangeInput('192.168.5.300')).toHaveProperty('error')
    expect(parseRangeInput('10.0.0.0/8')).toHaveProperty('error')
    expect(parseRangeInput('a-b-c')).toHaveProperty('error')
  })

  it('shows a range in one short line', () => {
    expect(rangeText({ start_ip: '192.168.5.10', end_ip: '192.168.5.40', size: 31 })).toBe('192.168.5.10 – 192.168.5.40 (31)')
    expect(rangeText({ start_ip: '192.168.5.7', end_ip: '192.168.5.7', size: 1 })).toBe('192.168.5.7')
  })

  it('lists what says "moved" first, strongest first', () => {
    const e = (signal: string, weight: number, against: boolean): PlacementEvidence => ({
      signal,
      weight,
      against,
      room_id: null,
      room: null,
      text: signal,
    })
    const { against, support } = splitEvidence([e('neighbours', 15, true), e('range', 60, true), e('monitor_same', 15, false)])
    expect(against.map((x) => x.signal)).toEqual(['range', 'neighbours'])
    expect(support.map((x) => x.signal)).toEqual(['monitor_same'])
  })

  it('says what is still to set up', () => {
    expect(setupHints({ rooms_with_ranges: 0, trading_rooms: 0, server_rooms: 0 })).toHaveLength(2)
    expect(setupHints({ rooms_with_ranges: 3, trading_rooms: 1, server_rooms: 0 })).toEqual([])
    expect(roomKindLabel('server')).toBe('Server room')
    expect(roomKindLabel(undefined)).toBe('Office')
    expect(roomKindPhrase('server')).toBe('Server room')
    expect(roomKindPhrase('trading')).toBe('Trading room')
    expect(historyLabel('detected')).toBe('Seen in another room')
    expect(historyLabel('keep_in_room')).toBe('Kept in this room by hand')
    expect(historyLabel('something_new')).toBe('something_new')
  })
})
