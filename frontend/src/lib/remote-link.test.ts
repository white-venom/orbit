// Remote control's link (T7): the chip only when it should work but doesn't, the PC's report as rows, the repair line,
// the Devices filter, and the Remote button's reason from the link.
import { describe, expect, it } from 'vitest'
import { antivirusText, readRemoteFilter, remoteLinkChip, repairOpen, repairText, reportRows, REMOTE_FILTERS } from './remote-link'
import { remoteBlocker } from './remote'
import type { MeshAgentReport, MeshRepair, RemoteLink } from './types'

const link = (over: Partial<RemoteLink> = {}): RemoteLink => ({
  state: 'unknown_node',
  reason: "MeshCentral doesn't know this PC's MeshCentral agent: it has never connected to Orbit's MeshCentral.",
  fix: 'Use Repair remote control.',
  antivirus: 'no',
  broken: true,
  applies: true,
  report: null,
  can_repair: true,
  repair_blocker: null,
  repair: null,
  ...over,
})

const report: MeshAgentReport = {
  service: 'stopped',
  start_type: 'disabled',
  exe: false,
  server_host: 'rmm.example.com',
  server_port: 443,
  server_ours: false,
  group_ours: null,
  checked_host: 'rmm.example.com',
  checked_port: 443,
  reachable: false,
  defender_threat: 'HackTool:Win64/Meshagent!MSR',
  defender_at: '2026-10-10T08:00:00Z',
  defender_action: 'Quarantine',
  checked_at: null,
}

describe('remote-control link', () => {
  it('shows a chip only when remote control should work but does not', () => {
    expect(remoteLinkChip(null)).toBeNull()
    expect(remoteLinkChip(link({ state: 'ok', broken: false, reason: null }))).toBeNull()
    expect(remoteLinkChip(link({ state: 'offline', broken: false }))).toBeNull() // the PC is off
    expect(remoteLinkChip(link({ applies: false }))).toBeNull()
    expect(remoteLinkChip(link())).toEqual({ kind: 'crit', label: 'Remote control: unknown to MeshCentral' })
    expect(remoteLinkChip(link({ state: 'offline' }))).toEqual({ kind: 'warn', label: 'Remote control: agent not connected' })
    expect(remoteLinkChip(link({ state: 'blocked', antivirus: 'yes' }))?.label).toBe('Remote control: blocked by antivirus')
    expect(remoteLinkChip(link({ state: 'blocked', antivirus: 'likely' }))?.label).toBe('Remote control: blocked by antivirus')
    expect(remoteLinkChip(link({ state: 'blocked', antivirus: 'no' }))?.label).toBe('Remote control: blocked')
    expect(remoteLinkChip(link({ state: 'other_server' }))?.label).toBe('Remote control: other server')
    expect(remoteLinkChip(link({ state: 'no_mesh_agent' }))?.label).toBe('Remote control: no MeshCentral agent')
  })

  it('says "checking" right after Orbit starts, not "not connected" (O78)', () => {
    expect(remoteLinkChip(link({ state: 'offline', broken: false, checking: true }))).toEqual({ kind: 'unknown', label: 'Checking remote control…' })
    expect(remoteLinkChip(link({ state: 'offline', broken: false, checking: true, applies: false }))).toBeNull()
  })

  it("lists the PC's own report in plain words", () => {
    expect(reportRows(null)).toEqual([])
    expect(reportRows(report)).toEqual([
      ['MeshCentral agent service', 'Stopped (disabled)'],
      ['Program file (MeshAgent.exe)', 'Missing'],
      ['Its server', "rmm.example.com:443 (not Orbit's)"],
      ['Reaches rmm.example.com:443', 'No'],
      ['Defender detection', 'HackTool:Win64/Meshagent!MSR, 2026-10-10 (Quarantine)'],
    ])
    const ours = reportRows({ ...report, service: 'running', start_type: 'auto', exe: true, server_host: 'mesh.orbit', server_port: 8443, server_ours: true, group_ours: false, reachable: null, defender_threat: null })
    expect(ours).toEqual([
      ['MeshCentral agent service', 'Running'],
      ['Program file (MeshAgent.exe)', 'Present'],
      ['Its server', "mesh.orbit:8443 (Orbit's)"],
      ['Its device group', "Not one of Orbit's"],
    ])
  })

  it('says where the repair is', () => {
    const now = Date.parse('2026-10-13T10:00:00Z')
    const r = (over: Partial<MeshRepair>): MeshRepair => ({
      status: 'requested',
      requested_at: '2026-10-13T09:55:00Z',
      requested_by: 'admin',
      sent_at: null,
      finished_at: null,
      detail: null,
      ...over,
    })
    expect(repairText(null)).toBeNull()
    expect(repairText(r({}), now)).toBe('Repair asked by admin 5m ago: waiting for the PC (its updater checks in every 15 minutes).')
    expect(repairText(r({ status: 'sent', sent_at: '2026-10-13T09:58:00Z' }), now)).toMatch(/^Repair sent to the PC 2m ago/)
    expect(repairText(r({ status: 'failed', finished_at: '2026-10-13T09:59:00Z', detail: 'release.sig is not valid' }), now)).toBe(
      'Repair failed 1m ago: release.sig is not valid',
    )
    expect(repairText(r({ status: 'refused', finished_at: '2026-10-13T09:59:00Z', detail: 'another server' }), now)).toMatch(/refused/)
    expect(repairText(r({ status: 'expired' }), now)).toMatch(/did not pick it up in 24 hours/)
    expect(repairText(r({ waits_for_close: '15:30' }), now)).toBe(
      'Repair asked by admin 5m ago: this is a Trading PC, so it runs after the market closes (15:30).',
    )
    expect(repairText(r({ status: 'done', finished_at: '2026-10-13T09:59:55Z' }), now)).toMatch(
      /Orbit links the new agent as soon as MeshCentral sees it/,
    )
    expect(repairText(r({ status: 'done', finished_at: '2026-10-13T09:59:55Z' }), now)).toMatch(/^Repaired just now: the MeshCentral agent/)
    expect([repairOpen(r({})), repairOpen(r({ status: 'sent' })), repairOpen(r({ status: 'done' })), repairOpen(null)]).toEqual([
      true,
      true,
      false,
      false,
    ])
  })

  it("answers 'is it antivirus?' with the backend's words when it has them", () => {
    const note = "Can't tell: Quick Heal is the active antivirus, and Orbit can't read its log."
    expect(antivirusText(link({ antivirus: 'unknown', antivirus_note: note }))).toBe(note)
    expect(antivirusText(link({ antivirus: 'unknown' }))).toBe("Can't tell from what the PC reports")
    expect(antivirusText(link({ antivirus: 'yes', antivirus_note: null }))).toMatch(/^Yes: Microsoft Defender/)
    const unreadable = reportRows({ ...report, service: 'running', msh: false, server_host: null, skipped: false })
    expect(unreadable).toContainEqual(['Settings file (.msh)', 'Not readable'])
    expect(reportRows({ ...report, service: 'missing', skipped: true })).toContainEqual(['Installed', 'Without MeshCentral, on purpose'])
  })

  it('reads the Devices filter from the address', () => {
    expect(REMOTE_FILTERS.map((f) => f.label)).toEqual(['Remote control broken'])
    expect(readRemoteFilter('broken')).toBe('broken')
    expect(readRemoteFilter('fine')).toBe('')
    expect(readRemoteFilter(null)).toBe('')
  })

  it("gives the Remote button the link's reason", () => {
    const mesh = { linked: true, node_seen: false, online: null, reason: "MeshCentral hasn't seen this PC yet" }
    const d = (l?: RemoteLink) => ({ remote: { mesh_node_id: 'node//x', rdp_address: null, mesh }, remote_link: l })
    expect(remoteBlocker(d())).toBeNull() // an older backend: as before
    expect(remoteBlocker(d(link()))).toBe(link().reason)
    expect(remoteBlocker(d(link({ state: 'ok', broken: false, reason: null })))).toBeNull()
    // Agent not connected: the old "off" reason, in the link's better words.
    const off = { remote: { mesh_node_id: 'node//x', rdp_address: null, mesh: { ...mesh, node_seen: true, online: false, reason: 'The PC is off' } } }
    expect(remoteBlocker(off)).toBe('The PC is off')
    const on = "The PC is on, but its MeshCentral agent isn't connected."
    expect(remoteBlocker({ ...off, remote_link: link({ state: 'offline', reason: on }) })).toBe(on)
    expect(remoteBlocker({ ...off, remote_link: link({ state: 'offline', broken: false, reason: 'The PC is off' }) })).toBe('The PC is off')
  })
})
