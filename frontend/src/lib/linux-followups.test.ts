import { describe, expect, it } from 'vitest'
import { logonTypeHint, logonTypeLabel, SSH_LOGON_TYPE } from './logons'
import { linuxAgentNote } from './agent-updates'

describe('Linux SSH logons', () => {
  it('reads "Remote (SSH)", not Remote Desktop, and says so in the tooltip', () => {
    expect(logonTypeLabel({ logon_type: SSH_LOGON_TYPE, logon_type_label: null })).toBe('Remote (SSH)')
    expect(logonTypeHint(SSH_LOGON_TYPE)).toBe('SSH logon on a Linux device')
    expect(logonTypeHint(10)).toBe('Windows logon type 10')
  })
})

describe('Linux agent on the Agent updates page', () => {
  it('says how a Linux device is updated, with the newer installer when there is one', () => {
    expect(linuxAgentNote({ newer_installer: null }, null)).toBe('Updated by the Linux installer (run a newer install-orbit-linux.sh on the device)')
    expect(linuxAgentNote({ newer_installer: false }, '0.1.0')).toMatch(/^Updated by the Linux installer/)
    expect(linuxAgentNote({ newer_installer: true }, '0.1.1')).toBe(
      'Linux installer 0.1.1 is on the server: run install-orbit-linux.sh from it on this device to update',
    )
  })
})
