import { describe, expect, it } from 'vitest'
import {
  agentStateStatus,
  allTargetLabel,
  canRollBackTo,
  latestFor,
  pickableDevices,
  compareVersions,
  formatSize,
  canPauseRollout,
  rolloutStatus,
  STATE_ORDER,
  targetSummary,
  type AgentVersion,
} from './agent-updates'
import { auditActionLabel, auditTargetLabel } from './audit'

const version = (v: string, rollback: boolean): AgentVersion => ({
  id: 1,
  version: v,
  built_at: null,
  published_at: '2026-09-25T00:00:00Z',
  published_by: 'op',
  notes: '',
  file_count: 20,
  package_size: 120_000,
  package_sha256: 'a'.repeat(64),
  key_id: 'k',
  min_installer_version: '0.2.0',
  source_commit: null,
  demo: false,
  files_present: true,
  rollback_available: rollback,
  rollback_expires_at: rollback ? '2026-10-01T00:00:00Z' : null,
  devices_on: 0,
})

describe('agent updates helpers', () => {
  it('orders versions numerically, not as text', () => {
    expect(compareVersions('0.10.0', '0.9.9')).toBe(1)
    expect(compareVersions('1.0.0', '1.0.0')).toBe(0)
    expect(compareVersions('0.2.0', '0.2.1')).toBe(-1)
  })

  it('summarises rollout targets in plain words', () => {
    expect(targetSummary({ target: 'all', target_labels: ['All devices'], percent: 100 })).toBe('All devices')
    expect(targetSummary({ target: 'all', target_labels: ['All devices'], percent: 25 })).toBe('All devices · 25%')
    expect(targetSummary({ target: 'devices', target_labels: ['HO-R1-PC01'], percent: 100 })).toBe('HO-R1-PC01')
    expect(targetSummary({ target: 'devices', target_labels: ['A', 'B', 'C'], percent: 100 })).toBe('3 devices')
    expect(targetSummary({ target: 'branches', target_labels: ['Branch 1'], percent: 50 })).toBe('Branch 1 · 50%')
    expect(targetSummary({ target: 'rooms', target_labels: ['HO / R1', 'HO / R2'], percent: 100 })).toBe('2 rooms')
  })

  it('shows paused, active and finished rollouts (older backends without a state)', () => {
    expect(rolloutStatus({ paused: true, devices_governed: 3, devices_updated: 3 }).label).toBe('Paused')
    expect(rolloutStatus({ paused: false, devices_governed: 3, devices_updated: 3 })).toMatchObject({ kind: 'ok', label: 'Finished' })
    expect(rolloutStatus({ paused: false, devices_governed: 3, devices_updated: 1 }).label).toBe('Active')
    expect(rolloutStatus({ paused: false, devices_governed: 0, devices_updated: 0 }).label).toBe('Active')
  })

  it("uses the server's state: superseded and finished rollouts have nothing to pause (QA B3)", () => {
    const base = { paused: false, devices_governed: 0, devices_updated: 0 }
    expect(rolloutStatus({ ...base, state: 'superseded' })).toMatchObject({ kind: 'unknown', label: 'Superseded' })
    expect(canPauseRollout({ ...base, state: 'superseded' })).toBe(false)
    expect(canPauseRollout({ ...base, devices_governed: 2, devices_updated: 2, state: 'finished' })).toBe(false)
    expect(canPauseRollout({ ...base, devices_governed: 2, state: 'active' })).toBe(true)
    expect(canPauseRollout({ ...base, paused: true, state: 'paused' })).toBe(true)
    // Older backend, everything updated: finished, no Pause either.
    expect(canPauseRollout({ ...base, devices_governed: 1, devices_updated: 1 })).toBe(false)
  })

  it('allows a rollback only to an older version with a signed authorization', () => {
    expect(canRollBackTo(version('0.1.0', true), '0.2.0')).toBe(true)
    expect(canRollBackTo(version('0.1.0', false), '0.2.0')).toBe(false)
    expect(canRollBackTo(version('0.2.0', true), '0.2.0')).toBe(false)
    expect(canRollBackTo(version('0.1.0', true), null)).toBe(false)
  })

  it('gives every device state a label, a help text and a problem colour when it needs action', () => {
    for (const s of STATE_ORDER) {
      expect(agentStateStatus[s].label).toBeTruthy()
      expect(agentStateStatus[s].help.length).toBeGreaterThan(10)
    }
    for (const s of ['failed', 'rejected', 'identity_mismatch'] as const) expect(agentStateStatus[s].kind).toBe('crit')
    expect(agentStateStatus.updated.kind).toBe('ok')
  })

  it('formats package sizes', () => {
    expect(formatSize(120_000)).toBe('120 kB')
    expect(formatSize(18_415_616)).toBe('18.4 MB')
    expect(formatSize(10)).toBe('1 kB')
  })

  it('names the audit actions in plain English', () => {
    expect(auditActionLabel('agent_update.rollout')).toBe('Started an agent rollout')
    expect(auditActionLabel('agent_update.reset_identity')).toBe("Reset a PC's update identity")
    expect(auditTargetLabel('agent_rollout')).toBe('Agent rollout')
  })

  it('keeps Windows and Linux apart for rollback, pickers and labels', () => {
    const lin = { ...version('0.1.0', true), platform: 'linux' as const }
    expect(canRollBackTo(lin, '9.0.0', '0.2.0')).toBe(true)
    expect(canRollBackTo(lin, '0.0.1', null)).toBe(false)
    expect(canRollBackTo(version('0.1.0', true), '0.2.0', '0.0.1')).toBe(true)
    const page = { latest_version: '0.3.0', latest_linux_version: null, devices: [{ device_id: 1 }], linux_devices: [{ device_id: 2 }] } as never
    expect(latestFor(page, 'linux')).toBeNull()
    expect(latestFor(page, 'windows')).toBe('0.3.0')
    expect(pickableDevices(page, 'linux')).toEqual([{ device_id: 2 }])
    expect(pickableDevices(page, 'windows')).toEqual([{ device_id: 1 }])
    expect(allTargetLabel('linux')).toBe('All Linux PCs')
    expect(allTargetLabel(undefined)).toBe('All Windows PCs')
  })})
