import { describe, expect, it } from 'vitest'
import { render, screen } from '@testing-library/react'
import { TooltipProvider } from '@/components/ui/tooltip'
import { RiskBadge, SecurityIssueList } from '@/components/security'
import { filterIssues, riskByPortRow, riskStatus, riskyPortSummary, securityTiles } from './security'
import type { FleetIssue, RiskyPort, SecurityFleet } from './types'

const anydesk: RiskyPort = {
  proto: 'tcp',
  port: 7070,
  address: '0.0.0.0',
  process: 'AnyDesk.exe',
  name: 'AnyDesk',
  severity: 'critical',
  reason: 'AnyDesk lets people outside the office control this machine.',
  fix: 'Uninstall AnyDesk.',
}

function issue(p: Partial<FleetIssue>): FleetIssue {
  return {
    device_id: 1,
    hostname: 'HO-R1-PC01',
    branch_name: 'Head Office',
    room_name: 'Accounts',
    kind: 'risky_port',
    severity: 'warning',
    title: 't',
    detail: 'd',
    port: null,
    ...p,
  }
}

const fleet: SecurityFleet = {
  as_of: '2026-09-25T04:00:00Z',
  totals: { devices: 10, with_issues: 4, critical: 2, warning: 2 },
  antivirus: { ok: 7, off: 1, outdated: 1, unknown: 1 },
  updates: { up_to_date: 6, pending: 3, unknown: 1 },
  risky_ports: [],
  issues: [
    issue({ device_id: 1, severity: 'critical', port: 7070, hostname: 'HO-R1-PC01' }),
    issue({ device_id: 1, severity: 'warning', port: 445, hostname: 'HO-R1-PC01' }),
    issue({ device_id: 2, severity: 'warning', port: 445, hostname: 'BR1-R1-PC02' }),
    issue({ device_id: 3, severity: 'info', port: 135, hostname: 'BR1-R1-PC03' }),
    issue({ device_id: 4, kind: 'antivirus_off', severity: 'critical', hostname: 'BR2-R1-PC04' }),
    issue({ device_id: 5, kind: 'antivirus_outdated', severity: 'warning', hostname: 'BR2-R1-PC05' }),
    issue({ device_id: 6, kind: 'updates_pending', severity: 'warning', hostname: 'BR3-R1-PC06' }),
  ],
}

describe('security helpers', () => {
  it('maps every severity to a status with a text label', () => {
    expect(riskStatus.critical).toEqual({ kind: 'crit', label: 'Critical' })
    expect(riskStatus.warning.kind).toBe('warn')
    expect(riskStatus.info.kind).toBe('info')
  })

  it('builds the stat tile numbers', () => {
    const t = securityTiles(fleet)
    expect(t.withIssues).toBe(4)
    expect(t.antivirusBad).toBe(2)
    expect(t.updatesPending).toBe(3)
    // Devices (not ports) with a critical or warning risky port; info-only devices are left out.
    expect(t.riskyPortDevices).toBe(2)
    expect(t.riskyPortCritical).toBe(1)
    expect(t.riskyPortWarning).toBe(1)
  })

  it('filters issues by severity, kind, port and text', () => {
    const base = { severity: 'all', kind: '', port: null, q: '' } as const
    expect(filterIssues(fleet.issues, { ...base, severity: 'actionable' })).toHaveLength(6)
    expect(filterIssues(fleet.issues, { ...base, severity: 'critical' })).toHaveLength(2)
    expect(filterIssues(fleet.issues, { ...base, kind: 'antivirus' }).map((i) => i.device_id)).toEqual([4, 5])
    expect(filterIssues(fleet.issues, { ...base, port: 445 }).map((i) => i.device_id)).toEqual([1, 2])
    expect(filterIssues(fleet.issues, { ...base, q: 'br1' })).toHaveLength(2)
  })

  it('matches open port rows to their risk by protocol, port and address', () => {
    const riskOf = riskByPortRow({ risky_ports: [anydesk] })
    expect(riskOf({ proto: 'tcp', port: 7070, address: '0.0.0.0', process: 'AnyDesk.exe' })).toBe(anydesk)
    expect(riskOf({ proto: 'tcp', port: 7070, address: '127.0.0.1', process: 'AnyDesk.exe' })).toBeUndefined()
    expect(riskOf({ proto: 'udp', port: 7070, address: '0.0.0.0', process: null })).toBeUndefined()
  })

  it('counts distinct risky ports for the summary line', () => {
    const s = riskyPortSummary([anydesk, { ...anydesk, address: '::' }, { ...anydesk, port: 445, name: 'SMB', severity: 'warning' }])
    expect(s).toEqual({ total: 2, critical: 1, warning: 1, info: 0 })
  })
})

describe('security components', () => {
  it('renders the risk badge with a text label and the service name', () => {
    render(
      <TooltipProvider>
        <RiskBadge risk={anydesk} />
      </TooltipProvider>,
    )
    expect(screen.getByText('Critical')).toBeInTheDocument()
    expect(screen.getByText('AnyDesk')).toBeInTheDocument()
  })

  it('shows an empty message when a device has no issues', () => {
    render(<SecurityIssueList issues={[]} />)
    expect(screen.getByText('No issues found')).toBeInTheDocument()
  })
})
