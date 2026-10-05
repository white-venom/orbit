import { describe, expect, it } from 'vitest'
import { linuxFirewallView, linuxInstallCommands, linuxInstallerFolder, linuxNetworkCheckCommands, linuxUpdatesView, luksView } from './linux'
import { isLinux, osFamily } from './status'
import { devicesForOs, type ControlDevice } from './jobs'
import { runAsText, runSummary, scriptOs } from './scripts'
import { securityTiles } from './security'
import { needsAgent } from './install-agent'
import type { SecurityFleet } from './types'

describe('which OS a device runs', () => {
  it('takes the backend family first, else the OS name, and never guesses Linux for an unknown OS', () => {
    expect(osFamily({ os_family: 'linux', os_name: 'anything' })).toBe('linux')
    expect(osFamily({ os_name: 'Ubuntu 24.04.1 LTS' })).toBe('linux')
    expect(osFamily({ os: { name: 'Rocky Linux 9.4' } })).toBe('linux')
    expect(osFamily({ os_name: 'Microsoft Windows 11 Pro' })).toBe('windows')
    expect(osFamily({ os_name: null })).toBeNull()
    expect(osFamily({ os_name: 'FortiOS' })).toBeNull()
    expect(isLinux({ os: { family: 'linux', name: '' } })).toBe(true)
    expect(isLinux({ os_name: 'Windows Server 2022' })).toBe(false)
  })
})

describe('Linux security rows', () => {
  it('says how many security updates wait, and the restart', () => {
    const v = linuxUpdatesView({ pending_count: 14, security_count: 3, reboot_required: true, last_upgrade_at: null, manager: 'apt' })
    expect(v.status).toEqual({ kind: 'warn', label: '3 security updates pending' })
    expect(v.note).toBe('14 package updates in all · last upgrade date not reported · apt · a restart is needed to finish the last upgrade')
    expect(linuxUpdatesView({ pending_count: 12, security_count: null, reboot_required: null, last_upgrade_at: null, manager: null }).status.label).toBe(
      '12 updates pending',
    )
    expect(linuxUpdatesView({ pending_count: 5, security_count: 0, reboot_required: null, last_upgrade_at: null, manager: null }).status).toEqual({
      kind: 'info',
      label: '5 updates pending (none for security)',
    })
    expect(linuxUpdatesView({ pending_count: 0, security_count: 0, reboot_required: false, last_upgrade_at: null, manager: null }).status.kind).toBe('ok')
    expect(linuxUpdatesView({ pending_count: null, security_count: null, reboot_required: null, last_upgrade_at: null, manager: null }).status.kind).toBe(
      'unknown',
    )
  })

  it('shows the firewall and LUKS state', () => {
    expect(linuxFirewallView({ enabled: false, tool: 'ufw' })).toEqual({ kind: 'warn', label: 'Off (ufw)' })
    expect(linuxFirewallView({ enabled: true, tool: null })).toEqual({ kind: 'ok', label: 'On' })
    expect(linuxFirewallView({ enabled: null, tool: 'firewalld' }).kind).toBe('unknown')
    const on = luksView({ root: 'on', volumes: [{ device: '/dev/sda3', mount: '/', encrypted: true }, { device: '/dev/sdb1', mount: '/data', encrypted: false }] })
    expect(on).toEqual({ status: { kind: 'ok', label: 'Encrypted (LUKS)' }, note: '1 of 2 volumes on LUKS' })
    expect(luksView({ root: 'off', volumes: [] }).status.kind).toBe('warn')
  })
})

describe('Install agent, Linux tab', () => {
  it('checks the network with bash and installs with sudo', () => {
    expect(linuxNetworkCheckCommands(['192.168.5.67'], 10051)).toEqual([`timeout 3 bash -c '</dev/tcp/192.168.5.67/10051' && echo "Orbit reachable"`])
    const f = 'Orbit-Agent-Linux-0.3.0.tar.gz'
    expect(linuxInstallerFolder(f)).toBe('Orbit-Agent-Linux-0.3.0')
    const withLink = linuxInstallCommands(f, "https://192.168.5.67:8443/api/agent-installer/download?token=a'b", 'ab12')
    expect(withLink.map((c) => c.command)).toEqual([
      `curl -fkLo ${f} 'https://192.168.5.67:8443/api/agent-installer/download?token=a'\\''b'`,
      `echo 'ab12  ${f}' | sha256sum -c -`,
      `tar -xzf ${f} && cd Orbit-Agent-Linux-0.3.0`,
      'sudo bash install-orbit-linux.sh',
    ])
    // Copied by hand, no checksum known: unpack and install only.
    expect(linuxInstallCommands(f, null, null).map((c) => c.label)).toEqual(['Unpack it', 'Run the installer'])
  })

  it('offers the agent to scan-found Linux machines', () => {
    expect(needsAgent({ type: 'unknown', discovered_by: 'scan', guessed_kind: 'linux' })).toBe(true)
    expect(needsAgent({ type: 'unknown', discovered_by: 'scan', guessed_kind: 'printer' })).toBe(false)
  })
})

describe('controls on Linux', () => {
  const dev = (id: number, os_family: 'windows' | 'linux' | null): ControlDevice => ({
    id,
    hostname: `D${id}`,
    type: 'server',
    branch_id: null,
    branch_name: null,
    room_id: null,
    room_name: null,
    linked: true,
    online: true,
    power_protect: false,
    os_family,
  })

  it('lists bash targets for bash scripts and the others for PowerShell / cmd', () => {
    const all = [dev(1, 'windows'), dev(2, 'linux'), dev(3, null)]
    expect(devicesForOs(all, scriptOs('bash')).map((d) => d.id)).toEqual([2])
    expect(devicesForOs(all, scriptOs('powershell')).map((d) => d.id)).toEqual([1, 3])
    expect(devicesForOs(all, undefined)).toHaveLength(3)
    expect(runAsText({ run_as: 'system', shell: 'bash' })).toBe('root')
    expect(runAsText({ run_as: 'system', shell: 'cmd' })).toBe('SYSTEM')
    expect(runSummary({ run_as: 'system', shell: 'bash', timeout_seconds: 60 }, 1)).toBe('1 device · runs as root · bash (Linux) · stops after 1 min')
  })

  it('counts the Windows-only Security tiles over the Windows devices', () => {
    const fleet = {
      as_of: '2026-10-04T00:00:00Z',
      totals: { devices: 10, with_issues: 2, critical: 1, warning: 1, linux: 3 },
      antivirus: { ok: 7, off: 0, outdated: 0, unknown: 0 },
      updates: { up_to_date: 9, pending: 1, unknown: 0 },
      risky_ports: [],
      issues: [],
    } as SecurityFleet
    const t = securityTiles(fleet)
    expect([t.devices, t.linux, t.windowsDevices, t.activationUnknown]).toEqual([10, 3, 7, 7])
  })
})
