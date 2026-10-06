import { describe, expect, it } from 'vitest'
import { jobFacts, jobKindLabel } from './jobs'
import { isTargetLike, MAX_TARGETS, parseTargets, relayLabel, targetsError, type Relay } from './push-install'

const relay = (patch: Partial<Relay> = {}): Relay => ({
  id: 1,
  hostname: 'HO-PC01',
  primary_ip: '192.168.5.20',
  branch_name: 'Head office',
  room_name: 'Dealing room',
  online: true,
  same_subnet: false,
  ...patch,
})

describe('parseTargets', () => {
  it('splits on new lines, commas, semicolons, spaces and tabs', () => {
    expect(parseTargets('192.168.5.20\n192.168.5.21,192.168.5.22; 192.168.5.23\tPC-07  pc-08\r\n')).toEqual([
      '192.168.5.20',
      '192.168.5.21',
      '192.168.5.22',
      '192.168.5.23',
      'PC-07',
      'pc-08',
    ])
  })

  it('drops empty entries and surrounding spaces', () => {
    expect(parseTargets('')).toEqual([])
    expect(parseTargets('  \n\n , ;; \t')).toEqual([])
    expect(parseTargets(' ,192.168.5.20,, ')).toEqual(['192.168.5.20'])
  })

  it('removes repeats in any case and keeps the order typed (first spelling wins)', () => {
    expect(parseTargets('PC-02\n192.168.5.20\npc-02\nPC-01\n192.168.5.20\nPc-01')).toEqual(['PC-02', '192.168.5.20', 'PC-01'])
  })
})

describe('targetsError', () => {
  it('needs at least one PC and at most MAX_TARGETS', () => {
    expect(MAX_TARGETS).toBe(50)
    expect(targetsError([])).toBe('Give at least one PC IP or hostname')
    const many = Array.from({ length: 51 }, (_, i) => `10.0.0.${i + 1}`)
    expect(targetsError(many)).toBe('At most 50 PCs in one push (you gave 51)')
    expect(targetsError(many.slice(0, 50))).toBeNull()
  })

  it('names the first entry that is not an IP or hostname', () => {
    expect(targetsError(['192.168.5.20', 'http://pc', 'x y'])).toBe('Not a valid IP or hostname: http://pc')
    expect(targetsError(['192.168.5.300'])).toBe('Not a valid IP or hostname: 192.168.5.300')
  })

  it('accepts IPv4, IPv6 and hostnames like the backend', () => {
    for (const ok of ['192.168.5.20', '10.0.0.1', 'fe80::1', '2001:db8::5', 'HO-R1-PC05', 'pc05.office.local', 'pc05.']) {
      expect(isTargetLike(ok), ok).toBe(true)
    }
    for (const bad of ['', '192.168.5.300', '192.168.05.1', '1234', 'pc_05!', 'http://pc', '-pc', 'a'.repeat(254)]) {
      expect(isTargetLike(bad), bad).toBe(false)
    }
  })
})

describe('relayLabel', () => {
  it('shows the name, IP and room', () => {
    expect(relayLabel(relay())).toBe('HO-PC01 (192.168.5.20) · Head office → Dealing room')
  })

  it('says when the relay is on the same network or offline', () => {
    expect(relayLabel(relay({ same_subnet: true }))).toBe('HO-PC01 (192.168.5.20) · Head office → Dealing room · same network')
    expect(relayLabel(relay({ online: false }))).toBe('HO-PC01 (192.168.5.20) · Head office → Dealing room · offline')
  })

  it('leaves out what is not known', () => {
    expect(relayLabel(relay({ primary_ip: null, branch_name: null, room_name: null }))).toBe('HO-PC01')
    expect(relayLabel(relay({ branch_name: null }))).toBe('HO-PC01 (192.168.5.20) · Dealing room')
  })
})

describe('the push job on the Jobs page', () => {
  it('has a label and shows the PCs, relay and account, never a password', () => {
    expect(jobKindLabel('agent.push_install')).toBe('Install Orbit by IP')
    const facts = jobFacts({
      kind: 'agent.push_install',
      params: {
        targets: ['192.168.5.21', '192.168.5.22'],
        relay_hostname: 'HO-PC01',
        username: 'Administrator',
        installer_version: '0.2.6',
        credentials: 'typed each time; never stored',
      },
    })
    expect(facts).toEqual([
      ['PCs', '192.168.5.21, 192.168.5.22'],
      ['Relay PC', 'HO-PC01'],
      ['Windows account', 'Administrator (password not stored)'],
      ['Orbit version', '0.2.6'],
    ])
  })
})
