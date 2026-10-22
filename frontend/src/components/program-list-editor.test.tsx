// Request 143: which programs Remote tools / Cloud drives block is picked in the dashboard (checklist + own programs),
// and phone tethering and the PC's own hotspot are two rows.
import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import {
  customProgramProblem,
  itemsFor,
  profileError,
  programCountText,
  programListText,
  programShortText,
  settingSummary,
  tickedPrograms,
  type CatalogProgram,
  type CatalogSetting,
  type CustomProgram,
} from '@/lib/restrictions'
import { ProgramListEditor } from './program-list-editor'

afterEach(cleanup)

const programs: CatalogProgram[] = [
  { key: 'anydesk', label: 'AnyDesk', group: 'remote', group_label: 'Remote control' },
  { key: 'teamviewer', label: 'TeamViewer', group: 'remote', group_label: 'Remote control' },
  { key: 'utorrent', label: 'uTorrent', group: 'torrent', group_label: 'Torrent programs' },
]

function setup(items: string[] | null, custom: CustomProgram[] = [], readOnly = false) {
  const onChange = vi.fn()
  render(<ProgramListEditor label="Programs to block" programs={programs} items={items} custom={custom} onChange={onChange} readOnly={readOnly} />)
  return onChange
}

describe('program lists (lib)', () => {
  it('reads a missing list as every program and stores every program as null', () => {
    expect(tickedPrograms(programs, null)).toEqual(['anydesk', 'teamviewer', 'utorrent'])
    expect(tickedPrograms(programs, undefined)).toHaveLength(3)
    expect(tickedPrograms(programs, [])).toEqual([])
    expect(itemsFor(programs, ['utorrent', 'anydesk', 'teamviewer'])).toBeNull()
    expect(itemsFor(programs, ['teamviewer', 'anydesk'])).toEqual(['anydesk', 'teamviewer'])
    expect(itemsFor(programs, [])).toEqual([])
  })

  it('counts and names the programs', () => {
    expect(programCountText(programs, ['anydesk', 'teamviewer'], [])).toBe('2 of 3 blocked')
    expect(programCountText(programs, null, [{ name: 'VPN', exe: 'vpn.exe' }])).toBe('all 3 blocked, plus 1 of your own')
    expect(programShortText(programs, ['anydesk'], [])).toBe('1 of 3 programs')
    expect(programListText(programs, ['anydesk'], [{ name: 'VPN', exe: 'vpn.exe' }])).toBe(
      'Blocked: AnyDesk. Not blocked: TeamViewer, uTorrent. Own: VPN (vpn.exe).',
    )
    const cat: CatalogSetting[] = [
      { key: 'remote_tools', label: 'Remote tools', help: '', rdp_only: false, values: [{ value: 'allowed', label: 'Allowed' }, { value: 'blocked', label: 'Blocked' }], programs },
    ]
    expect(settingSummary(cat, 'remote_tools', { mode: 'enforce', value: 'blocked', ssids: [], items: ['anydesk'] })).toBe('Enforce: Blocked (1 of 3 programs)')
    expect(settingSummary(cat, 'remote_tools', { mode: 'enforce', value: 'allowed', ssids: [] })).toBe('Enforce: Allowed')
  })

  it('checks an own program like the server and the PC', () => {
    expect(customProgramProblem('Office VPN', 'VPNTool.exe')).toBeNull()
    expect(customProgramProblem('', 'a.exe')).toMatch(/name/)
    expect(customProgramProblem('Tool', 'C:\\Tools\\a.exe')).toMatch(/without a folder/)
    expect(customProgramProblem('Tool', 'a.bat')).toMatch(/ending in \.exe/)
    expect(customProgramProblem('Tool', `${'a'.repeat(61)}.exe`)).toMatch(/at most 64/)
    expect(customProgramProblem('Bad<name>', 'a.exe')).toMatch(/letters, digits/)
    expect(customProgramProblem('Shell', 'Explorer.EXE')).toMatch(/Windows or Orbit program/)
    expect(customProgramProblem('Again', 'vpntool.exe', [{ name: 'VPN', exe: 'VPNTool.exe' }])).toMatch(/already on the list/)
    expect(profileError('Lab', { remote_tools: { mode: 'enforce', value: 'blocked', ssids: [], custom: [{ name: 'Shell', exe: 'cmd.exe' }] } })).toMatch(/Remote tools: "cmd.exe"/)
    expect(profileError('Lab', { cloud_drives: { mode: 'enforce', value: 'blocked', ssids: [], custom: [{ name: 'Box', exe: 'boxsync.exe' }] } })).toBeNull()
  })
})

describe('ProgramListEditor', () => {
  it('shows every program ticked by default with a count, grouped', () => {
    setup(null)
    expect(screen.getByTestId('program-count').textContent).toBe('All 3 blocked')
    expect(screen.getAllByRole('checkbox').every((c) => c.getAttribute('data-state') === 'checked')).toBe(true)
    expect(screen.getByText('Remote control')).toBeTruthy()
    expect(screen.getByText('Torrent programs')).toBeTruthy()
  })

  it('unticks a program, and Select all / none', () => {
    let onChange = setup(null)
    fireEvent.click(screen.getByRole('checkbox', { name: 'TeamViewer' }))
    expect(onChange).toHaveBeenLastCalledWith(['anydesk', 'utorrent'], [])
    fireEvent.click(screen.getByRole('button', { name: 'Select none' }))
    expect(onChange).toHaveBeenLastCalledWith([], [])
    cleanup()
    onChange = setup(['anydesk'])
    expect(screen.getByTestId('program-count').textContent).toBe('1 of 3 blocked')
    fireEvent.click(screen.getByRole('button', { name: 'Select all' }))
    expect(onChange).toHaveBeenLastCalledWith(null, [])
  })

  it('adds an own program and refuses a Windows program', () => {
    const onChange = setup(['anydesk'])
    fireEvent.change(screen.getByLabelText('Program name'), { target: { value: 'Shell' } })
    fireEvent.change(screen.getByLabelText('.exe file name'), { target: { value: 'cmd.exe' } })
    fireEvent.click(screen.getByRole('button', { name: /Add a program/ }))
    expect(onChange).not.toHaveBeenCalled()
    expect(screen.getByText(/Windows or Orbit program/)).toBeTruthy()
    fireEvent.change(screen.getByLabelText('Program name'), { target: { value: '  Office   VPN ' } })
    fireEvent.change(screen.getByLabelText('.exe file name'), { target: { value: 'VPNTool.exe' } })
    fireEvent.click(screen.getByRole('button', { name: /Add a program/ }))
    expect(onChange).toHaveBeenLastCalledWith(['anydesk'], [{ name: 'Office VPN', exe: 'VPNTool.exe' }])
  })

  it('removes an own program', () => {
    const onChange = setup(null, [{ name: 'Office VPN', exe: 'VPNTool.exe' }, { name: 'Chat', exe: 'chat.exe' }])
    expect(screen.getByTestId('program-count').textContent).toBe('All 3 blocked, plus 2 of your own')
    fireEvent.click(screen.getByRole('button', { name: 'Remove Office VPN' }))
    expect(onChange).toHaveBeenLastCalledWith(null, [{ name: 'Chat', exe: 'chat.exe' }])
  })

  it('is read-only without the right: no buttons, the boxes disabled', () => {
    setup(['anydesk'], [{ name: 'Chat', exe: 'chat.exe' }], true)
    expect(screen.queryByRole('button')).toBeNull()
    expect(screen.getAllByRole('checkbox').every((c) => (c as HTMLButtonElement).disabled)).toBe(true)
    expect(screen.getByText('chat.exe')).toBeTruthy()
  })
})

describe('tethering rows', () => {
  it('shows phone tethering and the PC hotspot as two settings', () => {
    const cat: CatalogSetting[] = [
      { key: 'tethering', label: 'Phone tethering (USB)', help: '', rdp_only: false, values: [{ value: 'allowed', label: 'Allowed' }, { value: 'blocked', label: 'Blocked' }] },
      { key: 'hotspot', label: "This PC's own hotspot", help: '', rdp_only: false, values: [{ value: 'allowed', label: 'Allowed' }, { value: 'blocked', label: 'Blocked' }] },
    ]
    expect(settingSummary(cat, 'tethering', { mode: 'enforce', value: 'blocked', ssids: [] })).toBe('Enforce: Blocked')
    expect(settingSummary(cat, 'hotspot', { mode: 'report', value: 'allowed', ssids: [] })).toBe('Report only: Allowed')
  })
})
