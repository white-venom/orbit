import { describe, expect, it } from 'vitest'
import { PURPOSES, purposeLabel, purposeNudge, purposeStatus } from './networks'
import { AGENT_DEVICE_TYPES, approveTypeDefault, deviceTypeLabel, internetView, missingReason } from './status'
import { hasUsersView } from './users'

describe('network purpose', () => {
  it('labels every purpose and marks trading as info, unknown as a warning', () => {
    expect(PURPOSES.map((p) => purposeLabel[p])).toEqual([
      'Trading LAN',
      'Internet access',
      'Office LAN',
      'Branch LAN',
      'Management',
      'Not set',
    ])
    expect(purposeStatus('trading').kind).toBe('info')
    expect(purposeStatus('unknown').kind).toBe('warn')
    expect(purposeStatus('office').kind).toBe('unknown')
  })

  it('nudges unknown networks and office networks full of LAN-only devices', () => {
    expect(purposeNudge({ purpose: 'unknown', devices_online: 3, devices_lan_only: 0 })).toMatch(/Set the purpose/)
    expect(purposeNudge({ purpose: 'office', devices_online: 10, devices_lan_only: 6 })).toMatch(/6 of 10 online devices report LAN only/)
    expect(purposeNudge({ purpose: 'office', devices_online: 10, devices_lan_only: 1 })).toBeNull()
    expect(purposeNudge({ purpose: 'trading', devices_online: 10, devices_lan_only: 10 })).toBeNull()
  })
})

describe('LAN only on the trading LAN', () => {
  it('is neutral when internet is not expected, a warning otherwise', () => {
    expect(internetView({ internet: 'lan_only', internet_expected: false })).toEqual({ kind: 'info', label: 'LAN only (expected)' })
    expect(internetView({ internet: 'lan_only', internet_expected: true }).kind).toBe('warn')
    expect(internetView({ internet: 'lan_only' }).kind).toBe('warn') // older API: no flag = expected
    expect(internetView({ internet: 'internet_ok', internet_expected: false }).label).toBe('Internet OK')
  })
})

describe('shared PC type', () => {
  it('has a label, counts as an agent device with users, and is offered on approval', () => {
    expect(deviceTypeLabel.shared_pc).toBe('Shared PC')
    expect(hasUsersView({ type: 'shared_pc', discovered_by: 'agent' })).toBe(true)
    expect(missingReason({ type: 'shared_pc', discovered_by: 'agent', online: 'online' })).toBe('Not reported yet')
    expect(AGENT_DEVICE_TYPES).toContain('shared_pc')
  })

  it('pre-selects the guess on the Pending page', () => {
    expect(approveTypeDefault({ type: 'server', type_guess: 'shared_pc' })).toBe('shared_pc')
    expect(approveTypeDefault({ type: 'pc', type_guess: null })).toBe('pc')
    expect(approveTypeDefault({ type: 'rdp_client' })).toBe('rdp_client')
  })
})
