import { describe, expect, it } from 'vitest'
import { EMPTY_SCRIPT, formatTimeout, runSummary, shortSha, validateScript } from './scripts'

describe('script helpers', () => {
  it('checks the editor fields like the server does', () => {
    expect(validateScript(EMPTY_SCRIPT)).toEqual({ name: 'Give the script a name', body: 'The script is empty' })
    const ok = { ...EMPTY_SCRIPT, name: 'Flush DNS', body: 'ipconfig /flushdns' }
    expect(validateScript(ok)).toEqual({})
    expect(validateScript({ ...ok, timeout_seconds: 5 }).timeout_seconds).toBe('Between 10 and 3600 seconds')
    expect(validateScript({ ...ok, timeout_seconds: 3601 }).timeout_seconds).toBeDefined()
    expect(validateScript({ ...ok, timeout_seconds: Number.NaN }).timeout_seconds).toBeDefined()
    expect(validateScript({ ...ok, name: 'x'.repeat(121) }).name).toBe('At most 120 characters')
  })

  it('formats timeouts and hashes for people', () => {
    expect(formatTimeout(90)).toBe('90 s')
    expect(formatTimeout(300)).toBe('5 min')
    expect(formatTimeout(3600)).toBe('1 h')
    expect(shortSha('0123456789abcdef0123')).toBe('0123456789ab…')
    expect(shortSha('abc')).toBe('abc')
  })

  it('sums up a run before it starts', () => {
    expect(runSummary({ run_as: 'system', shell: 'powershell', timeout_seconds: 300 }, 2)).toBe(
      '2 devices · runs as SYSTEM · PowerShell · stops after 5 min',
    )
    expect(runSummary({ run_as: 'user', shell: 'cmd', timeout_seconds: 30 }, 1)).toBe(
      '1 device · runs as the logged-in user · Command prompt (cmd) · stops after 30 s',
    )
  })
})
