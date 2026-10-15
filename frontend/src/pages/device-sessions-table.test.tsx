// The RDP sessions list: the client-PC name opens the client PC, the host name opens the host, and a click on the row
// itself opens the client PC when it is known (else the host).
import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { MemoryRouter, Route, Routes, useParams } from 'react-router-dom'
import { TooltipProvider } from '@/components/ui/tooltip'
import type { RdpSession } from '@/lib/types'
import { SessionsTable } from './device-detail'

const session = (over: Partial<RdpSession>): RdpSession => ({
  id: 1,
  server_id: 10,
  server_name: 'WIN-HOST',
  session_id: 3,
  username: 'pankaj',
  state: 'active',
  client_name: 'BR1-R1-PC01',
  client_ip: '192.168.5.68',
  client_device_id: 20,
  client_branch_name: 'Branch 1',
  client_room_name: 'Room 1',
  logon_at: '2026-10-14T04:00:00Z',
  idle_seconds: null,
  ended_at: null,
  processes: [],
  ...over,
})

function Where() {
  const { id } = useParams()
  return <p>device page {id}</p>
}

function setup(rows: RdpSession[]) {
  vi.stubGlobal('matchMedia', () => ({ matches: false, addEventListener() {}, removeEventListener() {} }))
  render(
    <MemoryRouter initialEntries={['/rdp']}>
      <TooltipProvider>
        <Routes>
          <Route path="/rdp" element={<SessionsTable sessions={rows} />} />
          <Route path="/devices/:id" element={<Where />} />
        </Routes>
      </TooltipProvider>
    </MemoryRouter>,
  )
}

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

describe('SessionsTable navigation', () => {
  it('opens the client PC, not the server, when its name is clicked', () => {
    setup([session({})])
    fireEvent.click(screen.getByRole('link', { name: 'BR1-R1-PC01' }))
    expect(screen.getByText('device page 20')).toBeTruthy()
  })

  it('opens the server when its name is clicked', () => {
    setup([session({})])
    fireEvent.click(screen.getByRole('link', { name: 'WIN-HOST' }))
    expect(screen.getByText('device page 10')).toBeTruthy()
  })

  it('a row click opens the client PC when it is known, else the server', () => {
    setup([session({ id: 1, username: 'known' }), session({ id: 2, username: 'unknown', client_name: null, client_device_id: null })])
    fireEvent.click(screen.getByText('unknown'))
    expect(screen.getByText('device page 10')).toBeTruthy()
    cleanup()
    setup([session({ username: 'known' })])
    fireEvent.click(screen.getByText('known'))
    expect(screen.getByText('device page 20')).toBeTruthy()
  })
})
