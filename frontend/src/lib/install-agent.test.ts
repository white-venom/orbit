import { describe, expect, it } from 'vitest'
import { auditActionLabel } from './audit'
import {
  installCommands,
  installerFilename,
  linkUrl,
  needsAgent,
  networkCheckCommands,
  orbitAddressesFor,
  orbitAddressFor,
  zabbixPortFor,
} from './install-agent'

describe('install agent helpers', () => {
  it('picks the Orbit address on the PC own network', () => {
    expect(orbitAddressFor('192.168.72.15')).toBe('192.168.72.67')
    expect(orbitAddressFor('192.168.5.20')).toBe('192.168.5.67')
    expect(orbitAddressFor('10.10.3.40')).toBe('192.168.5.67') // other subnets are routed through the firewall
    expect(orbitAddressFor(null)).toBe('192.168.5.67')
    expect(orbitAddressFor('not-an-ip')).toBe('192.168.5.67')
  })

  it('tests one address on a host LAN, and both when the PC network is not known', () => {
    expect(orbitAddressesFor('192.168.72.15')).toEqual(['192.168.72.67'])
    expect(orbitAddressesFor('192.168.5.20')).toEqual(['192.168.5.67'])
    expect(orbitAddressesFor('10.10.3.40')).toEqual(['192.168.5.67', '192.168.72.67'])
    expect(orbitAddressesFor('192.168.0.70')).toEqual(['192.168.5.67', '192.168.72.67'])
    expect(orbitAddressesFor(null)).toEqual(['192.168.5.67', '192.168.72.67'])
    expect(orbitAddressesFor(undefined)).toEqual(['192.168.5.67', '192.168.72.67'])
    expect(orbitAddressesFor('not-an-ip')).toEqual(['192.168.5.67', '192.168.72.67'])
  })

  it('checks the Zabbix port of the port set in use', () => {
    expect(zabbixPortFor('8443')).toBe(10051)
    expect(zabbixPortFor('9443')).toBe(20051)
    expect(zabbixPortFor('')).toBe(10051)
    expect(networkCheckCommands('192.168.72.9', '8443')).toEqual(['Test-NetConnection 192.168.72.67 -Port 10051'])
    expect(networkCheckCommands(undefined, '9443')).toEqual([
      'Test-NetConnection 192.168.5.67 -Port 20051',
      'Test-NetConnection 192.168.72.67 -Port 20051',
    ])
  })

  it('builds the three admin PowerShell lines for the zip', () => {
    const name = installerFilename('0.2.1')
    expect(name).toBe('Orbit-Agent-Installer-0.2.1.zip')
    expect(installerFilename(null)).toBe('Orbit-Agent-Installer-<version>.zip')
    expect(installCommands(name).map((c) => c.command)).toEqual([
      'Expand-Archive -LiteralPath "$env:USERPROFILE\\Downloads\\Orbit-Agent-Installer-0.2.1.zip" -DestinationPath C:\\Orbit-Agent -Force',
      '& C:\\Orbit-Agent\\agent\\installer\\Install-Orbit.cmd',
      'Get-Content C:\\ProgramData\\Orbit\\install.log -Tail 1',
    ])
  })

  it('makes the 1-hour link point at an address the PC can reach', () => {
    const path = '/api/agent-installer/download?token=abc'
    const byName = { protocol: 'https:', hostname: 'orbit', port: '8443', origin: 'https://orbit:8443' }
    // The PC has no "orbit" hosts entry before the install: use the host IP on its own LAN.
    expect(linkUrl(path, byName, '192.168.72.30')).toBe(`https://192.168.72.67:8443${path}`)
    expect(linkUrl(path, byName, '10.10.2.5')).toBe(`https://192.168.5.67:8443${path}`)
    const byIp = { protocol: 'https:', hostname: '192.168.5.67', port: '8443', origin: 'https://192.168.5.67:8443' }
    expect(linkUrl(path, byIp, '192.168.72.30')).toBe(`https://192.168.72.67:8443${path}`)
    const dev = { protocol: 'http:', hostname: '127.0.0.1', port: '5173', origin: 'http://127.0.0.1:5173' }
    expect(linkUrl(path, dev, '192.168.72.30')).toBe(`http://127.0.0.1:5173${path}`)
  })

  it('offers the agent only for Windows machines without it', () => {
    expect(needsAgent({ type: 'rdp_client', discovered_by: 'rdp', agent_version: null })).toBe(true)
    expect(needsAgent({ type: 'pc', discovered_by: 'manual', agent_version: null })).toBe(true)
    expect(needsAgent({ type: 'unknown', discovered_by: 'scan', guessed_kind: 'windows' })).toBe(true)
    expect(needsAgent({ type: 'unknown', discovered_by: 'scan', guessed_kind: 'printer' })).toBe(false)
    expect(needsAgent({ type: 'printer', discovered_by: 'manual', agent_version: null })).toBe(false)
    expect(needsAgent({ type: 'pc', discovered_by: 'agent', agent_version: '0.2.1' })).toBe(false)
    expect(needsAgent({ type: 'pc', discovered_by: 'scan', agent_version: '0.2.1' })).toBe(false)
  })

  it('names the installer audit actions in plain English', () => {
    expect(auditActionLabel('agent.installer_download')).toBe('Downloaded the agent installer')
    expect(auditActionLabel('agent.installer_link')).toBe('Made a 1-hour installer download link')
  })
})
