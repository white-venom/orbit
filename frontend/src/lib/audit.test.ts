import { describe, expect, it } from 'vitest'
import { auditActionLabel, auditTargetLabel, auditValue } from './audit'
import { missingReason } from './status'

describe('audit log labels', () => {
  it('turns action keys into plain English', () => {
    expect(auditActionLabel('device.approve')).toBe('Approved a device')
    expect(auditActionLabel('auth.login_failed')).toBe('Sign-in failed')
    // A key added later still reads as words, never as a raw code.
    expect(auditActionLabel('switch.port_reset')).toBe('Switch: port reset')
    expect(auditTargetLabel('line')).toBe('Internet line')
    expect(auditTargetLabel('mesh_node')).toBe('Mesh node')
  })

  it('has a label for every action the server records (QA B14: raw codes in the log)', () => {
    const recorded = [
      'power.trading_pc',
      'agent_update.rollout',
      'agent_update.release_upload',
      'agent_update.installer_version',
      'setup.enroll',
      'setup.enroll_refused',
      'setup.settings',
      'restrictions.settings',
      'restrictions.profile_create',
      'restrictions.profile_update',
      'restrictions.profile_delete',
      'restrictions.assign',
      'restrictions.pause',
      'restrictions.resume',
      'restrictions.exception',
      'restrictions.exception_delete',
      'restrictions.unlock',
      'restrictions.unlock_end',
      'restrictions.request_approve',
      'restrictions.request_decline',
      'policy.apply',
      'retention.settings',
      'screenshot',
      'auth.change_password_locked',
      'auth.totp_disable_locked',
      'user.reset_password_locked',
      'files.open',
      'files.mkdir',
      'files.rename',
      'files.delete',
      'files.upload',
      'files.download',
      'files.upload_folder',
      'files.download_zip',
      'install_code.reveal',
      'agent.push_install_download',
      'restrictions.assign_refused',
      'retention.run',
      'device_category.create',
      'device_category.update',
      'device_category.delete',
      'device_category.reorder',
    ]
    for (const a of recorded) {
      const label = auditActionLabel(a)
      expect(label, a).not.toContain(':') // the fallback "Area: words" means no label
      expect(label, a).not.toContain('_')
    }
  })

  it('shows a category change as from -> to', () => {
    expect(auditValue({ from: 'Trading', to: null })).toBe('Trading → none')
    expect(auditValue({ category: { from: null, to: 'Dealer desk' } })).toBe('category: none → Dealer desk')
    expect(auditValue({ 12: { from: 'A', to: 'B' } })).toBe('12: A → B')
    expect(auditValue({ changes: { color: { from: 'blue', to: 'teal' } }, devices: 3 })).toBe('changes: color: blue → teal; devices: 3')
    expect(auditActionLabel('device_category.update')).toBe('Changed a device category')
  })

  it('shows detail values as short text', () => {
    expect(auditValue(['a', 'b'])).toBe('a, b')
    expect(auditValue({ room_id: 4, ok: true })).toBe('room id: 4; ok: yes')
    expect(auditValue(null)).toBe('—')
    expect(auditValue([])).toBe('none')
  })
})

describe('why a device value is missing', () => {
  const pc = { type: 'pc' as const, discovered_by: 'agent' as const, agent_version: '7.0', online: 'online' as const }
  it('names the reason instead of a bare dash', () => {
    expect(missingReason(pc)).toBe('Not reported yet')
    expect(missingReason({ ...pc, online: 'offline' })).toBe('Not reported (device is offline)')
    expect(missingReason({ ...pc, discovered_by: 'rdp' })).toBe('Needs the Orbit agent')
    expect(missingReason({ ...pc, discovered_by: 'scan', agent_version: null })).toBe('Needs the Orbit agent')
    expect(missingReason({ ...pc, type: 'switch', discovered_by: 'manual' })).toBe('Not collected for this device type')
  })
})
