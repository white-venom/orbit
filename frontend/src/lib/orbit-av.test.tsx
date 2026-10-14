import { describe, expect, it } from 'vitest'
import { render, screen } from '@testing-library/react'
import { KeyValue } from '@/components/ui/feedback'
import { orbitAvRows } from '@/components/orbit-av-rows'
import { ORBIT_AV_GUIDE, exclusionView, latestDetectionText, needsManualAllow, otherAvText } from './orbit-av'
import type { DeviceDetail, OrbitAv } from './types'

const av = (over: Partial<OrbitAv> = {}, ex: Partial<OrbitAv['exclusion']> = {}): OrbitAv => ({
  exclusion: { state: 'yes', reason: null, paths: ['C:\\Program Files\\Orbit'], missing: [], choice: 'on', set_at: null, ...ex },
  defender: { present: true, mode: 'Normal', real_time: true, tamper_protected: false },
  other_av: [],
  detections: [],
  exclusion_changes: [],
  events: 'ok',
  collected_at: '2026-10-13T08:00:00Z',
  ...over,
})

const device = (orbit_av: OrbitAv | null | undefined, over: Partial<DeviceDetail> = {}): DeviceDetail =>
  ({
    id: 1,
    hostname: 'HO-R1-PC05',
    type: 'pc',
    state: 'approved',
    online: 'online',
    discovered_by: 'agent',
    agent_version: '0.3.2',
    hardware: { manufacturer: null, model: null, cpu: null, cpu_cores: null, ram_gb: null, disks: [], bios_serial: null },
    security: { antivirus: null, windows_update: null, bitlocker: null, firewall: null, orbit_av },
    ...over,
  }) as DeviceDetail

describe('Orbit allowed in Windows Security', () => {
  it('says yes / no / blocked by policy / off / not in use / unknown, with the reason in words', () => {
    expect(exclusionView(av()).status).toEqual({ kind: 'ok', label: 'Yes' })
    expect(exclusionView(av({}, { state: 'no', reason: 'not_tried' })).note).toMatch(/installed before this check/)
    expect(exclusionView(av({}, { state: 'no', reason: 'removed' })).note).toMatch(/removed on the PC/)
    const blocked = exclusionView(av({}, { state: 'blocked', reason: 'policy' }))
    expect(blocked.status).toEqual({ kind: 'crit', label: 'Blocked by policy' })
    expect(blocked.note).toMatch(/Group Policy/)
    const tp = exclusionView(av({}, { state: 'blocked', reason: 'tamper_protection' }))
    expect(tp.note).toMatch(/Tamper Protection/)
    // "by policy" only for the policy; Tamper Protection or access denied is just "Blocked".
    expect(tp.status).toEqual({ kind: 'crit', label: 'Blocked' })
    const unsafe = exclusionView(av({}, { state: 'unsafe', reason: 'users_can_write', unsafe: ['C:\\ProgramData\\Orbit\\cache'] }))
    expect(unsafe.status).toEqual({ kind: 'crit', label: 'Unsafe folder' })
    expect(unsafe.note).toMatch(/C:\\ProgramData\\Orbit\\cache.*takes it off/)
    expect(exclusionView(av({}, { state: 'no', reason: 'removed' })).note).toMatch(/next Orbit update adds it again/)
    expect(exclusionView(av({}, { state: 'blocked', reason: 'something new' })).note).toMatch(/did not keep the change/)
    expect(exclusionView(av({}, { state: 'off', reason: 'skipped' })).status.label).toBe('Off')
    expect(exclusionView(av({}, { state: 'no_defender' })).status.label).toBe('Not in use')
    expect(exclusionView(av({}, { state: 'unknown', reason: 'hidden' })).note).toMatch(/hides/)
  })

  it('lists other antivirus programs, turned-on ones first, and says when a person must allow PC Helper', () => {
    const two = av({
      other_av: [
        { name: 'K7 Total Security', enabled: false, up_to_date: true },
        { name: 'Quick Heal Total Security', enabled: true, up_to_date: true },
      ],
    })
    expect(otherAvText(two)).toBe('Quick Heal Total Security, K7 Total Security (off)')
    expect(needsManualAllow(two)).toBe(true)
    expect(otherAvText(av())).toBeNull()
    expect(needsManualAllow(av())).toBe(false)
    expect(needsManualAllow(av({}, { state: 'blocked', reason: 'policy' }))).toBe(true)
  })

  it('shows the newest antivirus action on an Orbit file', () => {
    const hit = av({
      detections: [
        { at: '2026-10-12T05:00:00Z', event_id: 1117, threat: 'Trojan:Win32/Wacatac.B!ml', action: 'Quarantine', path: 'C:\\Program Files\\Orbit\\tray\\Orbit.exe' },
        { at: '2026-10-11T05:00:00Z', event_id: 1116, threat: 'Trojan:Win32/Wacatac.B!ml', action: 'Detected', path: null },
      ],
    })
    expect(latestDetectionText(hit)).toBe('Quarantine: Trojan:Win32/Wacatac.B!ml')
    expect(latestDetectionText(av())).toBeNull()
  })
})

describe('device page rows', () => {
  it('draws the status, the other antivirus with the guide, and the last action', () => {
    const d = device(
      av(
        {
          other_av: [{ name: 'Quick Heal Total Security', enabled: true, up_to_date: true }],
          detections: [
            { at: '2026-10-12T05:00:00Z', event_id: 1117, threat: 'Trojan:Win32/Wacatac.B!ml', action: 'Quarantine', path: 'C:\\Program Files\\Orbit\\tray\\Orbit.exe' },
          ],
        },
        { state: 'no_defender' },
      ),
    )
    render(<KeyValue items={orbitAvRows(d)} />)
    expect(screen.getByText('Orbit allowed in Windows Security')).toBeTruthy()
    expect(screen.getByText('Not in use')).toBeTruthy()
    expect(screen.getByText('Quick Heal Total Security')).toBeTruthy()
    expect(screen.getByText(new RegExp(ORBIT_AV_GUIDE.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')))).toBeTruthy()
    expect(screen.getByText('Quarantine: Trojan:Win32/Wacatac.B!ml')).toBeTruthy()
    expect(screen.getByText('1 in 30 days')).toBeTruthy()
    expect(screen.getByText('C:\\Program Files\\Orbit\\tray\\Orbit.exe')).toBeTruthy()
  })

  it('says why when the agent has not reported it, and shows nothing for devices without the PC agent', () => {
    expect(orbitAvRows(device(undefined))).toHaveLength(1)
    render(<KeyValue items={orbitAvRows(device(null))} />)
    expect(screen.getByText(/Not reported yet/)).toBeTruthy()
    expect(orbitAvRows(device(av(), { type: 'switch' } as Partial<DeviceDetail>))).toHaveLength(0)
  })

  it('a blocked exclusion without another antivirus points to the guide', () => {
    const rows = orbitAvRows(device(av({}, { state: 'blocked', reason: 'tamper_protection' })))
    expect(rows.map((r) => r[0])).toEqual(['Orbit allowed in Windows Security', 'How to fix'])
  })
})
