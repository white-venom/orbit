import { describe, expect, it } from 'vitest'
import { installerStatus, shortHash, sourceLabel, updateStatus, validateReleaseFile, versionFromFileName, versionSortKey } from './agent-releases'

describe('agent releases', () => {
  it('checks the file before an upload', () => {
    expect(validateReleaseFile(null)).toMatch(/Choose the release file/)
    expect(validateReleaseFile({ name: 'Orbit-Agent-Installer-0.2.4.exe', size: 10 })).toMatch(/\.zip/)
    expect(validateReleaseFile({ name: 'Orbit-Release-0.2.4.zip', size: 0 })).toBe('The file is empty')
    expect(validateReleaseFile({ name: 'Orbit-Release-0.2.4.zip', size: 301 * 1024 * 1024 })).toMatch(/at most 300 MB/)
    expect(validateReleaseFile({ name: 'Orbit-Release-0.2.4.zip', size: 20_000_000 })).toBeNull()
  })

  it('reads the version from the file name (a browser may add " (1)")', () => {
    expect(versionFromFileName('Orbit-Release-0.2.4.zip')).toBe('0.2.4')
    expect(versionFromFileName('Orbit-Release-0.10.12 (1).zip')).toBe('0.10.12')
    expect(versionFromFileName('Orbit-Release-latest.zip')).toBeNull()
    expect(versionFromFileName('release.zip')).toBeNull()
  })

  it('labels installers, packages and sources', () => {
    const inst = { filename: 'x.zip', size_bytes: 1, sha256: 'a'.repeat(64), built_at: '2026-10-01T00:00:00Z', source: 'uploaded' as const }
    expect(installerStatus({ installer: null })).toEqual({ kind: 'unknown', label: 'No installer zip' })
    expect(installerStatus({ installer: { ...inst, signed: true } })).toEqual({ kind: 'ok', label: 'Signed' })
    expect(installerStatus({ installer: { ...inst, signed: false } })).toEqual({ kind: 'warn', label: 'Not signed' })
    expect(updateStatus({ update_registered: false, update_present: false, demo: false }).label).toBe('No update package')
    expect(updateStatus({ update_registered: true, update_present: false, demo: true }).label).toBe('Demo, no files')
    expect(updateStatus({ update_registered: true, update_present: false, demo: false }).kind).toBe('warn')
    expect(updateStatus({ update_registered: true, update_present: true, demo: false }).label).toBe('Ready to roll out')
    expect(sourceLabel('host')).toBe('Host publish')
    expect(sourceLabel('uploaded')).toBe('Uploaded here')
  })

  it('sorts versions as numbers and shortens hashes', () => {
    const vs = ['0.2.10', '0.2.9', '0.10.0', '0.2.4'].sort((a, b) => versionSortKey(a).localeCompare(versionSortKey(b)))
    expect(vs).toEqual(['0.2.4', '0.2.9', '0.2.10', '0.10.0'])
    expect(shortHash('0123456789abcdef')).toBe('0123456789ab')
    expect(shortHash('abc')).toBe('abc')
  })
})
