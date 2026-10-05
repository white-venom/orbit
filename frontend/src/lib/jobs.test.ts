import { describe, expect, it } from 'vitest'
import {
  countsText,
  filterDevices,
  isJobOpen,
  jobFacts,
  jobKindLabel,
  jobStatusView,
  outputPreview,
  progressParts,
  targetStatus,
  linkStateText,
  type ControlDevice,
  type JobCounts,
  type TargetStatus,
} from './jobs'
import { auditActionLabel, auditTargetLabel } from './audit'
import { onlyListedSince } from './unknown-devices'

const counts = (c: Partial<JobCounts>): JobCounts => {
  const base: JobCounts = { queued: 0, waiting: 0, running: 0, ok: 0, failed: 0, refused: 0, skipped: 0, cancelled: 0, expired: 0, total: 0 }
  const out = { ...base, ...c }
  out.total = c.total ?? Object.entries(out).reduce((n, [k, v]) => (k === 'total' ? n : n + v), 0)
  return out
}

const device = (over: Partial<ControlDevice>): ControlDevice => ({
  id: 1,
  hostname: 'HO-R1-PC01',
  type: 'pc',
  branch_id: 1,
  branch_name: 'Head Office',
  room_id: 10,
  room_name: 'Accounts',
  linked: true,
  online: true,
  power_protect: false,
  ...over,
})

describe('picker state (QA B8: say which link is offline)', () => {
  it('tells the remote-control link from the PC itself', () => {
    expect(linkStateText(device({ linked: false, online: null }))).toBe('No remote-control link yet')
    expect(linkStateText(device({}))).toBe('Online')
    expect(linkStateText(device({ online: false, pc_online: true }))).toBe(
      'Remote-control link offline (the PC is on): runs when it comes back',
    )
    expect(linkStateText(device({ online: false, pc_online: false }))).toBe('PC offline: runs when it comes back')
    expect(linkStateText(device({ online: false }))).toBe('Remote-control link offline: runs when it comes back')
    expect(linkStateText(device({ online: false, pc_online: false }), 'later')).toBe('PC offline: later')
  })
})

describe('unknown devices: "Last seen" vs an old entry the scan still lists (QA B9)', () => {
  const at = (h: number) => new Date(Date.UTC(2026, 9, 4, h)).toISOString()
  it('notes an old entry only when the scan found it well after the last confirmation', () => {
    expect(onlyListedSince({ last_seen_at: at(1), discovery_listed_at: at(10) })).toBe(true)
    expect(onlyListedSince({ last_seen_at: at(10), discovery_listed_at: at(10) })).toBe(false)
    expect(onlyListedSince({ last_seen_at: null, discovery_listed_at: at(10) })).toBe(true)
    expect(onlyListedSince({ last_seen_at: at(1), discovery_listed_at: null })).toBe(false)
    expect(onlyListedSince({ last_seen_at: at(1) })).toBe(false) // older backend
  })
})

describe('job labels', () => {
  it('names every kind in plain English, and unknown ones readably', () => {
    expect(jobKindLabel('power.restart')).toBe('Restart')
    expect(jobKindLabel('power.shutdown')).toBe('Shut down')
    expect(jobKindLabel('power.wake')).toBe('Wake-on-LAN')
    expect(jobKindLabel('power.cancel')).toBe('Cancel shutdown')
    expect(jobKindLabel('script.run')).toBe('Script run')
    expect(jobKindLabel('software.install')).toBe('Software install')
    expect(jobKindLabel('screenshot')).toBe('Screenshot')
    expect(jobKindLabel('power.hibernate_now')).toBe('Power: hibernate now')
    expect(jobKindLabel('firewall')).toBe('Firewall')
  })

  it('has a label and a help text for every device status', () => {
    const all: TargetStatus[] = ['queued', 'waiting', 'running', 'ok', 'failed', 'refused', 'skipped', 'cancelled', 'expired']
    for (const s of all) {
      expect(targetStatus[s].label.length).toBeGreaterThan(0)
      expect(targetStatus[s].help.endsWith('.')).toBe(true)
    }
    expect(targetStatus.waiting).toMatchObject({ kind: 'warn', label: 'Waiting for PC' })
    expect(targetStatus.failed.kind).toBe('crit')
  })

  it('says how a job went', () => {
    expect(jobStatusView({ status: 'done', counts: counts({ ok: 3 }) })).toEqual({ kind: 'ok', label: 'Done' })
    expect(jobStatusView({ status: 'done', counts: counts({ ok: 2, failed: 1 }) }).label).toBe('Done with problems')
    expect(jobStatusView({ status: 'done', counts: counts({ failed: 1, expired: 1 }) })).toEqual({ kind: 'crit', label: 'Failed' })
    expect(jobStatusView({ status: 'done', counts: counts({ refused: 2 }) }).label).toBe('Refused')
    expect(jobStatusView({ status: 'running', counts: counts({ ok: 1, waiting: 2 }) }).label).toBe('Waiting for PCs')
    expect(jobStatusView({ status: 'running', counts: counts({ running: 1, waiting: 2 }) }).label).toBe('Running')
    expect(jobStatusView({ status: 'cancelled', counts: counts({ cancelled: 2 }) }).label).toBe('Cancelled')
    expect(jobStatusView({ status: 'queued', counts: counts({ queued: 2 }) })).toEqual({ kind: 'unknown', label: 'Queued' })
    expect(isJobOpen({ status: 'queued', counts: counts({ queued: 1 }) })).toBe(true)
    expect(isJobOpen({ status: 'done', counts: counts({ ok: 1 }) })).toBe(false)
  })

  it('goes by the devices when every device the user sees has finished', () => {
    // The job may still be open for devices elsewhere (or not settled yet): the page stops refreshing anyway.
    const settled = { status: 'running' as const, counts: counts({ ok: 2 }) }
    expect(isJobOpen(settled)).toBe(false)
    expect(jobStatusView(settled)).toEqual({ kind: 'ok', label: 'Done' })
  })
})

describe('job progress', () => {
  it('splits the bar in a fixed order and adds up to 100%', () => {
    const parts = progressParts(counts({ ok: 5, failed: 1, expired: 1, refused: 1, waiting: 1, running: 1 }))
    expect(parts.map((p) => p.key)).toEqual(['ok', 'problem', 'other', 'waiting', 'open'])
    expect(parts.reduce((n, p) => n + p.pct, 0)).toBeCloseTo(100)
    expect(parts[0]).toMatchObject({ count: 5, pct: 50, className: 'bg-ok-dot' })
    expect(parts[1]).toMatchObject({ count: 2, className: 'bg-crit-dot' })
    expect(progressParts(counts({}))).toEqual([])
  })

  it('writes the counts without zeros', () => {
    expect(countsText(counts({ ok: 3, failed: 1, waiting: 2 }))).toBe('3 done · 1 failed · 2 waiting')
    expect(countsText(counts({}))).toBe('No devices')
  })
})

describe('job facts and output', () => {
  it('lists what a script run and an install used', () => {
    const script = jobFacts({
      kind: 'script.run',
      params: { name: 'Show free disk space', version: 3, sha256: 'ab'.repeat(32), run_as: 'system', shell: 'cmd', retry_of: 7 },
    })
    expect(script).toEqual([
      ['Script', 'Show free disk space (version 3)'],
      ['SHA-256', 'ab'.repeat(32)],
      ['Runs as', 'SYSTEM'],
      ['Shell', 'Command prompt (cmd)'],
      ['Retry of', 'Job #7'],
    ])
    const install = jobFacts({
      kind: 'software.install',
      params: { name: '7-Zip', version: '24.08', sha256: 'cd'.repeat(32), install_args: '/qn /norestart', detect_name: '7-Zip 24' },
    })
    expect(install.map(([k]) => k)).toEqual(['Package', 'SHA-256', 'Silent-install arguments', 'Skipped when installed'])
    expect(jobFacts({ kind: 'power.restart', params: {} })).toEqual([])
  })

  it('previews the first real line of an output', () => {
    expect(outputPreview('\n\n  Windows IP Configuration  \r\nmore')).toBe('Windows IP Configuration')
    expect(outputPreview('x'.repeat(100), 10)).toBe('xxxxxxxxx…')
    expect(outputPreview(null)).toBeNull()
    expect(outputPreview('  \n ')).toBeNull()
  })
})

describe('device picker filter', () => {
  const list = [
    device({ id: 1 }),
    device({ id: 2, hostname: 'BR1-R1-PC03', branch_id: 2, branch_name: 'Branch 1', room_id: 20, room_name: 'Billing', type: 'rdp_client' }),
    device({ id: 3, hostname: 'HO-SR-RDP01', room_id: 11, room_name: 'Server Room', type: 'rdp_server' }),
  ]
  const none = { branchId: null, roomId: null, type: '' as const, search: '' }

  it('filters by branch, room, type and name or room text', () => {
    expect(filterDevices(list, none).map((d) => d.id)).toEqual([1, 2, 3])
    expect(filterDevices(list, { ...none, branchId: 1 }).map((d) => d.id)).toEqual([1, 3])
    expect(filterDevices(list, { ...none, roomId: 20 }).map((d) => d.id)).toEqual([2])
    expect(filterDevices(list, { ...none, type: 'rdp_server' }).map((d) => d.id)).toEqual([3])
    expect(filterDevices(list, { ...none, search: 'billing' }).map((d) => d.id)).toEqual([2])
    expect(filterDevices(list, { ...none, search: ' pc0 ' }).map((d) => d.id)).toEqual([1, 2])
  })
})

describe('audit labels for scripts, software and jobs', () => {
  it('reads as plain English', () => {
    expect(auditActionLabel('script.run')).toBe('Ran a script')
    expect(auditActionLabel('software.upload')).toBe('Uploaded an installer')
    expect(auditActionLabel('software.download')).toBe('A PC downloaded an installer')
    expect(auditActionLabel('job.cancel')).toBe('Cancelled a job')
    expect(auditTargetLabel('software_package')).toBe('Software package')
    expect(auditTargetLabel('control_job')).toBe('Job')
  })
})
