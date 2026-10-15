// The RDP host cards (request 106): name + hostname, where, health colour, sort by sessions, branch groups.
import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { TooltipProvider } from '@/components/ui/tooltip'
import type { RdpServer } from '@/lib/types'
import { groupByBranch, hostHealth, sortBySessions } from '@/lib/rdp-hosts'
import { RdpPage } from './rdp'

const host = (over: Partial<RdpServer>): RdpServer =>
  ({
    id: 1,
    hostname: 'WIN-OBU4J742GQC',
    alias: 'SERVER',
    type: 'rdp_server',
    online: 'online',
    branch_name: 'Head office',
    room_name: 'Server room',
    primary_ip: '192.168.5.67',
    sessions_active: 1,
    sessions_idle: 0,
    sessions_disconnected: 0,
    cpu_pct: 42,
    ram_pct: 50,
    mem_total_mb: 32768,
    user_loads: [],
    ...over,
  }) as RdpServer

let items: RdpServer[] = []
const empty = { data: { items: [], total: 0, as_of: '' }, isLoading: false, isError: false, isFetching: false, refetch: vi.fn() }

vi.mock('@/lib/queries', () => ({
  useRdpServers: () => ({ data: { items, as_of: '' }, isError: false, refetch: vi.fn() }),
  useRdpSessions: () => empty,
  useRdpHistory: () => empty,
  useTree: () => ({ data: [] }),
}))
vi.mock('@/components/export/export-button', () => ({ ExportButton: () => null }))

function setup() {
  vi.stubGlobal('matchMedia', () => ({ matches: false, addEventListener() {}, removeEventListener() {} }))
  render(
    <MemoryRouter initialEntries={['/rdp']}>
      <TooltipProvider>
        <RdpPage />
      </TooltipProvider>
    </MemoryRouter>,
  )
}

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

describe('RDP host cards', () => {
  it('shows the alias, hostname, branch, room, IP and numbers', () => {
    items = [host({ cpu_pct: 95 })]
    setup()
    expect(screen.getByText('SERVER')).toBeTruthy()
    expect(screen.getAllByText('WIN-OBU4J742GQC')[0]).toBeTruthy()
    expect(screen.getAllByText(/Server room/).length).toBeGreaterThan(0)
    expect(screen.getByText(/192\.168\.5\.67/)).toBeTruthy()
    expect(screen.getByText('RAM 16.0 / 32 GB')).toBeTruthy()
    expect(screen.getByText('CPU 95%')).toBeTruthy()
    expect(screen.getByText('1 active')).toBeTruthy()
    expect(document.querySelector('[data-health="crit"]')?.className).toContain('border-l-crit-dot')
  })

  it('colours by load', () => {
    expect(hostHealth(host({ cpu_pct: 20, ram_pct: 30 }))).toBe('ok')
    expect(hostHealth(host({ cpu_pct: 20, ram_pct: 75 }))).toBe('warn')
    expect(hostHealth(host({ cpu_pct: 91 }))).toBe('crit')
    expect(hostHealth(host({ online: 'offline' }))).toBe('crit')
  })

  it('sorts by sessions and groups by branch', () => {
    const a = host({ id: 1, hostname: 'A', sessions_active: 2, branch_name: 'Branch 2' })
    const b = host({ id: 2, hostname: 'B', sessions_active: 9, branch_name: 'Branch 2' })
    const c = host({ id: 3, hostname: 'C', sessions_active: 1, branch_name: null })
    expect(sortBySessions([a, b, c]).map((s) => s.hostname)).toEqual(['B', 'A', 'C'])
    expect(groupByBranch([c, a, b]).map(([k, v]) => [k, v.map((s) => s.hostname)])).toEqual([
      ['Branch 2', ['B', 'A']],
      ['No branch', ['C']],
    ])
    items = [a, b, c]
    setup()
    expect(screen.getByRole('heading', { name: /Branch 2/ })).toBeTruthy()
    expect(screen.getByRole('heading', { name: /No branch/ })).toBeTruthy()
  })
})
