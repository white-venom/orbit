import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { describe, expect, it } from 'vitest'
import { openedByIp, SETUP_COMMAND, SETUP_SCRIPT_NAME, SETUP_SCRIPT_URL } from './setup-this-pc'

describe('Set up this PC (request 152)', () => {
  it('spots a dashboard opened by an IP address', () => {
    expect(openedByIp('192.168.5.67')).toBe(true)
    expect(openedByIp('192.168.72.67')).toBe(true)
    expect(openedByIp('orbit')).toBe(false)
    expect(openedByIp('localhost')).toBe(false)
    expect(openedByIp('127.0.0.1')).toBe(false)
    expect(openedByIp('')).toBe(false)
  })

  it('downloads the script from the dashboard and runs it from Downloads', () => {
    expect(SETUP_SCRIPT_URL).toBe(`/${SETUP_SCRIPT_NAME}`)
    expect(SETUP_COMMAND).toContain(`Downloads\\${SETUP_SCRIPT_NAME}`)
  })

  it('serves the same script as agent/tools/Set-OrbitDashboardPC.ps1', () => {
    const served = readFileSync(resolve(process.cwd(), 'public', SETUP_SCRIPT_NAME), 'utf8').replace(/\r\n/g, '\n')
    const source = readFileSync(resolve(process.cwd(), '../agent/tools/Set-OrbitDashboardPC.ps1'), 'utf8').replace(/\r\n/g, '\n')
    expect(served).toBe(source)
    expect(served).toContain('orbit mesh.orbit')
    expect(served).not.toMatch(/PRIVATE KEY/)
  })
})
