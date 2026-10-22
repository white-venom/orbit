// Request 142: the Orbit Doctor card's badge and labels, and who sees "Repair PC Helper".
import { describe, expect, it } from 'vitest'
import { canRepairHelper } from './helper-repair'
import { doctorCheckLabel, doctorStatus } from './orbit-doctor'
import type { DeviceDetail, OrbitDoctor } from './types'

const doc = (over: Partial<OrbitDoctor> = {}): OrbitDoctor => ({
  doctor: true,
  version: '0.7.3',
  last_run_at: '2026-10-22T09:00:00Z',
  last_result: 'ok',
  checks: {},
  backoff: [],
  repairs: [],
  reported: [],
  remote_stuck: false,
  checked_at: null,
  error: null,
  ...over,
})

describe('Orbit Doctor', () => {
  it('sums up the last run', () => {
    expect(doctorStatus(doc({ doctor: false })).label).toBe('Not run yet')
    expect(doctorStatus(doc()).kind).toBe('ok')
    expect(doctorStatus(doc({ last_result: 'repaired' })).label).toBe('Repaired something')
    expect(doctorStatus(doc({ backoff: [{ check: 'hosts', fails: 2, next_at: null, detail: null }] })).label).toBe('Retrying')
    expect(doctorStatus(doc({ backoff: [{ check: 'hosts', fails: 4, next_at: null, detail: null }] })).kind).toBe('crit')
    expect(doctorCheckLabel('monitor')).toBe('Monitoring service')
    expect(doctorCheckLabel('new_check')).toBe('new_check')
  })

  it('offers Repair PC Helper only for approved Windows PCs with remote control and both rights', () => {
    const d = {
      state: 'approved',
      view_only: false,
      os: { name: 'Windows 11 Pro', version: null, build: null, install_date: null, last_boot_at: null },
      remote: { mesh_node_id: 'node//x', rdp_address: null },
    } as unknown as DeviceDetail
    const all = () => true
    expect(canRepairHelper(d, all)).toBe(true)
    expect(canRepairHelper(d, (p) => p !== 'devices.manage')).toBe(false)
    expect(canRepairHelper({ ...d, remote: { mesh_node_id: null, rdp_address: null } }, all)).toBe(false)
    expect(canRepairHelper({ ...d, state: 'pending' } as DeviceDetail, all)).toBe(false)
  })
})
